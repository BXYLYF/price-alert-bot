"""
价格获取模块 —— 负责回答"某个代码现在多少钱"。

数据来源（都免费、都不需要 API Key）：
  - 加密货币：按顺序尝试 Binance → Binance.US → Coinbase，哪个能用就用哪个。
    Binance 主站会屏蔽美国 IP（返回 451），服务器在美国时会自动退到后面两个。
  - 美股：yfinance（雅虎财经的非官方接口），包含盘前盘后价格。

代码写法约定：
  - 加密货币必须带计价币种：BTCUSDT、ETH/USDT、SOL-USD 都可以
  - 其它都当作美股：AAPL、TSLA、BRK.B
  （注意：单写 BTC 会被当成美股，而美股里真有一只叫 BTC 的 ETF！）
"""

from __future__ import annotations

import asyncio
import logging
import math
import os
import shutil
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

import certifi
import httpx
import yfinance as yf
from curl_cffi import requests as curl_requests

log = logging.getLogger(__name__)

# 计价币种。长的放前面，否则 "BTCFDUSD" 会被误判成以 "USD" 结尾
CRYPTO_QUOTES = ("FDUSD", "USDT", "USDC", "USD")

NEW_YORK = ZoneInfo("America/New_York")


# ---------------------------------------------------------------------------
# 数据结构
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Asset:
    """一个可以查价格的标的（一只股票或一个币对）。"""

    symbol: str      # 统一后的代码，如 "BTCUSDT"、"AAPL"
    market: str      # "crypto" 或 "stock"
    base: str = ""   # 仅加密货币有：BTC
    quote: str = ""  # 仅加密货币有：USDT

    @property
    def display(self) -> str:
        """给人看的名字：BTC/USDT、AAPL"""
        return f"{self.base}/{self.quote}" if self.market == "crypto" else self.symbol

    @property
    def market_label(self) -> str:
        return "加密货币" if self.market == "crypto" else "美股"


@dataclass(frozen=True)
class Quote:
    """一次查询的结果。"""

    price: float
    source: str      # 数据来源，如 "Binance.US"
    note: str = ""   # 补充说明，如 "盘前"


def parse_symbol(text: str) -> Asset:
    """把用户输入的代码整理成统一格式，并判断是加密货币还是美股。"""
    raw = text.strip().upper()
    compact = raw.replace("/", "").replace("-", "").replace("_", "")
    for q in CRYPTO_QUOTES:
        if compact.endswith(q) and len(compact) > len(q):
            return Asset(compact, "crypto", base=compact[: -len(q)], quote=q)
    # 雅虎财经用 "-" 表示股票类别，比如伯克希尔 B 股写作 BRK-B
    return Asset(raw.replace(".", "-").replace("/", "-"), "stock")


def format_price(p: float) -> str:
    """把价格格式化得好看一点：100000 -> 100,000；0.00001234 保留有效数字。"""
    if p >= 100:
        decimals = 2
    elif p >= 1:
        decimals = 4
    else:
        decimals = max(4, 3 - math.floor(math.log10(p)))  # 小币种保留约 4 位有效数字
    text = f"{p:,.{decimals}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


# ---------------------------------------------------------------------------
# 加密货币
# ---------------------------------------------------------------------------

class RegionBlocked(Exception):
    """交易所拒绝了服务器所在地区的访问（HTTP 451 / 403）。"""


_http: httpx.AsyncClient | None = None
_blocked_until: dict[str, float] = {}  # 被地区屏蔽的数据源 -> 到什么时候之前都跳过它


def _client() -> httpx.AsyncClient:
    # 整个程序共用一个 HTTP 客户端，可以复用连接，比每次新建快
    global _http
    if _http is None:
        _http = httpx.AsyncClient(timeout=10)
    return _http


async def _binance_api(base_url: str, asset: Asset) -> float | None:
    r = await _client().get(f"{base_url}/api/v3/ticker/price", params={"symbol": asset.symbol})
    if r.status_code in (403, 451):
        raise RegionBlocked()
    if r.status_code != 200:  # 400 = 这个交易所没有这个交易对
        return None
    return float(r.json()["price"])


async def _binance(asset: Asset) -> float | None:
    return await _binance_api("https://api.binance.com", asset)


async def _binance_us(asset: Asset) -> float | None:
    return await _binance_api("https://api.binance.us", asset)


async def _coinbase(asset: Asset) -> float | None:
    r = await _client().get(f"https://api.coinbase.com/v2/prices/{asset.base}-{asset.quote}/spot")
    if r.status_code != 200:
        return None
    return float(r.json()["data"]["amount"])


# 按顺序尝试，第一个查到的就用
CRYPTO_SOURCES = [
    ("Binance", _binance),
    ("Binance.US", _binance_us),
    ("Coinbase", _coinbase),
]


async def _fetch_crypto(asset: Asset) -> Quote | None:
    for name, fetch in CRYPTO_SOURCES:
        if _blocked_until.get(name, 0) > time.time():
            continue
        try:
            price = await fetch(asset)
        except RegionBlocked:
            log.warning("%s 屏蔽了服务器所在地区，接下来 1 小时跳过它", name)
            _blocked_until[name] = time.time() + 3600
            continue
        except (httpx.HTTPError, ValueError, KeyError) as e:
            log.warning("%s 查询 %s 失败：%r", name, asset.symbol, e)
            continue
        if price is not None and price > 0:
            return Quote(price, name)
    return None


# ---------------------------------------------------------------------------
# 美股
# ---------------------------------------------------------------------------

# yfinance 是"同步"库（会卡住等待网络），所以放到后台线程里运行；
# 这把锁保证同一时间只有一个线程在用它，避免多线程冲突。
_yf_lock = threading.Lock()
_yf_session = None
_yf_session_ready = False

# 无效代码时 yfinance 会打印一堆报错，我们自己会处理，所以把它的日志关小
logging.getLogger("yfinance").setLevel(logging.CRITICAL)


def _yf_get_session():
    """
    yfinance 底层用 curl 发请求。Windows 上如果证书文件的路径里有中文
    （比如项目放在"价格预警机器人"文件夹里），curl 会读不到证书而报错 (77)。
    这里把证书复制到纯英文路径再用。路径没有中文时返回 None，使用 yfinance 默认设置。
    """
    global _yf_session, _yf_session_ready
    if not _yf_session_ready:
        ca = certifi.where()
        if not ca.isascii():
            safe_path = os.path.join(tempfile.gettempdir(), "price_alert_bot_cacert.pem")
            shutil.copyfile(ca, safe_path)
            _yf_session = curl_requests.Session(impersonate="chrome", verify=safe_path)
        _yf_session_ready = True
    return _yf_session


def _session_label(ts: datetime) -> str:
    """根据最后一笔成交的时间（纽约时间），判断是盘前/盘中/盘后。"""
    ts = ts.astimezone(NEW_YORK)
    if (datetime.now(NEW_YORK) - ts).total_seconds() > 30 * 60:
        return "休市中，最近成交价"
    minutes = ts.hour * 60 + ts.minute
    if minutes < 9 * 60 + 30:
        return "盘前"
    if minutes >= 16 * 60:
        return "盘后"
    return "盘中"


def _fetch_stock_sync(asset: Asset) -> Quote | None:
    try:
        with _yf_lock:
            hist = yf.Ticker(asset.symbol, session=_yf_get_session()).history(
                period="1d", interval="1m", prepost=True  # prepost=True：包含盘前盘后
            )
    except Exception as e:  # yfinance 可能抛出各种异常（限流、网络等），统一记录后跳过
        log.warning("Yahoo 查询 %s 失败：%r", asset.symbol, e)
        return None
    closes = hist["Close"].dropna() if not hist.empty else hist
    if closes.empty:
        return None
    return Quote(float(closes.iloc[-1]), "Yahoo", _session_label(closes.index[-1].to_pydatetime()))


def _fetch_stocks_sync(assets: list[Asset]) -> list[Quote | None]:
    return [_fetch_stock_sync(a) for a in assets]


def us_stock_trading_now() -> bool:
    """美股现在是否在交易时段（含盘前盘后：纽约时间工作日 4:00-20:00）。节假日不额外判断。"""
    now = datetime.now(NEW_YORK)
    return now.weekday() < 5 and 4 * 60 <= now.hour * 60 + now.minute < 20 * 60


# ---------------------------------------------------------------------------
# 对外接口
# ---------------------------------------------------------------------------

_cache: dict[str, tuple[float, Quote]] = {}  # 代码 -> (查询时间, 结果)


async def get_prices(assets: list[Asset], max_age: float = 0) -> dict[str, Quote]:
    """
    批量查价格，返回 {代码: Quote}。查不到的代码不会出现在结果里。
    max_age：如果缓存里有不超过这么多秒的价格，就直接用缓存，不再联网。
    """
    result: dict[str, Quote] = {}
    todo: list[Asset] = []
    now = time.time()
    for asset in {a.symbol: a for a in assets}.values():  # 用字典去重
        cached = _cache.get(asset.symbol)
        if cached and now - cached[0] <= max_age:
            result[asset.symbol] = cached[1]
        else:
            todo.append(asset)

    crypto = [a for a in todo if a.market == "crypto"]
    stocks = [a for a in todo if a.market == "stock"]

    # 加密货币并发查询；美股放到后台线程里逐个查。两边同时进行。
    crypto_quotes, stock_quotes = await asyncio.gather(
        asyncio.gather(*(_fetch_crypto(a) for a in crypto)),
        asyncio.to_thread(_fetch_stocks_sync, stocks),
    )

    for asset, quote in zip(crypto + stocks, list(crypto_quotes) + stock_quotes):
        if quote is not None:
            _cache[asset.symbol] = (time.time(), quote)
            result[asset.symbol] = quote
    return result


async def get_price(asset: Asset, max_age: float = 0) -> Quote | None:
    return (await get_prices([asset], max_age)).get(asset.symbol)


async def close() -> None:
    global _http
    if _http is not None:
        await _http.aclose()
        _http = None


def reset() -> None:
    """机器人重启时调用：丢掉旧的 HTTP 客户端（它属于上一次运行，已经不能用了）。"""
    global _http
    _http = None
