"""FastAPI 入口：python -m uvicorn app.main:app --port 8000（在 backend 目录下）。"""
from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse
from starlette.requests import Request
from fastapi.staticfiles import StaticFiles

from .api import finder, home
from .api.routes import router
from .config import FRONTEND_DIST
from .data.provider import BadSymbol
from .db import get_db
from .services import monitor

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
# 逐请求的访问日志会让 launchd 的 server.log 无限增长；只保留警告及以上（错误仍会记录）
logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
logging.getLogger("httpx").setLevel(logging.WARNING)       # 批量报价的网址很长，每次刷新行情会多写几十 KB
LOG_MAX_BYTES = 20 * 1024 * 1024


def _rotate_server_log() -> None:
    """启动时若 server.log 超过 20MB：复制为 server.log.1 后原地清空（launchd 以追加方式持有文件句柄，不能改名）。"""
    from .config import DATA_DIR
    log = DATA_DIR / "logs" / "server.log"
    try:
        if log.exists() and log.stat().st_size > LOG_MAX_BYTES:
            import shutil
            shutil.copyfile(log, log.with_suffix(".log.1"))
            with open(log, "r+b") as f:
                f.truncate(0)
    except OSError:
        pass


@asynccontextmanager
async def lifespan(app: FastAPI):
    _rotate_server_log()
    get_db()
    if os.environ.get("ASQ_DISABLE_MONITOR") != "1":
        monitor.start_scheduler()
    yield


app = FastAPI(title="A-Share Quant AI", version="1.1.0", lifespan=lifespan,
              description="中国 A 股智能量化分析平台（学习研究用途，不构成投资建议）")
ALLOWED_HOSTS = {"127.0.0.1", "localhost", "testserver"}
ALLOWED_ORIGINS = {"http://localhost:5173", "http://127.0.0.1:5173"}


@app.middleware("http")
async def local_only_guard(request: Request, call_next):
    """本平台只服务本机：
    1. Host 必须是 127.0.0.1/localhost —— 防御 DNS 重绑定（恶意网站把自己的域名解析到 127.0.0.1 来读写本地接口）；
    2. 修改类请求（POST/PUT/PATCH/DELETE）若带 Origin，必须与本站同源 —— 防御跨站请求伪造
       （其他网页在后台悄悄调用“发送测试通知”“重置模拟账户”等接口）。"""
    host = (request.headers.get("host") or "").rsplit(":", 1)[0].strip("[]")
    if host not in ALLOWED_HOSTS:
        return JSONResponse({"detail": "仅允许通过 127.0.0.1 或 localhost 访问"}, status_code=403)
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        origin = request.headers.get("origin")
        if origin and origin != f"{request.url.scheme}://{request.headers.get('host')}" and origin not in ALLOWED_ORIGINS:
            return JSONResponse({"detail": "拒绝跨站请求"}, status_code=403)
    return await call_next(request)


app.add_middleware(GZipMiddleware, minimum_size=2000)
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"], allow_methods=["*"], allow_headers=["*"])


@app.exception_handler(BadSymbol)
def bad_symbol(request: Request, exc: BadSymbol):
    """输错股票代码是使用者的输入问题：统一返回 400 和说明，不当成服务器故障。"""
    return JSONResponse({"detail": str(exc)}, status_code=400)


# 所有接口都要挂在下面的网页兜底路由（/{path:path}）之前
app.include_router(router)
app.include_router(home.router)
app.include_router(finder.router)

if FRONTEND_DIST.exists():
    app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        # 未定义的 /api 地址必须报 404，不能回退成网页（否则会掩盖前端调用错误）
        if path == "api" or path.startswith("api/"):
            raise HTTPException(status_code=404, detail=f"接口不存在：/{path}")
        root = FRONTEND_DIST.resolve()
        f = (root / path).resolve()
        if path and f.is_file() and f.is_relative_to(root):   # 只允许读取前端构建目录内的文件
            return FileResponse(f)
        # index.html 不缓存（资源文件名带哈希，可长期缓存），保证前端更新后立即生效
        return FileResponse(FRONTEND_DIST / "index.html", headers={"Cache-Control": "no-cache"})
