"""安装与启动，macOS、Linux、Windows 共用。

一般不用直接运行它：macOS 双击 .command，Windows 双击 .bat，Linux 运行 bash scripts/start.sh。
  python scripts/launcher.py setup   只安装：在项目里建独立环境 .env/ 并装依赖，不修改系统环境
  python scripts/launcher.py         没装好就先安装，然后启动并打开网页；服务已在运行时只打开网页
可用的环境变量：ASQ_PORT（端口，默认 8765）、ASQ_NO_BROWSER（不自动打开网页）。
只用标准库，而且旧版 Python 也能读懂，这样版本太低时才能给出中文提示。
"""
import hashlib
import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import webbrowser

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKEND = os.path.join(ROOT, "backend")
REQUIREMENTS = os.path.join(ROOT, "requirements.txt")
ENV = os.path.join(ROOT, ".env")
ENV_PY = os.path.join(ENV, "Scripts", "python.exe") if os.name == "nt" else os.path.join(ENV, "bin", "python")
STAMP = os.path.join(ENV, "asq-installed.txt")            # 安装成功后留下的记号
MIN_PYTHON = (3, 11, 5)                                   # akshare 1.20.40 起的要求
MIRROR = "https://pypi.tuna.tsinghua.edu.cn/simple"       # 清华大学镜像，国内下载比官方源快得多
START_TIMEOUT = 180


def say(text):
    print(text, flush=True)


# ----------------------------- 安装 -----------------------------
def python_ok():
    if sys.version_info >= MIN_PYTHON and sys.maxsize > 2 ** 32:
        return True
    say("需要 64 位的 Python {}.{}.{} 或更高版本，现在用的是 {}。".format(*(MIN_PYTHON + (sys.version.split()[0],))))
    say("请从 https://www.python.org/downloads/ 下载安装，然后重新运行。")
    return False


def works(python):
    try:
        return subprocess.call([python, "-c", "import sys"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) == 0
    except OSError:
        return False


def fingerprint():
    with open(REQUIREMENTS, "rb") as f:
        return hashlib.sha256(f.read().replace(b"\r\n", b"\n")).hexdigest()


def installed():
    """依赖是否已按当前的 requirements.txt 装好。上次装到一半被关掉、或更新版本后依赖有变化，都会返回 False。"""
    try:
        with open(STAMP, encoding="utf-8") as f:
            return f.read().strip() == fingerprint() and works(ENV_PY)
    except OSError:
        return False


def pip_sources():
    """下载源的尝试顺序。自己给 pip 配置过源的，以用户的为准；电脑在东八区的先用国内镜像；其余先用官方源。"""
    config = subprocess.run([ENV_PY, "-m", "pip", "config", "list"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout
    if os.environ.get("PIP_INDEX_URL") or b"index-url" in config:
        return [[]]
    mirror = ["-i", MIRROR]
    return [mirror, []] if time.timezone == -8 * 3600 else [[], mirror]


def install_requirements():
    for i, source in enumerate(pip_sources()):
        if i:
            say("下载没有成功，换一个下载源再试一次…")
        if subprocess.call([ENV_PY, "-m", "pip", "install", "--disable-pip-version-check", "-r", REQUIREMENTS] + source) == 0:
            return True
    return False


def setup():
    if not python_ok():
        return 1
    if not works(ENV_PY):
        if os.path.exists(ENV):
            say("项目里的 .env 文件夹已经不能用了，多半是卸载或升级过 Python。请删除 .env 文件夹，然后重新运行。")
            return 1
        say("正在创建独立的 Python 环境（只放在本项目的 .env 文件夹里）…")
        if subprocess.call([sys.executable, "-m", "venv", ENV]) != 0:
            shutil.rmtree(ENV, ignore_errors=True)        # 只清理自己刚建的半成品，否则下次会误以为已经装过
            say("创建失败。Ubuntu / Debian 请先运行：sudo apt install python3-venv")
            return 1
    say("正在安装依赖（第一次需要几分钟）…")
    if not install_requirements():
        say("依赖安装失败，请检查网络后重新运行；已经下载的部分不会重复下载。")
        return 1
    say("正在做首次加载，让以后打开更快…")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        p = subprocess.run([ENV_PY, "-c", "import akshare, app.main"], cwd=BACKEND, env=dict(os.environ, ASQ_DATA_DIR=tmp),
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if p.returncode != 0:
        say(p.stdout.decode("utf-8", "replace")[-3000:])
        say("依赖已经装好，但程序加载失败，错误信息在上面。")
        return 1
    with open(STAMP, "w", encoding="utf-8") as f:
        f.write(fingerprint())
    say("安装完成。")
    return 0


# ----------------------------- 启动 -----------------------------
def probe(url):
    """ready：本平台已在运行；busy：有程序在监听但迟迟不回应；other：端口被别的程序占用；down：没有程序在监听。
    直接连本机，不走系统代理（开着代理软件时，代理会替本机“回应”，造成误判）。"""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url + "/api/status", timeout=5) as r:   # Windows 要 2 秒左右才会报告“没有程序在监听”，不能设得太短
            body = json.loads(r.read().decode("utf-8"))
        return "ready" if isinstance(body, dict) and "trading_day" in body else "other"
    except urllib.error.HTTPError:
        return "other"
    except urllib.error.URLError as e:                    # 没连上
        return "busy" if isinstance(e.reason, socket.timeout) else "down"
    except socket.timeout:                                # 连上了，但没有回应
        return "busy"
    except (OSError, ValueError, http.client.HTTPException):   # 连上了，但回应的不是本平台
        return "other"


def open_page(url):
    say("请用浏览器访问 " + url)
    if os.environ.get("ASQ_NO_BROWSER"):
        return
    if sys.platform == "darwin":
        subprocess.call(["open", url])
    elif os.name == "nt" or os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):   # 没有桌面的 Linux 不要在终端里弹出文字浏览器
        webbrowser.open(url)


def open_when_ready(url):
    deadline = time.time() + START_TIMEOUT
    while time.time() < deadline:
        if probe(url) == "ready":
            open_page(url)
            say("使用期间请不要关闭这个窗口；按 Ctrl+C 停止服务。")
            return
        time.sleep(0.5)
    say("启动时间比平时长很多，请查看上面有没有错误信息。")


def service_url():
    return "http://127.0.0.1:{}".format(int(os.environ.get("ASQ_PORT") or 8765))


def already_handled(url):
    """启动之前先看端口：服务已在运行就只打开网页；被别的程序占用就说明原因。返回退出码，None 表示可以启动。"""
    state = probe(url)
    for _ in range(2):                                    # 服务正忙时多等一会儿，不要误开第二个
        if state != "busy":
            break
        state = probe(url)
    if state == "ready":
        say("服务已经在运行。")
        open_page(url)
        return 0
    if state == "down":
        return None
    port = int(url.rsplit(":", 1)[1])
    say("端口 {} {}。可以稍后再试，或换一个端口：把环境变量 ASQ_PORT 设成 {} 再启动。".format(
        port, "上有程序在运行，但一直没有回应" if state == "busy" else "被别的程序占用了", port + 1))
    return 1


def start():
    url = service_url()
    say("正在启动…（第一次可能要 1–2 分钟，之后几秒）")
    threading.Thread(target=open_when_ready, args=(url,), daemon=True).start()
    import uvicorn
    os.chdir(BACKEND)
    try:
        uvicorn.run("app.main:app", host="127.0.0.1", port=int(url.rsplit(":", 1)[1]), app_dir=BACKEND)
    except SystemExit as e:
        if e.code:
            say("服务启动失败，请查看上面的错误信息。")
        raise
    return 0


def run_in_env():
    """换成 .env 里的 Python 来启动。"""
    args = [ENV_PY, os.path.abspath(__file__), "start"]
    os.environ["PYTHONUTF8"] = "1"                        # 中文 Windows 的默认编码是 GBK，统一成 UTF-8
    if os.name != "nt":
        os.execv(ENV_PY, args)
    p = subprocess.Popen(args)
    while True:
        try:
            return p.wait()
        except KeyboardInterrupt:                         # Ctrl+C 已经同时发给了服务进程，等它自己收尾
            pass


def main(argv):
    if os.name == "nt":
        sys.stdout.reconfigure(encoding="utf-8")
    command = argv[0] if argv else ""
    if command == "setup":
        return setup()
    if command == "start":
        return start()
    if command:
        say(__doc__)
        return 2
    code = already_handled(service_url())                 # 必须在检查依赖之前：服务运行时不去动它正在用的环境
    if code is None and not installed():
        code = setup() or None
    return run_in_env() if code is None else code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
