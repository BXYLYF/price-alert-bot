"""
命令行界面：交互菜单 + 各个命令。

  python main.py            打开菜单（适合新手，按数字选择）
  python main.py <命令>     直接执行某个命令（适合服务器、脚本）
"""

from __future__ import annotations

import asyncio
import logging
import sys
import time
from logging.handlers import RotatingFileHandler

import service
from config import ALERTS_FILE, HOME, LOG_FILE, ensure_home, load_config
from storage import AlertStore

NOT_READY = "还没有完成配置，请先运行配置向导：python main.py setup"


# ---------------------------------------------------------------------------
# 各个命令
# ---------------------------------------------------------------------------

def cmd_setup() -> int:
    import wizard

    try:
        wizard.run_wizard()
    except KeyboardInterrupt:
        print("\n已取消，配置没有保存。")
        return 1
    return 0


def cmd_start() -> int:
    if not load_config().is_ready:
        print(NOT_READY)
        return 1
    return 0 if service.start() else 1


def cmd_stop() -> int:
    service.stop()
    return 0


def cmd_restart() -> int:
    if not load_config().is_ready:
        print(NOT_READY)
        return 1
    return 0 if service.restart() else 1


def _fmt_duration(seconds: float) -> str:
    minutes = int(seconds // 60)
    days, minutes = divmod(minutes, 24 * 60)
    hours, minutes = divmod(minutes, 60)
    if days:
        return f"{days} 天 {hours} 小时"
    if hours:
        return f"{hours} 小时 {minutes} 分钟"
    return f"{minutes} 分钟"


def cmd_status() -> int:
    cfg = load_config()
    pid = service.running_pid()
    auto = service.autostart_enabled()
    print("📊 PriceAlertBot 状态")
    if pid:
        print(f"  运行状态：✅ 运行中（PID {pid}，已运行 {_fmt_duration(service.uptime_seconds(pid))}）")
    else:
        print("  运行状态：⏹ 未运行")
    if auto is None:
        print(f"  开机自启：{service.autostart_description()}")
    else:
        print(f"  开机自启：{'✅ 已开启' if auto else '⏹ 未开启'}（{service.autostart_description()}）")
    print(f"  机器人：  {'@' + cfg.bot_username if cfg.bot_username else '未配置'}")
    print(f"  绑定账号：{', '.join(map(str, cfg.allowed_chat_ids)) or '未绑定'}")
    print(f"  时区：    {cfg.timezone}")
    print(f"  提醒数量：{len(AlertStore(ALERTS_FILE).alerts)} 条")
    print(f"  数据目录：{HOME}")
    return 0


def cmd_logs(lines: int = 40) -> int:
    if not LOG_FILE.exists():
        print("还没有日志（机器人还没运行过）。")
        return 0
    text = LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()
    print(f"📜 最近 {min(lines, len(text))} 行日志（完整日志：{LOG_FILE}）\n")
    print("\n".join(text[-lines:]))
    return 0


def cmd_test() -> int:
    from wizard import TelegramApiError, explain, tg_call

    cfg = load_config()
    if not cfg.is_ready:
        print(NOT_READY)
        return 1
    ok = True
    for chat_id in cfg.allowed_chat_ids:
        try:
            tg_call(cfg.telegram_token, "sendMessage", chat_id=chat_id,
                    text="🔔 测试推送：PriceAlertBot 可以正常给你发消息！")
            print(f"✅ 已发送到 {chat_id}，去 Telegram 看看吧")
        except TelegramApiError as e:
            print(f"❌ 发送到 {chat_id} 失败：{explain(e)}")
            ok = False
    return 0 if ok else 1


def _setup_logging() -> None:
    ensure_home()
    formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    handlers: list[logging.Handler] = [
        RotatingFileHandler(LOG_FILE, maxBytes=1_000_000, backupCount=2, encoding="utf-8")
    ]
    if sys.stderr is not None:  # 后台运行（pythonw）时没有终端，只写文件
        handlers.append(logging.StreamHandler())
    for h in handlers:
        h.setFormatter(formatter)
    logging.basicConfig(level=logging.INFO, handlers=handlers, force=True)
    for noisy in ("httpx", "apscheduler"):  # 这两个库每次联网/每次定时任务都会打印，太吵
        logging.getLogger(noisy).setLevel(logging.WARNING)


def cmd_run() -> int:
    """在当前窗口运行机器人。后台服务和开机自启最终也是调用这个命令。"""
    cfg = load_config()
    if not cfg.telegram_token:
        print(NOT_READY)
        return 1
    pid = service.running_pid()
    if pid:
        print(f"机器人已经在运行了（PID {pid}）。同一个机器人只能运行一份，")
        print("如果想在当前窗口调试，请先停止后台推送：python main.py stop")
        return 1

    _setup_logging()
    log = logging.getLogger("pricebot")
    service.write_pid()
    print("正在启动…（第一次加载要几秒，按 Ctrl+C 停止）", flush=True)

    import bot  # 放到这里才导入：这些库比较大，其它命令用不到
    from telegram.error import InvalidToken

    try:
        while True:
            asyncio.set_event_loop(asyncio.new_event_loop())
            try:
                bot.run_bot(cfg)
                break  # 正常退出（按了 Ctrl+C 或收到停止信号）
            except InvalidToken:
                log.error("token 无效（可能在 BotFather 里重置过），请重新运行配置向导：python main.py setup")
                return 1
            except Exception:
                # 比如开机时网络还没连上。等一会儿自动重试，而不是直接退出
                log.exception("机器人异常退出，10 秒后自动重启")
                time.sleep(10)
    except KeyboardInterrupt:
        pass
    finally:
        service.clear_pid()
    log.info("机器人已停止")
    return 0


# ---------------------------------------------------------------------------
# 菜单
# ---------------------------------------------------------------------------

COMMANDS = {
    "setup":   ("配置向导（token / 绑定账号 / 时区）", cmd_setup),
    "start":   ("启动后台推送（并开机自启）", cmd_start),
    "stop":    ("停止后台推送（并取消开机自启）", cmd_stop),
    "restart": ("重启后台推送", cmd_restart),
    "status":  ("查看状态", cmd_status),
    "logs":    ("查看最近日志", cmd_logs),
    "test":    ("发送一条测试推送", cmd_test),
    "run":     ("在当前窗口运行（调试用，Ctrl+C 停止）", cmd_run),
}


def print_usage() -> None:
    print("用法：python main.py [命令]   （不带命令则打开菜单）\n")
    for name, (desc, _) in COMMANDS.items():
        print(f"  {name:<8} {desc}")


def menu() -> int:
    if not load_config().is_ready:
        print("👋 欢迎使用 PriceAlertBot！看起来是第一次使用，先来完成配置。\n")
        cmd_setup()

    names = list(COMMANDS)
    while True:
        pid = service.running_pid()
        state = f"✅ 后台运行中（PID {pid}）" if pid else "⏹ 未运行"
        print("\n" + "=" * 50)
        print(f"  PriceAlertBot 价格预警机器人   {state}")
        print("=" * 50)
        for i, name in enumerate(names, 1):
            print(f"  {i}. {COMMANDS[name][0]}")
        print("  0. 退出")

        choice = input("\n请输入数字：").strip()
        if choice in ("0", "q", "exit"):
            return 0
        if not (choice.isdigit() and 1 <= int(choice) <= len(names)):
            continue
        print()
        try:
            COMMANDS[names[int(choice) - 1]][1]()
        except KeyboardInterrupt:
            print("\n已取消")
        input("\n按回车返回菜单…")


def main(argv: list[str]) -> int:
    try:
        if not argv:
            return menu()
        name = argv[0].lower()
        if name in COMMANDS:
            return COMMANDS[name][1]() or 0
        if name not in ("-h", "--help", "help"):
            print(f"不认识的命令：{argv[0]}\n")
        print_usage()
        return 0 if name in ("-h", "--help", "help") else 2
    except (KeyboardInterrupt, EOFError):
        print("\n再见！")
        return 0
