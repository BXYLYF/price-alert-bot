"""
配置和数据文件的位置。

所有数据都放在一个"数据目录"里（和代码分开，更新代码不会弄丢配置）：
  Windows：%APPDATA%\\PriceAlertBot   例如 C:\\Users\\你\\AppData\\Roaming\\PriceAlertBot
  Linux：  ~/.config/pricebot
目录里有：
  config.json    配置（token、绑定的账号等，由配置向导生成）
  alerts.json    你设置的价格提醒
  pricebot.log   运行日志
  pricebot.pid   后台运行时的进程号
想换位置可以设置环境变量 PRICEBOT_HOME。
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

ROOT = Path(__file__).resolve().parent  # 代码所在的文件夹


def _app_home() -> Path:
    custom = os.environ.get("PRICEBOT_HOME")
    if custom:
        return Path(custom).expanduser().resolve()
    if os.name == "nt":
        return Path(os.environ.get("APPDATA") or Path.home()) / "PriceAlertBot"
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "pricebot"


HOME = _app_home()
CONFIG_FILE = HOME / "config.json"
ALERTS_FILE = HOME / "alerts.json"
LOG_FILE = HOME / "pricebot.log"
PID_FILE = HOME / "pricebot.pid"


@dataclass
class Config:
    telegram_token: str = ""
    bot_username: str = ""
    allowed_chat_ids: list[int] = field(default_factory=list)  # 绑定的 Telegram 账号
    timezone: str = "America/New_York"
    crypto_check_seconds: int = 20
    stock_check_seconds: int = 60

    @property
    def is_ready(self) -> bool:
        """token 和账号都配置好了，才能正常使用。"""
        return bool(self.telegram_token and self.allowed_chat_ids)


def ensure_home() -> None:
    HOME.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        os.chmod(HOME, 0o700)  # Linux 上只让自己能访问（里面有 token）


def load_config() -> Config:
    if not CONFIG_FILE.exists():
        return Config()
    try:
        data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except ValueError as e:
        raise SystemExit(f"配置文件格式有误：{CONFIG_FILE}\n{e}\n可以删掉它，再重新运行配置向导。")
    known = {f.name for f in fields(Config)}
    return Config(**{k: v for k, v in data.items() if k in known})  # 忽略不认识的字段


def save_config(cfg: Config) -> None:
    ensure_home()
    tmp = CONFIG_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(asdict(cfg), ensure_ascii=False, indent=2), encoding="utf-8")
    if os.name != "nt":
        os.chmod(tmp, 0o600)  # token 只有自己能读
    os.replace(tmp, CONFIG_FILE)


def mask_token(token: str) -> str:
    """显示 token 时打码，例如 123456789:AAEx…abcd"""
    if len(token) <= 16:
        return "***"
    return f"{token[:14]}…{token[-4:]}"
