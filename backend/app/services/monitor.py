"""后台定时任务：检查提醒条件、撮合模拟委托、准备行情、记录热搜榜和走势预测、备份数据。

每次运行的结果都由 joblog 写进 job_run 表，在“数据从哪来”页面能看到。时间表见 _jobs()。

可随 Web 服务一起运行（默认），也可单独运行：
    python -m app.services.monitor --once     # 立即检查一次提醒条件
    python -m app.services.monitor            # 常驻
"""
from __future__ import annotations

import argparse
import logging
import threading
import time as clock
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any, Callable

from apscheduler.executors.pool import ThreadPoolExecutor
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.combining import OrTrigger
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from ..config import CN_TZ, SETTINGS
from ..data import cache, provider
from ..data.cache import now_cn
from ..data.calendar import TradingCalendar
from ..db import get_db
from . import backup, joblog, notify, paper, predlog

log = logging.getLogger("monitor")

RULE_KINDS = {
    "price": "最新价", "pct_chg": "涨跌幅(%)", "volume_ratio": "量比", "turnover_rate": "换手率(%)",
    "rsi14": "RSI14", "signal_buy": "出现偏多条件", "signal_sell": "出现偏空条件", "risk": "出现风险预警",
    "limit_up": "触及涨停", "limit_down": "触及跌停",
}
OPS = {">": lambda a, b: a > b, ">=": lambda a, b: a >= b, "<": lambda a, b: a < b, "<=": lambda a, b: a <= b}
KEEP_RUNS = 2000                    # monitor_run 最多保留多少条
INTRADAY = "（盘中，尚未收盘，收盘后可能不成立）"
_run_lock = threading.Lock()        # 定时检查和页面上的“立即检查”不同时跑，否则同一条提醒可能发两遍


# ---------------------------------------------------------------------------
# 提醒条件
# ---------------------------------------------------------------------------
def _check_rule(rule: dict, q: dict | None) -> str | None:
    if not q or q.get("price") is None:
        return None
    kind, op, val = rule["kind"], rule["op"], rule["value"]
    name = q.get("name") or rule["symbol"]
    if kind in ("price", "pct_chg", "volume_ratio", "turnover_rate"):
        x = q.get(kind)
        if x is not None and OPS.get(op, OPS[">="])(x, val):
            return f"{name}({rule['symbol']}) {RULE_KINDS[kind]} = {x} {op} {val}；现价 {q['price']}（{q.get('pct_chg')}%）"
        return None
    # 新股上市头几天没有涨跌停，数据源给的是 -1
    if kind == "limit_up" and (q.get("limit_up") or 0) > 0 and q["price"] >= q["limit_up"] - 1e-6:
        return f"{name}({rule['symbol']}) 触及涨停 {q['limit_up']}"
    if kind == "limit_down" and (q.get("limit_down") or 0) > 0 and q["price"] <= q["limit_down"] + 1e-6:
        return f"{name}({rule['symbol']}) 触及跌停 {q['limit_down']}"
    if kind in ("rsi14", "signal_buy", "signal_sell", "risk"):
        from ..quant.signals import analyze
        from ..quant.indicators import add_all
        bars, _ = provider.get_kline(rule["symbol"], "daily", "qfq", live=True)
        live = INTRADAY if "partial" in bars.columns and bars["partial"][-1] else ""      # 最后一根是还没走完的临时 K 线
        if kind == "rsi14":
            x = add_all(bars)["rsi14"][-1]
            if x is not None and OPS.get(op, OPS[">="])(x, val):
                return f"{name}({rule['symbol']}) RSI14 = {x:.1f} {op} {val}{live}"
            return None
        a = analyze(bars, is_st="ST" in name)
        today = [x for x in a.get("active", []) if x["days_ago"] == 0]
        if kind == "signal_buy" and a.get("decision") == "偏多条件触发":
            return f"{name}({rule['symbol']}) 偏多条件触发{live}（得分 {a['score']}）：" + "；".join(x["reason"] for x in today if x["kind"] == "buy")
        if kind == "signal_sell" and a.get("decision") == "偏空条件触发":
            return f"{name}({rule['symbol']}) 偏空条件触发{live}（得分 {a['score']}）：" + "；".join(x["reason"] for x in today if x["kind"] == "sell")
        if kind == "risk":
            rs = [x for x in a.get("risks", []) if x.get("days_ago") == 0]
            if rs:
                return f"{name}({rule['symbol']}) 风险预警{live}：" + "；".join(f"{x['name']}—{x['reason']}" for x in rs)
    return None


def run_once(force: bool = False) -> dict:
    with _run_lock:
        return _run_once(force)


def _run_once(force: bool) -> dict:
    db = get_db()
    started = now_cn()
    cal, _ = provider.get_calendar()
    if not force and not cal.is_trading_time(started):
        return {"skipped": True, "reason": f"当前{cal.session_state(started)}，非交易时段不检查"}
    filled, triggered, errors = 0, 0, []
    try:
        filled = paper.match_pending()
    except Exception as e:  # noqa: BLE001
        errors.append(f"模拟委托没有撮合：{str(e)[:160]}")
    rules = db.query_dicts("SELECT * FROM alert_rule WHERE enabled ORDER BY id")
    quotes = {}
    if rules:
        try:
            quotes, _ = provider.get_quotes(list({r["symbol"] for r in rules}))
        except provider.DataUnavailable as e:
            errors.append(str(e))
    for r in rules:
        last = r["last_triggered"]
        if last is not None and started - last.astimezone(CN_TZ) < timedelta(minutes=r["cooldown_minutes"] or 60):
            continue
        try:
            msg = _check_rule(r, quotes.get(r["symbol"]))
        except Exception as e:  # noqa: BLE001
            errors.append(f"{r['symbol']}: {e}")
            continue
        if msg:
            if r.get("note"):
                msg += f"\n备注：{r['note']}"
            msg += f"\n时间：{now_cn():%Y-%m-%d %H:%M:%S}（数据：腾讯财经实时快照，延迟约数秒）\n提示：仅为条件提醒，不构成投资建议。"
            delivered = notify.broadcast(f"{r.get('name') or r['symbol']} 条件触发", msg)
            db.execute("INSERT INTO alert_event (rule_id, symbol, message, triggered_at, delivered) VALUES (?,?,?,?,?)",
                       [r["id"], r["symbol"], msg, now_cn(), "、".join(delivered)])
            db.execute("UPDATE alert_rule SET last_triggered=? WHERE id=?", [now_cn(), r["id"]])
            triggered += 1
    db.execute("INSERT INTO monitor_run (started_at, finished_at, checked, triggered, message) VALUES (?,?,?,?,?)",
               [started, now_cn(), len(rules), triggered, "；".join(errors)[:500] + (f" 撮合 {filled} 笔" if filled else "")])
    db.execute("DELETE FROM monitor_run WHERE id NOT IN (SELECT id FROM monitor_run ORDER BY id DESC LIMIT ?)", [KEEP_RUNS])
    return {"checked": len(rules), "triggered": triggered, "filled_orders": filled, "errors": errors}


# ---------------------------------------------------------------------------
# 走势预测
# ---------------------------------------------------------------------------
HORIZON, MODEL = 5, "gbdt"
LAST_CALL = time(9, 15)                                # 第二天 9:15 以后再预测就来不及了：9:30 开盘后生成的不计分
BARS_FINAL = time(18, 0)                               # 免费日线这时才基本更新完，和 hot.py 一致
_unpredictable: set[tuple[str, date]] = set()          # 这一天没法预测的股票（停牌、上市太短），不用每小时重试


def _window(now: datetime, cal: TradingCalendar) -> tuple[date, bool]:
    """(预测依据的最后一个交易日, 现在还来不来得及)。"""
    as_of = cal.last_complete_bar_date(now)
    return as_of, now < datetime.combine(cal.next_trading_day(as_of), LAST_CALL, tzinfo=CN_TZ)


def _to_predict(as_of: date, max_symbols: int = 30) -> list[dict]:
    done = predlog.recorded(as_of, HORIZON, MODEL)
    rows = get_db().query_dicts("SELECT symbol, name FROM watchlist ORDER BY added_at LIMIT ?", [max_symbols])
    return [r for r in rows if r["symbol"] not in done and (r["symbol"], as_of) not in _unpredictable]


def _outcomes_due(now: datetime, cal: TradingCalendar) -> bool:
    """有没有到期、还没核对结果的预测。

    当天日线要到傍晚才陆续更新（实测 16:12 还没有，20:32 已有），所以 18:00 以后成功跑过才算核对完，之前每小时再试。"""
    last_bar = cal.last_complete_bar_date(now)
    done = joblog.last_ok("predictions")
    if done and done >= datetime.combine(last_bar, BARS_FINAL, tzinfo=CN_TZ):
        return False
    pending = get_db().execute("SELECT DISTINCT p.entry_date, p.horizon FROM prediction_log p LEFT JOIN prediction_outcome o "
                               "ON o.prediction_id = p.id WHERE o.prediction_id IS NULL")
    for entry, horizon in pending:
        days = [d for d in cal.recent(horizon + 1, last_bar) if d >= entry]      # 从入场日到最近一个交易日，够不够 horizon 天
        if len(days) >= horizon:
            return True
    return False


def _predictions_due() -> bool:
    cal, _ = provider.get_calendar()
    now = now_cn()
    as_of, in_time = _window(now, cal)
    return (in_time and bool(_to_predict(as_of))) or _outcomes_due(now, cal)


def _is_suspended(symbol: str) -> bool:
    try:
        return bool((provider.get_quotes([symbol])[0].get(symbol) or {}).get("suspended"))
    except provider.DataUnavailable:
        return False


def daily_predictions(max_symbols: int = 30) -> dict:
    """为自选股（最多 30 只）生成 5 日预测，写进不可篡改的预测记录，并核对已经到期的预测。

    从收盘后到下一个交易日 9:15 之间，每小时检查一次。只定一个时刻的话，那一刻电脑合着盖就会漏掉一整天。
    已经记录过的股票直接跳过，全部记录过就不再计算。"""
    from ..quant import ml
    cal, _ = provider.get_calendar()
    now = now_cn()
    as_of, in_time = _window(now, cal)
    logged, waiting, skipped, errors = 0, [], [], []
    todo = _to_predict(as_of, max_symbols) if in_time else []
    bench = None
    if todo:
        try:
            bench, _ = provider.get_index_daily(SETTINGS.benchmark_symbol)
        except provider.DataUnavailable as e:
            errors.append(str(e)[:160])
        if bench is None or bench["date"].max() < as_of:      # 大盘数据缺最后一天时，模型会悄悄退回用前一天的数据
            waiting, todo = ["沪深300"], []
    for r in todo:
        s, name = r["symbol"], r["name"] or r["symbol"]
        try:
            bars, _ = provider.get_kline(s, "daily", "hfq", live=False)
            if bars["date"].max() < as_of:
                if _is_suspended(s):
                    _unpredictable.add((s, as_of))
                    skipped.append(f"{name}停牌")
                else:
                    waiting.append(name)
                continue
            res = ml.predict(bars, bench, HORIZON, MODEL)
            if res.get("error"):
                _unpredictable.add((s, as_of))
                skipped.append(f"{name}：{res['error']}")
            elif res["as_of"] != as_of.isoformat():
                errors.append(f"{name}：预测用的是 {res['as_of']} 的数据，没有记录")
            elif not predlog.record(s, res, source="scheduled")["duplicate"]:
                logged += 1
        except Exception as e:  # noqa: BLE001 —— 一只失败不影响其他
            errors.append(f"{name}：{str(e)[:160]}")
    ev = predlog.evaluate_pending()
    errors += ev["errors"]
    parts = ([f"新记录 {logged} 只的预测"] if logged else []) + ([f"核对了 {ev['evaluated']} 条到期的预测"] if ev["evaluated"] else [])
    parts += [f"{'、'.join(waiting[:5])}的日线还没更新，一小时后再试"] if waiting else []
    parts += ["跳过 " + "、".join(skipped[:5])] if skipped else []
    parts += ["没成功：" + "；".join(errors[:5])] if errors else []
    return {"ok": not errors, "message": f"{as_of.month} 月 {as_of.day} 日：" + ("；".join(parts) or "没有需要记录的预测"),
            "as_of": str(as_of), "logged": logged, "waiting": waiting, "skipped_symbols": skipped, "evaluated": ev["evaluated"], "errors": errors}


# ---------------------------------------------------------------------------
# 其他任务
# ---------------------------------------------------------------------------
def _market_open() -> bool:
    return provider.get_calendar()[0].is_trading_time(now_cn())


def _alerts() -> dict:
    r = run_once()
    if r.get("skipped"):
        return {"skipped": r["reason"]}
    msg = f"检查了 {r['checked']} 条提醒，触发 {r['triggered']} 条" + (f"，成交 {r['filled_orders']} 笔模拟委托" if r["filled_orders"] else "")
    return {"ok": not r["errors"], "message": "；".join([msg, *r["errors"][:3]])}


def _warm() -> dict:
    r = provider.warm_cache()
    parts = ([f"准备好了{'、'.join(r['done'])}"] if r["done"] else []) + (["没更新成：" + "；".join(r["errors"])] if r["errors"] else [])
    return {"ok": bool(r["done"]) and not any(e.startswith("全市场行情") for e in r["errors"]), "message": "；".join(parts)}


def _close_snapshot() -> dict | str:
    """15:06 收盘价已定；15:36 科创板、创业板的盘后交易也结束了，成交量才是全天的。"""
    if not provider.get_calendar()[0].is_closed_for_day(now_cn()):
        return {"skipped": "今天不开市，或者还没收盘"}             # 隔天才醒来补跑时，由每 10 分钟一次的 warm 更新行情
    df, meta = provider.get_spot(wait=True)
    if meta.cache == "stale":
        raise provider.DataUnavailable(meta.note)
    provider.get_index_quotes(wait=True)
    provider.get_limit_pools(wait=True)
    return f"{meta.extra.get('date')} 的收盘行情，{df.height} 只股票（{meta.source}）"


def _universe() -> dict | str:
    n = provider.refresh_universe()
    return f"更新了 {n} 只股票的名单和主力资金" if n else {"skipped": "已经是最新的"}


def _hot_daily() -> dict:
    from . import hot
    return hot.daily_update()


def _paper_close() -> dict:
    r = paper.daily_close()
    parts = ([f"撤销了 {r['expired']} 笔当天没成交的委托"] if r["expired"] else [])
    parts += [f"记录了 {'、'.join(r['days'][-3:])}{' 等' + str(len(r['days'])) + ' 天' if len(r['days']) > 3 else ''}的净值"] if r["days"] else []
    return {"ok": not r["errors"], "message": "；".join([*parts, *r["errors"][:3]]) or "已经结算过了"}


def _fundamentals() -> str:
    from ..data import fundamentals
    return f"财务数据有 {fundamentals.get_snapshot()[0].height} 家公司"      # 缓存未过期（1 天）时不会重复下载


def _purge() -> str:
    return f"清理了 {cache.purge_blobs()} 条过期缓存"


# ---------------------------------------------------------------------------
# 时间表
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Job:
    id: str
    trigger: Any
    fn: Callable[[], Any]
    when: Callable[[], bool] | None = None      # 返回 False：这次没有事情可做，不运行，也不留记录
    first_s: int | None = None                  # 服务启动后多少秒先跑一次；None 表示等到点再跑
    if_missed: bool = False                     # first_s 只在服务没开、错过了上一个该运行的时间时才用
    executor: str = "default"


def _cron(**kw) -> CronTrigger:
    return CronTrigger(timezone=CN_TZ, **kw)


def _jobs() -> list[Job]:
    workday = "mon-fri"      # 节假日由各任务自己判断；电脑周五睡下、周末才醒时，迟到的任务仍会补跑
    return [
        Job("warm", IntervalTrigger(minutes=10, timezone=CN_TZ), _warm, first_s=5),
        Job("monitor", IntervalTrigger(minutes=SETTINGS.monitor_interval_minutes, timezone=CN_TZ), _alerts, when=_market_open,
            first_s=10, executor="alerts"),
        Job("close_snapshot", _cron(day_of_week=workday, hour=15, minute="6,36"), _close_snapshot),
        # 15:10 结算；收盘价没取到时，之后每小时再试
        Job("paper_close", _cron(day_of_week=workday, hour="15-23", minute=10), _paper_close, when=paper.close_due, first_s=20),
        Job("universe", _cron(day_of_week=workday, hour=15, minute=42), _universe, first_s=60, if_missed=True),
        # 当天 15 点那一档的热搜榜 16:00 才定下来；20:30 日线已经更新，再补一遍算成绩要用的数据
        Job("hot_daily", OrTrigger([_cron(day_of_week=workday, hour=16, minute=5), _cron(day_of_week=workday, hour=20, minute=30)]),
            _hot_daily, first_s=100, if_missed=True),
        Job("backup", _cron(hour=16, minute=20), backup.run, first_s=45 if backup.is_due() else None),
        Job("predictions", _cron(hour="0-8,15-23", minute=55), daily_predictions, when=_predictions_due, first_s=180),
        Job("fundamentals", _cron(hour=19, minute=30), _fundamentals, first_s=120),
        Job("purge", _cron(hour=3, minute=0), _purge),
    ]


def _last_due(trigger, now: datetime) -> datetime | None:
    """最近 8 天里，这个时间表最后一次该运行是什么时候。"""
    due, t = None, now - timedelta(days=8)
    while (t := trigger.get_next_fire_time(None, t)) and t <= now:
        due, t = t, t + timedelta(seconds=1)
    return due


def _missed(job: Job, now: datetime) -> bool:
    due, last = _last_due(job.trigger, now), joblog.last_ok(job.id)
    return due is not None and (last is None or last < due)


def _runner(job: Job) -> Callable[[], Any]:
    def run():
        try:
            if job.when and not job.when():
                return None
        except Exception:  # noqa: BLE001 —— 检查出错时照常运行，由任务自己报告问题
            log.exception("任务 %s 的检查失败", job.id)
        return joblog.run(job.id, joblog.LABELS.get(job.id, job.id), job.fn)
    run.__name__ = job.id
    return run


def build_scheduler(jobs: list[Job] | None = None) -> BackgroundScheduler:
    """建好调度器（还没启动）。

    电脑合盖睡眠时，定时任务也跟着停，醒来后会有一批任务“迟到”。所以：
    - misfire_grace_time=None：迟到多久都补跑（APScheduler 默认迟到 1 秒就作废）；
    - coalesce：错过很多次只补一次；max_instances=1：上一次没跑完就不再开始；
    - 睡眠期间计时会停，醒来后靠每 5 分钟一次的提醒检查带动调度，最多晚 5 分钟；
    - 提醒检查单独用一个线程，不会被耗时的下载和计算堵住。"""
    now = now_cn()
    sch = BackgroundScheduler(timezone=CN_TZ, executors={"default": ThreadPoolExecutor(3), "alerts": ThreadPoolExecutor(1)},
                              job_defaults={"misfire_grace_time": None, "coalesce": True, "max_instances": 1})
    for job in _jobs() if jobs is None else jobs:
        first = {}
        if job.first_s is not None and (not job.if_missed or _missed(job, now)):
            first = {"next_run_time": now + timedelta(seconds=job.first_s)}
        sch.add_job(_runner(job), job.trigger, id=job.id, executor=job.executor, **first)
    return sch


_scheduler: BackgroundScheduler | None = None


def start_scheduler() -> BackgroundScheduler:
    global _scheduler
    if _scheduler is None:
        logging.getLogger("apscheduler").setLevel(logging.WARNING)      # 每次运行都记 INFO 会让日志文件一直变大
        joblog.mark_interrupted()
        _scheduler = build_scheduler()
        _scheduler.start()
    return _scheduler


def scheduler_status() -> dict:
    job = _scheduler.get_job("monitor") if _scheduler else None
    jobs = [{"id": j.id, "label": joblog.LABELS.get(j.id, j.id), "next_run": j.next_run_time.isoformat() if j.next_run_time else None, "trigger": str(j.trigger)}
            for j in (_scheduler.get_jobs() if _scheduler else [])]
    return {"running": bool(_scheduler and _scheduler.running), "next_run": job.next_run_time.isoformat() if job and job.next_run_time else None,
            "jobs": jobs,
            "interval_minutes": SETTINGS.monitor_interval_minutes}


def main():
    ap = argparse.ArgumentParser(description="A-Share Quant AI 后台监控")
    ap.add_argument("--once", action="store_true", help="立即检查一次（忽略交易时段限制）")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO)
    if args.once:
        print(run_once(force=True))
        return
    start_scheduler()
    print("监控已启动，Ctrl+C 退出")
    while True:
        clock.sleep(3600)


if __name__ == "__main__":
    main()
