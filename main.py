"""
PriceAlertBot 程序入口。

  python main.py            打开交互菜单
  python main.py setup      配置向导
  python main.py start      启动后台推送（并开机自启）
  python main.py stop       停止后台推送（并取消开机自启）
  python main.py status     查看状态
  python main.py help       查看全部命令

第一次运行时会自动在代码目录下创建虚拟环境（.venv）并安装依赖，
之后都会用虚拟环境里的 Python 运行，不会弄乱你电脑上的 Python。
这个文件只用 Python 自带的模块，所以在装好依赖之前也能运行。
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VENV = ROOT / ".venv"
REQUIREMENTS = ROOT / "requirements.txt"
STAMP = VENV / ".requirements-installed"  # 记录装过哪个版本的依赖列表


def venv_python() -> Path:
    return VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def in_venv() -> bool:
    return Path(sys.prefix).resolve() == VENV.resolve()


def ensure_venv() -> None:
    """确保依赖已安装，并且当前是用虚拟环境里的 Python 在运行。"""
    if in_venv():
        return

    if not venv_python().exists():
        print("第一次运行：正在创建虚拟环境…", flush=True)
        if subprocess.run([sys.executable, "-m", "venv", str(VENV)]).returncode != 0:
            shutil.rmtree(VENV, ignore_errors=True)  # 删掉创建了一半的环境，下次重新来
            print("\n❌ 创建虚拟环境失败。")
            if os.name != "nt":
                print("Ubuntu / Debian 请先运行：sudo apt install -y python3-venv ，然后重新运行本程序。")
            sys.exit(1)

    wanted = REQUIREMENTS.read_text(encoding="utf-8")
    if not STAMP.exists() or STAMP.read_text(encoding="utf-8") != wanted:
        print("正在安装依赖（只需要一次，大约 1-2 分钟）…", flush=True)
        r = subprocess.run([str(venv_python()), "-m", "pip", "install", "-q",
                            "--disable-pip-version-check", "-r", str(REQUIREMENTS)])
        if r.returncode != 0:
            print(f"\n❌ 依赖安装失败，请检查网络后重试。如果反复失败，可以删掉 {VENV} 文件夹再试。")
            sys.exit(1)
        STAMP.write_text(wanted, encoding="utf-8")

    # 用虚拟环境里的 Python 重新运行自己
    proc = subprocess.Popen([str(venv_python()), str(ROOT / "main.py"), *sys.argv[1:]])
    while True:
        try:
            sys.exit(proc.wait())
        except KeyboardInterrupt:
            continue  # Ctrl+C 交给子进程自己处理，这里继续等它结束


def main() -> None:
    if sys.version_info < (3, 9):
        sys.exit("需要 Python 3.9 或更高版本，当前是 " + sys.version.split()[0])
    # Windows 终端有时用 GBK 编码，打印表情符号会报错，统一改成 UTF-8
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    ensure_venv()

    import cli
    sys.exit(cli.main(sys.argv[1:]))


if __name__ == "__main__":
    main()
