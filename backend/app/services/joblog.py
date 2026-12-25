"""后台任务的运行记录：有没有跑、跑成了没有、没成是为什么，都写进 job_run 表，在“数据从哪来”页面能看到。

- 开始时先写一行；中途断电或关机，这一行会一直没有结束时间，下次启动时标成“没有做完”；
- 任务里的异常写进说明，不再往外抛：一个任务失败不会影响其他任务和网页；
- 只保留最近约 500 条，但每个任务至少留 3 条，否则一天跑一次的任务会被十分钟一次的任务挤掉。
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Callable

from ..config import CN_TZ
from ..data.cache import now_cn
from ..db import get_db

log = logging.getLogger("joblog")
KEEP_TOTAL, KEEP_PER_JOB = 500, 3
MESSAGE_MAX = 500

# 中文名和显示顺序。表里只存编号，服务重启后也能从这里查到中文名
LABELS = {
    "warm": "准备首页数据",
    "close_snapshot": "抓取收盘行情",
    "universe": "更新股票名单和主力资金",
    "hot_daily": "记录每天的热搜榜",
    "monitor": "检查提醒条件、撮合模拟委托",
    "paper_close": "结算模拟账户",
    "predictions": "记录并核对走势预测",
    "fundamentals": "更新财务数据",
    "backup": "备份你的数据",
    "purge": "清理过期缓存",
}


def run(name: str, label: str, fn: Callable[[], Any]) -> Any:
    """运行 fn 并记录结果，返回 fn 的返回值；fn 抛出异常时返回 {"ok": False, "message": 原因}。

    fn 可以返回字符串（直接当说明），或字典：ok（默认成功）、message（说明）、skipped（没有运行的原因）。"""
    LABELS.setdefault(name, label)
    rid = _start(name)
    try:
        result = fn()
    except Exception as e:  # noqa: BLE001 —— 后台任务的异常只记录，不外抛
        log.exception("后台任务“%s”失败", label)
        result = {"ok": False, "message": str(e).strip() or type(e).__name__}
    ok, message = _describe(result)
    _finish(rid, ok, message)
    return result


def _start(name: str) -> int | None:
    try:
        return get_db().execute("INSERT INTO job_run (name, started_at) VALUES (?, ?) RETURNING id", [name, now_cn()])[0][0]
    except Exception:  # noqa: BLE001 —— 记不上日志也要让任务照常运行
        log.exception("任务记录写入失败")
        return None


def _finish(rid: int | None, ok: bool, message: str) -> None:
    if rid is None:
        return
    try:
        db = get_db()
        db.execute("UPDATE job_run SET finished_at=?, ok=?, message=? WHERE id=?", [now_cn(), ok, message[:MESSAGE_MAX], rid])
        db.execute(
            "DELETE FROM job_run WHERE id IN (SELECT id FROM ("
            "SELECT id, row_number() OVER (ORDER BY started_at DESC, id DESC) AS r, "
            "row_number() OVER (PARTITION BY name ORDER BY started_at DESC, id DESC) AS k FROM job_run) WHERE r > ? AND k > ?)",
            [KEEP_TOTAL, KEEP_PER_JOB])
    except Exception:  # noqa: BLE001
        log.exception("任务记录写入失败")


def _describe(result: Any) -> tuple[bool, str]:
    if isinstance(result, str):
        return True, result
    if not isinstance(result, dict):
        return True, ""
    if result.get("skipped"):
        return True, f"这次不用做：{result['skipped']}"
    if result.get("message"):
        return result.get("ok") is not False, str(result["message"])
    parts = [f"{k} {v}" for k, v in result.items() if isinstance(v, (int, float, str)) and not isinstance(v, bool)]
    if result.get("errors"):
        parts.append("问题：" + "；".join(str(e) for e in list(result["errors"])[:3]))
    return result.get("ok") is not False, "；".join(parts)


def latest() -> list[dict]:
    """每个任务最近一次的结果，按 LABELS 的顺序。还没有运行过的任务也列出来，免得“从来没跑”被当成没有问题。"""
    rows = {r["name"]: r for r in get_db().query_dicts(
        "SELECT name, ok, started_at, finished_at, message FROM job_run "
        "QUALIFY row_number() OVER (PARTITION BY name ORDER BY started_at DESC, id DESC) = 1")}
    out = []
    for name in [*LABELS, *sorted(set(rows) - set(LABELS))]:
        r = rows.get(name)
        if r is None:
            out.append({"name": name, "label": LABELS.get(name, name), "ok": None, "started_at": None, "finished_at": None, "message": "还没有运行过"})
            continue
        for k in ("started_at", "finished_at"):
            r[k] = r[k].astimezone(CN_TZ) if r[k] else None
        out.append({"name": name, "label": LABELS.get(name, name), "ok": r["ok"], "started_at": r["started_at"], "finished_at": r["finished_at"],
                    "message": r["message"] or ("正在运行" if r["finished_at"] is None else "")})
    return out


def last_ok(name: str) -> datetime | None:
    """最近一次成功运行的开始时间。"""
    at = get_db().execute("SELECT max(started_at) FROM job_run WHERE name=? AND ok", [name])[0][0]
    return at.astimezone(CN_TZ) if at else None


def mark_interrupted() -> int:
    """服务启动时调用：上次运行到一半就停掉的任务（关机、断电、被强制退出）标成没有做完。"""
    return len(get_db().execute("UPDATE job_run SET ok=false, finished_at=?, message='服务中途停了，这次没有做完' "
                                "WHERE finished_at IS NULL RETURNING id", [now_cn()]))
