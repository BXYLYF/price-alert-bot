"""
后台运行 & 开机自启 —— 让机器人不用开着窗口也能一直工作。

不同系统的做法不一样：
  Windows：用 pythonw.exe 在后台运行（没有黑窗口）；
           开机自启写在注册表"当前用户启动项"里，登录 Windows 后自动启动，不需要管理员权限。
  Linux：  有 systemd（绝大多数发行版和云服务器都有）就注册成 systemd 服务：
           崩溃自动重启、开机自启。root 用户注册系统服务，普通用户注册用户服务。
           没有 systemd 时直接在后台运行（这种情况不会开机自启）。

为了避免同一个机器人同时运行两份（Telegram 不允许），运行中的进程会把
自己的进程号（PID）写进 pricebot.pid，启动前先检查它。
"""

from __future__ import annotations

import getpass
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import psutil

from config import HOME, PID_FILE, ROOT, ensure_home

SERVICE_NAME = "pricebot"
MAIN_SCRIPT = ROOT / "main.py"
WIN_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
WIN_RUN_NAME = "PriceAlertBot"

IS_WINDOWS = os.name == "nt"


# ---------------------------------------------------------------------------
# 进程号文件：记录"机器人正在运行"
# ---------------------------------------------------------------------------

def write_pid() -> None:
    ensure_home()
    PID_FILE.write_text(str(os.getpid()))


def clear_pid() -> None:
    try:
        if PID_FILE.read_text().strip() == str(os.getpid()):
            PID_FILE.unlink()
    except OSError:
        pass


def running_pid() -> int | None:
    """机器人正在运行就返回它的 PID，否则返回 None。"""
    try:
        pid = int(PID_FILE.read_text().strip())
        written_at = PID_FILE.stat().st_mtime
        proc = psutil.Process(pid)
        # 进程如果是在 pid 文件写入之后才创建的，说明这个 PID 已经被别的程序复用了
        if proc.create_time() > written_at + 1 or proc.status() == psutil.STATUS_ZOMBIE:
            return None
        return pid
    except (OSError, ValueError, psutil.Error):
        return None


def uptime_seconds(pid: int) -> float:
    try:
        return time.time() - psutil.Process(pid).create_time()
    except psutil.Error:
        return 0.0


def _terminate(pid: int) -> None:
    try:
        proc = psutil.Process(pid)
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except psutil.TimeoutExpired:
            proc.kill()
    except psutil.Error:
        pass
    try:
        PID_FILE.unlink()
    except OSError:
        pass


def _wait_until_running(timeout: float = 20) -> int | None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        pid = running_pid()
        if pid:
            return pid
        time.sleep(0.5)
    return None


# ---------------------------------------------------------------------------
# 直接在后台启动一个进程
# ---------------------------------------------------------------------------

def _background_python() -> str:
    """Windows 上用 pythonw.exe：它和 python.exe 一样，只是不会弹出黑色的命令行窗口。"""
    exe = Path(sys.executable)
    if IS_WINDOWS and exe.with_name("pythonw.exe").exists():
        return str(exe.with_name("pythonw.exe"))
    return str(exe)


def _spawn_background() -> None:
    cmd = [_background_python(), str(MAIN_SCRIPT), "run"]
    kwargs = dict(cwd=ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                  stderr=subprocess.DEVNULL, close_fds=True)
    if IS_WINDOWS:
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        try:  # 尽量脱离当前终端，关掉窗口也不受影响
            subprocess.Popen(cmd, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, **kwargs)
        except OSError:
            subprocess.Popen(cmd, creationflags=flags, **kwargs)
    else:
        subprocess.Popen(cmd, start_new_session=True, **kwargs)  # 新会话：退出 SSH 也不会被关掉


# ---------------------------------------------------------------------------
# Windows：注册表启动项
# ---------------------------------------------------------------------------

def _win_set_autostart(enable: bool) -> None:
    import winreg

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, WIN_RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if enable:
            command = subprocess.list2cmdline([_background_python(), str(MAIN_SCRIPT), "run"])
            winreg.SetValueEx(key, WIN_RUN_NAME, 0, winreg.REG_SZ, command)
        else:
            try:
                winreg.DeleteValue(key, WIN_RUN_NAME)
            except FileNotFoundError:
                pass


def _win_autostart_enabled() -> bool:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, WIN_RUN_KEY) as key:
            winreg.QueryValueEx(key, WIN_RUN_NAME)
        return True
    except FileNotFoundError:
        return False


# ---------------------------------------------------------------------------
# Linux：systemd 服务
# ---------------------------------------------------------------------------

def _is_root() -> bool:
    return hasattr(os, "geteuid") and os.geteuid() == 0


def has_systemd() -> bool:
    return (sys.platform.startswith("linux") and shutil.which("systemctl") is not None
            and Path("/run/systemd/system").exists())


def _systemctl(*args: str) -> subprocess.CompletedProcess:
    base = ["systemctl"] if _is_root() else ["systemctl", "--user"]
    return subprocess.run(base + list(args), capture_output=True, text=True)


def _unit_path() -> Path:
    if _is_root():
        return Path("/etc/systemd/system") / f"{SERVICE_NAME}.service"
    config_dir = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return config_dir / "systemd" / "user" / f"{SERVICE_NAME}.service"


def _unit_text() -> str:
    return f"""[Unit]
Description=PriceAlertBot - Telegram price alerts
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory={ROOT}
ExecStart="{sys.executable}" "{MAIN_SCRIPT}" run
Environment=PYTHONUNBUFFERED=1
Environment="PRICEBOT_HOME={HOME}"
Restart=always
RestartSec=10

[Install]
WantedBy={"multi-user.target" if _is_root() else "default.target"}
"""


def _enable_linger() -> None:
    """
    普通用户的 systemd 服务默认在"退出登录"后就会停止。
    开启 linger 后，即使没有登录（比如服务器重启后），服务也会自动运行。
    """
    user = getpass.getuser()
    r = subprocess.run(["loginctl", "show-user", user, "-p", "Linger"], capture_output=True, text=True)
    if "Linger=yes" in r.stdout:
        return
    r = subprocess.run(["loginctl", "enable-linger", user], capture_output=True, text=True)
    if r.returncode != 0:
        print("  ⚠️ 没能开启 linger，退出登录后机器人可能会停止。请手动运行：")
        print(f"     sudo loginctl enable-linger {user}")


def _systemd_start() -> bool:
    path = _unit_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_unit_text(), encoding="utf-8")
    for args in (["daemon-reload"], ["enable", "--now", SERVICE_NAME]):
        r = _systemctl(*args)
        if r.returncode != 0:
            print(f"  systemctl {' '.join(args)} 失败：{r.stderr.strip()}")
            return False
    if not _is_root():
        _enable_linger()
    return True


def _systemd_installed() -> bool:
    return has_systemd() and _unit_path().exists()


# ---------------------------------------------------------------------------
# 对外接口
# ---------------------------------------------------------------------------

def autostart_enabled() -> bool | None:
    """开机自启是否已开启。None 表示这个系统不支持。"""
    if IS_WINDOWS:
        return _win_autostart_enabled()
    if _systemd_installed():
        return _systemctl("is-enabled", SERVICE_NAME).stdout.strip() == "enabled"
    return False if has_systemd() else None


def autostart_description() -> str:
    if IS_WINDOWS:
        return "登录 Windows 后自动启动"
    if has_systemd():
        kind = "系统服务" if _is_root() else "用户服务"
        return f"systemd {kind}，开机自启、崩溃自动重启"
    return "不支持（没有检测到 systemd）"


def start() -> bool:
    """启动后台推送，并开启开机自启。"""
    pid = running_pid()
    if pid:
        print(f"✅ 后台推送已经在运行了（PID {pid}）")
        return True

    autostart = True
    if IS_WINDOWS:
        _win_set_autostart(True)
        _spawn_background()
    elif has_systemd():
        if not _systemd_start():
            print("  改为直接在后台运行（这种方式不会开机自启）")
            autostart = False
            _spawn_background()
    else:
        autostart = False
        _spawn_background()

    print("启动中…", end="", flush=True)
    pid = _wait_until_running()
    if not pid:
        print(" ❌ 启动失败。查看日志找原因：python main.py logs")
        return False
    print(f" ✅ 后台推送已启动（PID {pid}）")
    if autostart:
        print(f"   开机自启：已开启（{autostart_description()}）")
    else:
        print("   开机自启：当前系统不支持，重启电脑后需要重新运行 start")
    return True


def stop(quiet: bool = False) -> None:
    """停止后台推送，并取消开机自启。"""
    if IS_WINDOWS:
        _win_set_autostart(False)
    elif _systemd_installed():
        r = _systemctl("disable", "--now", SERVICE_NAME)
        if r.returncode != 0 and not quiet:
            print(f"  systemctl disable 失败：{r.stderr.strip()}")
    pid = running_pid()
    if pid:
        _terminate(pid)
    if not quiet:
        print("⏹ 已停止后台推送，并取消了开机自启")


def restart() -> bool:
    stop(quiet=True)
    return start()
