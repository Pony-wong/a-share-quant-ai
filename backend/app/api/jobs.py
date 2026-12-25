"""极简后台任务管理：耗时操作（组合回测、技术面二次筛选）异步执行并汇报进度。"""
from __future__ import annotations

import threading
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

from ..data.cache import now_cn

_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="job")
_jobs: dict[str, dict] = {}
_lock = threading.Lock()


class Progress:
    def __init__(self, job_id: str):
        self.job_id = job_id

    def __call__(self, done: int, total: int, msg: str = ""):
        with _lock:
            j = _jobs[self.job_id]
            j["progress"] = {"done": done, "total": total, "message": msg}


MAX_JOBS = 50   # 只在内存中保留最近 50 个任务的结果，防止长期运行时内存无限增长


def _prune() -> None:
    done = [k for k, j in _jobs.items() if j["status"] != "running"]
    for k in done[: max(0, len(_jobs) - MAX_JOBS)]:
        _jobs.pop(k, None)


def submit(kind: str, fn: Callable[[Progress], dict]) -> str:
    jid = uuid.uuid4().hex[:12]
    with _lock:
        _prune()
        _jobs[jid] = {"id": jid, "kind": kind, "status": "running", "created_at": now_cn().isoformat(timespec="seconds"),
                      "progress": {"done": 0, "total": 0, "message": "排队中"}, "result": None, "error": None}

    def run():
        try:
            res = fn(Progress(jid))
            with _lock:
                _jobs[jid].update(status="done", result=res)
        except Exception as e:  # noqa: BLE001
            with _lock:
                _jobs[jid].update(status="error", error=f"{type(e).__name__}: {e}", trace=traceback.format_exc()[-1500:])

    _pool.submit(run)
    return jid


def get(jid: str) -> dict | None:
    with _lock:
        j = _jobs.get(jid)
        return dict(j) if j else None
