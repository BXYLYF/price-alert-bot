"""
价格预警 Telegram 机器人 —— 机器人本体。

不直接运行这个文件，而是通过 main.py（菜单、后台服务都会调用这里的 run_bot）。

工作原理：
  1. 你在 Telegram 里用 /add 添加提醒，提醒保存到数据目录的 alerts.json
  2. 后台定时任务每隔几十秒查一次价格（加密货币和美股分开查）
  3. 价格到了目标价 -> 给你发消息，并删除这条提醒（每条提醒只触发一次）
"""

from __future__ import annotations

import html
import logging
import math
from datetime import datetime
from zoneinfo import ZoneInfo

from telegram import BotCommand, Update
from telegram.constants import ParseMode
from telegram.error import Conflict, Forbidden, TelegramError
from telegram.ext import Application, CommandHandler, ContextTypes

import prices
from config import ALERTS_FILE, Config
from storage import Alert, AlertStore

log = logging.getLogger("bot")

# 下面这几个会在 run_bot() 里根据配置文件设置好
store = AlertStore(ALERTS_FILE)
ALLOWED_CHAT_IDS: set[int] = set()
TIMEZONE = ZoneInfo("America/New_York")

HELP_TEXT = """📌 <b>价格预警机器人</b>

<b>添加提醒</b>
/add 代码 价格 [更多价格…] [备注]
  例：<code>/add BTCUSDT 100000 突破前高</code>
  例：<code>/add AAPL 230 260 箱体上下沿</code>
机器人会根据现价自动判断是"涨到"还是"跌到"时提醒。

<b>代码怎么写</b>
• 加密货币要带计价币：BTCUSDT、ETH/USDT、SOL-USD
• 美股直接写代码：AAPL、TSLA、BRK.B
  （只写 BTC 会被当成美股里一只叫 BTC 的 ETF！）

<b>其它命令</b>
/list 查看所有提醒
/del 编号 删除提醒（可写多个编号；/del all 全部删除）
/price 代码 查询现价
/help 显示这段帮助

每条提醒触发一次后会自动删除。"""


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------

def parse_price(text: str) -> float | None:
    """把 "100,000"、"$250.5" 这类文字转成数字；不是合法价格就返回 None。"""
    try:
        value = float(text.replace(",", "").replace("$", ""))
    except ValueError:
        return None
    return value if math.isfinite(value) and value > 0 else None


def fmt(p: float) -> str:
    return prices.format_price(p)


def describe(alert: Alert) -> str:
    verb = "⬆️ 涨到" if alert.direction == "above" else "⬇️ 跌到"
    return f"{verb} {fmt(alert.target)}"


def quote_text(quote: prices.Quote) -> str:
    extra = f"，{quote.note}" if quote.note else ""
    return f"{fmt(quote.price)}（{quote.source}{extra}）"


def local_time(iso_text: str) -> str:
    return datetime.fromisoformat(iso_text).astimezone(TIMEZONE).strftime("%m-%d %H:%M")


async def check_access(update: Update) -> bool:
    """只有 ALLOWED_CHAT_IDS 里的聊天才能用。没配置的话谁都能用（但会在日志里警告）。"""
    chat_id = update.effective_chat.id
    if not ALLOWED_CHAT_IDS or chat_id in ALLOWED_CHAT_IDS:
        return True
    log.warning("拒绝了未授权的聊天 %s", chat_id)
    await update.effective_message.reply_text("这是私人机器人，你没有使用权限。")
    return False


async def reply_html(update: Update, text: str) -> None:
    await update.effective_message.reply_text(
        text, parse_mode=ParseMode.HTML, disable_web_page_preview=True
    )


# ---------------------------------------------------------------------------
# 命令处理
# ---------------------------------------------------------------------------

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = update.effective_chat.id
    log.info("收到 /start，chat id = %s", chat_id)
    text = f"你的 chat id 是：<code>{chat_id}</code>\n"
    if not ALLOWED_CHAT_IDS:
        text += "⚠️ 还没有绑定账号，任何人都能用这个机器人。请在电脑上运行配置向导：python main.py setup\n"
    await reply_html(update, text)
    if await check_access(update):
        await reply_html(update, HELP_TEXT)


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await check_access(update):
        await reply_html(update, HELP_TEXT)


async def cmd_add(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await check_access(update):
        return
    args = context.args or []
    if len(args) < 2:
        await reply_html(update, "用法：<code>/add 代码 价格 [备注]</code>\n例：<code>/add BTCUSDT 100000</code>")
        return

    asset = prices.parse_symbol(args[0])

    # 代码后面连续的数字都当作目标价，第一个不是数字的词开始算备注
    targets: list[float] = []
    rest = args[1:]
    while rest and (p := parse_price(rest[0])) is not None:
        targets.append(p)
        rest = rest[1:]
    note = " ".join(rest)
    if not targets:
        await reply_html(update, f"没看懂价格 {html.escape(args[1])}，请写数字，例如 100000 或 0.35")
        return

    quote = await prices.get_price(asset, max_age=15)
    if quote is None:
        await reply_html(
            update,
            f"查不到 <b>{html.escape(asset.display)}</b> 的价格 😕\n"
            "请检查代码，加密货币记得带计价币，例如 BTCUSDT。",
        )
        return

    chat_id = update.effective_chat.id
    lines = [f"{asset.market_label} <b>{html.escape(asset.display)}</b> 现价 {quote_text(quote)}", ""]
    for target in targets:
        if target == quote.price:
            lines.append(f"⚠️ {fmt(target)} 就是现价，已跳过")
            continue
        direction = "above" if target > quote.price else "below"
        alert = store.add(chat_id, asset.symbol, asset.market, target, direction, note)
        distance = (target - quote.price) / quote.price * 100
        lines.append(f"✅ #{alert.id} {describe(alert)} 时提醒（距现价 {distance:+.2f}%）")
        ratio = target / quote.price
        if ratio > 3 or ratio < 1 / 3:
            hint = "（加密货币要写成 BTCUSDT 这样）" if asset.market == "stock" else ""
            lines.append(f"    ⚠️ 目标价和现价差距很大，确认代码没写错？{hint}")
    if note:
        lines.append(f"📝 备注：{html.escape(note)}")
    await reply_html(update, "\n".join(lines))


async def cmd_list(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await check_access(update):
        return
    alerts = store.for_chat(update.effective_chat.id)
    if not alerts:
        await reply_html(update, "还没有任何提醒。用 /add 添加一个吧。")
        return

    quotes = await prices.get_prices([prices.parse_symbol(a.symbol) for a in alerts], max_age=120)

    lines = [f"📋 <b>共 {len(alerts)} 条提醒</b>"]
    for symbol in sorted({a.symbol for a in alerts}):
        asset = prices.parse_symbol(symbol)
        quote = quotes.get(symbol)
        now_text = f"现价 {quote_text(quote)}" if quote else "现价查询失败"
        lines.append(f"\n<b>{html.escape(asset.display)}</b>  {now_text}")
        for a in sorted((a for a in alerts if a.symbol == symbol), key=lambda a: a.target, reverse=True):
            line = f"  #{a.id} {describe(a)}"
            if quote:
                line += f"（还差 {(a.target - quote.price) / quote.price * 100:+.2f}%）"
            if a.note:
                line += f"  📝{html.escape(a.note)}"
            lines.append(line)
    await reply_html(update, "\n".join(lines))


async def cmd_del(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await check_access(update):
        return
    args = context.args or []
    chat_id = update.effective_chat.id
    if not args:
        await reply_html(update, "用法：<code>/del 编号</code>（编号用 /list 查看），或 <code>/del all</code>")
        return
    if args[0].lower() == "all":
        await reply_html(update, f"🗑 已删除全部 {store.clear(chat_id)} 条提醒")
        return

    deleted, missing = [], []
    for arg in args:
        alert_id = arg.lstrip("#")
        if alert_id.isdigit() and store.remove(chat_id, int(alert_id)):
            deleted.append(f"#{alert_id}")
        else:
            missing.append(html.escape(arg))
    lines = []
    if deleted:
        lines.append(f"🗑 已删除 {' '.join(deleted)}")
    if missing:
        lines.append(f"没找到：{' '.join(missing)}")
    await reply_html(update, "\n".join(lines))


async def cmd_price(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await check_access(update):
        return
    if not context.args:
        await reply_html(update, "用法：<code>/price 代码</code>，例如 <code>/price ETHUSDT</code>")
        return
    assets = [prices.parse_symbol(s) for s in context.args]
    quotes = await prices.get_prices(assets, max_age=5)
    lines = []
    for asset in {a.symbol: a for a in assets}.values():
        quote = quotes.get(asset.symbol)
        name = f"<b>{html.escape(asset.display)}</b>（{asset.market_label}）"
        lines.append(f"{name} {quote_text(quote)}" if quote else f"{name} 查不到价格")
    await reply_html(update, "\n".join(lines))


# ---------------------------------------------------------------------------
# 定时检查价格
# ---------------------------------------------------------------------------

def trigger_text(alert: Alert, quote: prices.Quote) -> str:
    asset = prices.parse_symbol(alert.symbol)
    lines = [
        "🔔 <b>价格提醒</b>",
        f"<b>{html.escape(asset.display)}</b> {describe(alert)}",
        f"现价：{quote_text(quote)}",
    ]
    if alert.note:
        lines.append(f"📝 {html.escape(alert.note)}")
    lines.append(f"<i>#{alert.id} · 设置于 {local_time(alert.created_at)}</i>")
    return "\n".join(lines)


async def check_alerts(context: ContextTypes.DEFAULT_TYPE) -> None:
    market = context.job.data  # "crypto" 或 "stock"
    if market == "stock" and not prices.us_stock_trading_now():
        return  # 美股休市时不查，省得被雅虎限流
    alerts = store.for_market(market)
    if not alerts:
        return

    quotes = await prices.get_prices([prices.parse_symbol(a.symbol) for a in alerts])

    for alert in alerts:
        quote = quotes.get(alert.symbol)
        if quote is None or not alert.is_hit(quote.price):
            continue
        if not store.exists(alert.id):  # 查价格期间用户可能已经把它删了
            continue
        try:
            await context.bot.send_message(alert.chat_id, trigger_text(alert, quote), parse_mode=ParseMode.HTML)
        except Forbidden:
            log.warning("聊天 %s 屏蔽了机器人，删除提醒 #%s", alert.chat_id, alert.id)
        except TelegramError as e:
            log.warning("提醒 #%s 发送失败，下一轮再试：%r", alert.id, e)
            continue  # 没发出去就先不删，下一轮重试
        log.info("触发提醒 #%s %s %s（现价 %s）", alert.id, alert.symbol, describe(alert), quote.price)
        store.remove(alert.chat_id, alert.id)


# ---------------------------------------------------------------------------
# 启动
# ---------------------------------------------------------------------------

async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    if isinstance(context.error, Conflict):
        log.error("这个机器人同时在别的地方运行（比如服务器上）！同一个机器人只能运行一份，请停掉其中一个。")
        return
    log.error("出错了", exc_info=context.error)


async def post_init(app: Application) -> None:
    # 设置 Telegram 输入框旁边的命令菜单
    await app.bot.set_my_commands([
        BotCommand("add", "添加提醒：/add 代码 价格 [备注]"),
        BotCommand("list", "查看所有提醒"),
        BotCommand("del", "删除提醒：/del 编号"),
        BotCommand("price", "查询现价：/price 代码"),
        BotCommand("help", "使用说明"),
    ])
    log.info("已连接 Telegram：机器人 @%s 开始工作，当前共 %d 条提醒。", app.bot.username, len(store.alerts))


async def post_shutdown(app: Application) -> None:
    await prices.close()


def run_bot(cfg: Config) -> None:
    """启动机器人，一直运行到按 Ctrl+C 或收到停止信号。"""
    global store, ALLOWED_CHAT_IDS, TIMEZONE
    store = AlertStore(ALERTS_FILE)
    ALLOWED_CHAT_IDS = set(cfg.allowed_chat_ids)
    TIMEZONE = ZoneInfo(cfg.timezone)
    prices.reset()

    app = (
        Application.builder()
        .token(cfg.telegram_token)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("add", cmd_add))
    app.add_handler(CommandHandler("list", cmd_list))
    app.add_handler(CommandHandler("del", cmd_del))
    app.add_handler(CommandHandler("price", cmd_price))
    app.add_error_handler(on_error)

    # 两个定时任务：加密货币 24 小时都在交易，查得勤一点；美股用雅虎数据，查得慢一点防止被限流
    app.job_queue.run_repeating(check_alerts, interval=cfg.crypto_check_seconds, first=5, data="crypto", name="crypto")
    app.job_queue.run_repeating(check_alerts, interval=cfg.stock_check_seconds, first=10, data="stock", name="stock")

    if not ALLOWED_CHAT_IDS:
        log.warning("还没有绑定 Telegram 账号，任何人都能使用这个机器人！请运行配置向导：python main.py setup")
    app.run_polling(allowed_updates=Update.ALL_TYPES)
