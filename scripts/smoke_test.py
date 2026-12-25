"""真实启动一遍：用和用户一样的方式拉起服务，请求接口和首页，再停掉。CI 和改代码的人都可以用。

  .env/bin/python scripts/smoke_test.py                       用当前系统的启动文件
  .env/bin/python scripts/smoke_test.py bash scripts/start.sh  指定启动命令
全程断网（外网请求都指向一个关闭的端口），数据放临时目录：不抓行情，也不碰 8765 端口上正在使用的服务和 data/。
"""
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BAT = "启动 A-Share Quant AI.bat"
PORT = int(os.environ.get("ASQ_SMOKE_PORT") or 8775)
URL = f"http://127.0.0.1:{PORT}"
WINDOWS = os.name == "nt"
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def get(path: str) -> tuple[int, bytes]:
    try:
        with OPENER.open(URL + path, timeout=10) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, b""


def up() -> bool:
    try:
        return get("/api/status")[0] == 200
    except OSError:
        return False


def wait_until(cond, seconds: float) -> bool:
    end = time.time() + seconds
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.5)
    return False


def decoder_works() -> bool:
    """新浪的历史日线要用 JS 引擎解码。它自己从磁盘读数据文件，路径里有中文时可能读不到，而且出错会让整个进程崩溃，所以单独开一个进程试。
    引擎用完必须关掉：留到进程退出时，Python 3.13 会一直等它的后台线程，永远退不出来。"""
    code = ("from akshare.stock.cons import hk_js_decode; from py_mini_racer import MiniRacer; js = MiniRacer(); js.eval(hk_js_decode); "
            "ok = js.eval('typeof d') == 'function' and js.eval(\"'中' + 1\") == '中1'; js.close(); raise SystemExit(not ok)")
    return subprocess.run([sys.executable, "-c", code], cwd=ROOT, env={**os.environ, "PYTHONUTF8": "1"}, timeout=120).returncode == 0


def check(ok: bool, what: str) -> None:
    print(("通过  " if ok else "失败  ") + what, flush=True)
    if not ok:
        raise SystemExit(1)


def main() -> None:
    if WINDOWS:
        sys.stdout.reconfigure(encoding="utf-8")
    command = sys.argv[1:] or (["cmd", "/c", str(ROOT / BAT)] if WINDOWS else ["zsh" if sys.platform == "darwin" else "sh", "scripts/start.sh"])
    bat = (ROOT / BAT).read_bytes()
    check(bat.isascii() and bat.count(b"\n") == bat.count(b"\r\n") > 20, "Windows 启动文件是纯 ASCII、CRLF 换行")
    check(not any(b"\r" in f.read_bytes() for f in (ROOT / "scripts").glob("*.sh")), "Shell 脚本是 LF 换行")
    check(decoder_works(), "历史日线的解码组件能用")
    check(not up(), f"端口 {PORT} 空闲")

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        no_net = dict.fromkeys(("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"), "http://127.0.0.1:9")
        env = {**os.environ, **no_net, "ASQ_PORT": str(PORT), "ASQ_DATA_DIR": str(Path(tmp) / "data"), "ASQ_DISABLE_MONITOR": "1", "ASQ_NO_BROWSER": "1", "CI": "1"}
        log = Path(tmp) / "output.txt"
        kw = {"cwd": ROOT, "env": env, "stderr": subprocess.STDOUT, "stdin": subprocess.DEVNULL}
        with open(log, "wb") as out:
            p = subprocess.Popen(command, stdout=out, start_new_session=not WINDOWS, **kw)
            try:
                t0 = time.time()
                check(wait_until(lambda: up() or p.poll() is not None, 180) and p.poll() is None, f"服务启动成功（{time.time() - t0:.1f} 秒）")
                status = json.loads(get("/api/status")[1])
                check(isinstance(status.get("trading_day"), bool) and "sources" in status, f"/api/status 正常：{status['now']} {status['session']}")
                code, page = get("/")
                asset = re.search(rb'src="(/assets/[^"]+\.js)"', page)
                check(code == 200 and b'id="root"' in page and asset is not None, "首页能打开")
                code, js = get(asset.group(1).decode())
                check(code == 200 and len(js) > 10_000, f"首页的脚本能下载（{len(js) // 1024} KB）")
                check(get("/api/no-such-api")[0] == 404, "不存在的接口返回 404")
                check(wait_until(lambda: "请不要关闭这个窗口" in log.read_text("utf-8", "replace"), 10), "窗口里的中文提示没有乱码")
                again = subprocess.run(command, stdout=subprocess.PIPE, timeout=60, **kw)
                check(again.returncode == 0 and "服务已经在运行" in again.stdout.decode("utf-8", "replace"), "再启动一次：只打开网页，不会开出第二个服务")
                if WINDOWS:
                    subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], stdout=subprocess.DEVNULL, check=True)
                else:
                    os.killpg(p.pid, signal.SIGINT)      # 相当于在窗口里按 Ctrl+C
                p.wait(timeout=30)
                check(wait_until(lambda: not up(), 10), "停止后端口已释放")
            except BaseException:
                print("—— 启动窗口的输出 ——\n" + log.read_text("utf-8", "replace")[-6000:], flush=True)
                raise
            finally:
                if p.poll() is None:
                    p.kill()
    print("全部通过")


if __name__ == "__main__":
    main()
