"""
配置向导 —— 在终端里一步步完成：填 token → 绑定 Telegram 账号 → 选时区。

绑定账号时不需要手动查 chat id：向导会临时"监听"机器人收到的消息，
你在 Telegram 里给机器人点一下 Start，向导就能自动识别出你是谁。
"""

from __future__ import annotations

import time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx

import service
from config import CONFIG_FILE, Config, load_config, mask_token, save_config

TIMEZONES = [
    ("美东（纽约）", "America/New_York"),
    ("美中（芝加哥）", "America/Chicago"),
    ("美山地（丹佛）", "America/Denver"),
    ("美西（洛杉矶）", "America/Los_Angeles"),
    ("北京 / 上海", "Asia/Shanghai"),
]


# ---------------------------------------------------------------------------
# 直接调用 Telegram Bot API（向导和测试推送用，比启动整个机器人简单）
# ---------------------------------------------------------------------------

class TelegramApiError(Exception):
    def __init__(self, code: int, description: str):
        super().__init__(description)
        self.code = code
        self.description = description


def tg_call(token: str, method: str, http_timeout: float = 15, **params):
    try:
        r = httpx.post(f"https://api.telegram.org/bot{token}/{method}", json=params, timeout=http_timeout)
        data = r.json()
    except httpx.HTTPError as e:
        raise TelegramApiError(0, f"网络错误（{type(e).__name__}），请检查网络连接") from None
    except ValueError:
        raise TelegramApiError(r.status_code, "Telegram 返回了无法识别的内容") from None
    if not data.get("ok"):
        raise TelegramApiError(data.get("error_code", r.status_code), data.get("description", ""))
    return data["result"]


def explain(e: TelegramApiError) -> str:
    """把 Telegram 的英文报错翻译成人话。"""
    if e.code in (401, 404):
        return "token 不对（可能复制漏了字符，或者已经在 BotFather 里重置过）"
    if e.code == 403:
        return "机器人没法给你发消息：请先在 Telegram 里打开机器人，点一下 Start"
    if e.code == 400 and "chat not found" in e.description:
        return "找不到这个聊天：chat id 不对，或者你还没给机器人点过 Start"
    if e.code == 409:
        return "这个机器人正在别的地方运行（比如服务器上）。同一个机器人同时只能运行一份，请先停掉那边"
    return e.description


# ---------------------------------------------------------------------------
# 输入小工具
# ---------------------------------------------------------------------------

def ask(prompt: str) -> str:
    return input(prompt).strip()


def ask_yes_no(prompt: str, default: bool = True) -> bool:
    hint = "[Y/n]" if default else "[y/N]"
    while True:
        answer = ask(f"{prompt} {hint} ").lower()
        if not answer:
            return default
        if answer in ("y", "yes", "是"):
            return True
        if answer in ("n", "no", "否"):
            return False


# ---------------------------------------------------------------------------
# 三个步骤
# ---------------------------------------------------------------------------

def step_token(cfg: Config) -> None:
    print("\n【1/3】Telegram 机器人 token")
    if cfg.telegram_token:
        print(f"  当前：{mask_token(cfg.telegram_token)}（@{cfg.bot_username}），直接回车保留")
    else:
        print("  还没有机器人？在 Telegram 里搜索 @BotFather，发送 /newbot，按提示操作就会拿到 token。")
    while True:
        token = ask("  请粘贴 token：") or cfg.telegram_token
        if not token:
            continue
        print("  验证中…", end="", flush=True)
        try:
            me = tg_call(token, "getMe")
        except TelegramApiError as e:
            print(f" ❌ {explain(e)}")
            continue
        print(f" ✅ 机器人 @{me['username']}（{me['first_name']}）")
        cfg.telegram_token = token
        cfg.bot_username = me["username"]
        return


def _describe_sender(message: dict) -> str:
    user = message.get("from") or message.get("chat") or {}
    name = " ".join(filter(None, [user.get("first_name"), user.get("last_name")])) or "未知用户"
    return f"{name}（@{user['username']}）" if user.get("username") else name


def wait_for_chat(cfg: Config, wait_seconds: int = 300) -> int | None:
    """监听机器人收到的消息，返回发消息的人的 chat id。超时或按 Ctrl+C 返回 None。"""
    print(f"\n  👉 请在 Telegram 打开 https://t.me/{cfg.bot_username} ，点底部的「Start」（或随便发一条消息）")
    print(f"  等待中…（最多 {wait_seconds // 60} 分钟，按 Ctrl+C 改为手动输入）")
    offset = None
    deadline = time.time() + wait_seconds
    try:
        while time.time() < deadline:
            try:
                updates = tg_call(cfg.telegram_token, "getUpdates", http_timeout=40,
                                  offset=offset, timeout=25, allowed_updates=["message"])
            except TelegramApiError as e:
                if e.code == 409:
                    print(f"  ❌ {explain(e)}")
                    return None
                print(f"  {explain(e)}，3 秒后重试…")
                time.sleep(3)
                continue
            for update in updates:
                offset = update["update_id"] + 1
                message = update.get("message")
                if not message:
                    continue
                chat_id = message["chat"]["id"]
                if ask_yes_no(f"  收到 {_describe_sender(message)} 的消息（chat id {chat_id}），这是你吗？"):
                    try:  # 告诉 Telegram 这些消息已经处理过，免得机器人启动后再处理一遍
                        tg_call(cfg.telegram_token, "getUpdates", offset=offset, timeout=0)
                    except TelegramApiError:
                        pass
                    return chat_id
        print("  等待超时。")
    except KeyboardInterrupt:
        print()
    return None


def ask_chat_id() -> int:
    print("  手动输入：在 Telegram 里给 @userinfobot 发条消息，它会告诉你的 id。")
    while True:
        text = ask("  请输入 chat id（一串数字）：")
        try:
            return int(text)
        except ValueError:
            print("  格式不对，应该是一串数字，比如 123456789")


def step_timezone(cfg: Config) -> None:
    print("\n【3/3】时区（推送消息里的时间按这个时区显示）")
    for i, (label, tz) in enumerate(TIMEZONES, 1):
        mark = "  ← 当前" if tz == cfg.timezone else ""
        print(f"  {i}. {label}{mark}")
    other = len(TIMEZONES) + 1
    known = [tz for _, tz in TIMEZONES]
    print(f"  {other}. 其他（手动输入）" + ("" if cfg.timezone in known else f"  ← 当前：{cfg.timezone}"))
    while True:
        answer = ask("  请选择（直接回车保留当前）：")
        if not answer:
            return
        if answer.isdigit() and 1 <= int(answer) <= len(TIMEZONES):
            cfg.timezone = TIMEZONES[int(answer) - 1][1]
            return
        if answer == str(other):
            answer = ask("  请输入时区名称（如 Europe/London）：")
        try:
            ZoneInfo(answer)
        except (ZoneInfoNotFoundError, ValueError):
            print("  不认识这个时区，请重新选择")
            continue
        cfg.timezone = answer
        return


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def run_wizard() -> bool:
    """运行配置向导。保存成功返回 True。"""
    cfg = load_config()
    print("=" * 50)
    print("  PriceAlertBot 配置向导（随时可以按 Ctrl+C 取消）")
    print("=" * 50)

    paused = False  # 绑定账号时，如果后台机器人在运行，要先暂停它
    saved = False
    try:
        step_token(cfg)

        print("\n【2/3】绑定你的 Telegram 账号（机器人只听你的，提醒也只发给你）")
        rebind = True
        if cfg.allowed_chat_ids:
            ids = ", ".join(map(str, cfg.allowed_chat_ids))
            rebind = ask(f"  当前已绑定：{ids}。直接回车保留，输入 r 重新绑定：").lower() == "r"
        if rebind:
            if service.running_pid():
                print("  后台推送正在运行，绑定期间需要先暂停它（完成后会自动恢复）")
                service.stop(quiet=True)
                paused = True
            chat_id = wait_for_chat(cfg)
            if chat_id is None:
                chat_id = ask_chat_id()
            cfg.allowed_chat_ids = [chat_id]

        step_timezone(cfg)
        save_config(cfg)
        saved = True
    finally:
        if paused and not saved:
            print("\n配置未保存，正在恢复后台推送…")
            service.start()

    print(f"\n✅ 配置已保存：{CONFIG_FILE}")
    for chat_id in cfg.allowed_chat_ids:
        try:
            tg_call(cfg.telegram_token, "sendMessage", chat_id=chat_id,
                    text="✅ 绑定成功！以后的价格提醒都会发到这里。\n发送 /help 查看使用方法。")
            print("   已经给你的 Telegram 发了一条确认消息，去看看吧")
        except TelegramApiError as e:
            print(f"   ⚠️ 确认消息发送失败：{explain(e)}")

    print()
    if paused or service.running_pid():
        print("正在重启后台推送，让新配置生效…")
        service.restart()
    elif ask_yes_no("现在启动后台推送吗？（同时会设置开机自启）"):
        service.start()
    else:
        print("好的。之后可以随时运行：python main.py start")
    return True
