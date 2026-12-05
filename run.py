#!/usr/bin/env python3
"""QTW 一键启动：双击本文件即可（Windows / macOS / Linux 都行，不需要命令行）。

它会自动：
  1. 首次运行时创建虚拟环境 .venv 并安装依赖（国内网络失败会自动换清华镜像重试）；
  2. 检测能否连上 OKX，连不上时自动寻找本机代理（Clash 7890 / 7897、v2rayN 10809 等）；
  3. 启动服务，并自动用浏览器打开首页；
  4. 已经在运行就只打开页面，不会重复启动。

关掉这个窗口 = 停止服务（自动交易也会停止）。默认纸面模式，不会下真实订单。
下面「可改设置」里的值可以按需修改（用记事本打开本文件即可）。
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
import traceback
import urllib.request
import webbrowser
from pathlib import Path

# ======================= 可改设置 =======================
PORT = 8787                 # 页面端口；被占用时改成别的，比如 9000
OPEN_PAGE = "/"             # 启动后打开的页面："/" 首页，"/#/auto" 量化自动交易
PROXY = ""                  # 代理："" = 自动检测；"none" = 强制直连；或填 "http://127.0.0.1:7890"
OPEN_BROWSER = True         # 启动后是否自动打开浏览器
# =======================================================

ROOT = Path(__file__).resolve().parent
VENV = ROOT / ".venv"
VENV_PY = VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
HOST = "0.0.0.0"           # 监听地址："0.0.0.0" = 局域网其他设备也能打开；"127.0.0.1" = 只允许本机
# 浏览器 / 健康检查始终走本机地址（http://0.0.0.0 在 Windows 浏览器里打不开）
URL = f"http://{'127.0.0.1' if HOST in ('0.0.0.0', '::', '') else HOST}:{PORT}"
MIRROR = "https://pypi.tuna.tsinghua.edu.cn/simple"
NEEDED = "import fastapi, uvicorn, pandas, numpy, requests, yaml, cryptography, websockets, httpx"
COMMON_PROXY_PORTS = (7890, 7897, 10809, 10808, 1080, 8889, 20171)


def lan_ip() -> str:
    """本机局域网 IP（UDP connect 不发包，只用来选出出口网卡）。"""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as u:
            u.connect(("10.255.255.255", 1))
            return u.getsockname()[0]
    except OSError:
        return "本机IP"


def say(msg: str = "") -> None:
    print(msg, flush=True)


def pause_exit(code: int = 1) -> None:
    """双击运行时窗口会立刻关掉，出错时停一下让人看清原因。"""
    try:
        input("\n按回车键关闭窗口 …")
    except (EOFError, KeyboardInterrupt):
        pass
    sys.exit(code)


def healthy(timeout: float = 2.0) -> bool:
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # 本机地址不走代理
        with opener.open(f"{URL}/api/health", timeout=timeout) as r:
            return r.status == 200 and b'"ok"' in r.read()
    except Exception:  # noqa: BLE001
        return False


def open_page() -> None:
    if OPEN_BROWSER:
        webbrowser.open(URL + OPEN_PAGE)


# ---------------- 第 1 步：虚拟环境与依赖（用任意 Python 运行） ----------------
def in_venv() -> bool:
    try:
        return Path(sys.executable).resolve() == VENV_PY.resolve()
    except OSError:
        return False


def deps_ok(py: Path) -> bool:
    return subprocess.run([str(py), "-c", NEEDED], cwd=ROOT, capture_output=True).returncode == 0


def pip_install(py: Path) -> None:
    req = str(ROOT / "requirements.txt")
    base = [str(py), "-m", "pip", "install", "--disable-pip-version-check", "-r", req]
    say("安装依赖（首次需要几分钟）…")
    if subprocess.run(base, cwd=ROOT).returncode == 0:
        return
    say(f"\n默认源安装失败，改用清华镜像重试：{MIRROR}")
    if subprocess.run(base + ["-i", MIRROR], cwd=ROOT).returncode != 0:
        raise RuntimeError("依赖安装失败。请检查网络，或在本文件里把 PROXY 设成你的代理地址后重试。")


def bootstrap() -> None:
    if sys.version_info < (3, 10):
        raise RuntimeError(f"需要 Python 3.10 或更新版本，当前是 {sys.version.split()[0]}。请到 python.org 安装新版。")
    if not VENV_PY.exists():
        say("首次运行：创建虚拟环境 .venv …")
        subprocess.run([sys.executable, "-m", "venv", str(VENV)], cwd=ROOT, check=True)
    if not deps_ok(VENV_PY):
        pip_install(VENV_PY)
    # 用虚拟环境里的 Python 重新运行本文件（第 2 步）
    code = subprocess.run([str(VENV_PY), str(Path(__file__).resolve()), *sys.argv[1:]], cwd=ROOT).returncode
    sys.exit(code)


# ---------------- 第 2 步：网络与代理 ----------------
def _reach(proxy: str | None, timeout: float = 6.0) -> bool:
    handler = urllib.request.ProxyHandler({"http": proxy, "https": proxy} if proxy else {})
    try:
        with urllib.request.build_opener(handler).open("https://www.okx.com/api/v5/public/time", timeout=timeout) as r:
            return r.status == 200
    except Exception:  # noqa: BLE001
        return False


def _port_open(port: int) -> bool:
    import socket
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


def setup_proxy() -> None:
    p = (PROXY or "").strip()
    if p:
        os.environ["QTW_PROXY"] = p
        say(f"代理：{'直连（不使用代理）' if p.lower() == 'none' else p}（来自 run.py 设置）")
        return
    if os.environ.get("QTW_PROXY"):
        say(f"代理：{os.environ['QTW_PROXY']}（来自环境变量 QTW_PROXY）")
        return
    env = next((os.environ.get(k) for k in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY") if os.environ.get(k)), None)
    if env:
        say(f"代理：{env}（来自系统环境变量）")
        return
    say("检测网络：直连 OKX …")
    if _reach(None):
        say("  直连正常")
        return
    for port in COMMON_PROXY_PORTS:
        if _port_open(port):
            cand = f"http://127.0.0.1:{port}"
            say(f"  直连不通，试本机代理 {cand} …")
            if _reach(cand):
                os.environ["QTW_PROXY"] = cand
                say(f"  使用代理 {cand}")
                return
    say("  ⚠ 连不上 OKX，也没找到可用的本机代理。")
    say("    服务仍会启动：Gate 行情通常可用，OKX 会自动改用 REST 重试。")
    say("    如需代理：先打开 Clash 等代理软件，或在 run.py 里填 PROXY 后重新双击。")


# ---------------- 第 3 步：启动服务 ----------------
def serve() -> None:
    os.chdir(ROOT)
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    if healthy():
        say(f"QTW 已经在运行：{URL}  → 直接打开页面")
        open_page()
        time.sleep(2)
        return
    import socket
    with socket.socket() as s:
        try:
            s.bind((HOST, PORT))
        except OSError:
            say(f"端口 {PORT} 已被其他程序占用（不是 QTW）。")
            say("用记事本打开 run.py，把 PORT 改成别的数字（如 9000）后重新双击。")
            pause_exit(1)
    os.environ.setdefault("QTW_ALLOW_LIVE_ORDERS", "0")  # 双击启动默认不允许实盘发单（实盘另需在页面里过闸门）
    (ROOT / "data").mkdir(exist_ok=True)
    (ROOT / "output").mkdir(exist_ok=True)
    setup_proxy()

    import threading

    import uvicorn

    def opener():
        for _ in range(120):
            if healthy(1.0):
                say("")
                say("=" * 60)
                say(f"  QTW 已启动：{URL}{OPEN_PAGE}")
                if HOST in ("0.0.0.0", "::", ""):
                    say(f"  局域网访问：http://{lan_ip()}:{PORT}/  （页面没有登录，同一网络里的人都能操作，只在可信网络使用）")
                say("  默认纸面模式，不会下真实订单。")
                say("  关闭本窗口（或按 Ctrl+C）即停止服务和自动交易。")
                say("=" * 60)
                open_page()
                return
            time.sleep(0.5)
        say(f"⚠ 服务 60 秒内没有就绪，请看上面的日志；也可以手动打开 {URL}{OPEN_PAGE}")

    threading.Thread(target=opener, daemon=True).start()
    say(f"启动服务 {URL} …（首次拉取行情可能要十几秒）")
    try:
        uvicorn.run("qtw.app:app", host=HOST, port=PORT, log_level="info")
    except KeyboardInterrupt:
        pass
    say("服务已停止。")


def main() -> None:
    try:
        if not in_venv():
            bootstrap()
        else:
            serve()
    except SystemExit:
        raise
    except KeyboardInterrupt:
        say("已取消。")
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        say(f"\n启动失败：{e}")
        if "address" in str(e).lower() or "10048" in str(e):
            say(f"端口 {PORT} 可能被占用：用记事本打开 run.py，把 PORT 改成别的数字（如 9000）。")
        pause_exit(1)


if __name__ == "__main__":
    main()
