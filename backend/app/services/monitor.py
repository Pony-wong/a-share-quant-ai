"""后台定时监控：交易时段每 N 分钟检查预警规则，触发后通过免费渠道推送。

可随 Web 服务一起运行（默认），也可单独运行：
    python -m app.services.monitor --once     # 立即检查一次
    python -m app.services.monitor            # 常驻
"""
from __future__ import annotations

import argparse
import logging
import time
from datetime import timedelta

from apscheduler.schedulers.background import BackgroundScheduler

from ..config import CN_TZ, SETTINGS
from ..data import cache, provider
from ..data.cache import now_cn
from ..db import get_db
from . import notify, paper, predlog

log = logging.getLogger("monitor")

RULE_KINDS = {
    "price": "最新价", "pct_chg": "涨跌幅(%)", "volume_ratio": "量比", "turnover_rate": "换手率(%)",
    "rsi14": "RSI14", "signal_buy": "出现偏多条件", "signal_sell": "出现偏空条件", "risk": "出现风险预警",
    "limit_up": "触及涨停", "limit_down": "触及跌停",
}
OPS = {">": lambda a, b: a > b, ">=": lambda a, b: a >= b, "<": lambda a, b: a < b, "<=": lambda a, b: a <= b}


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
    if kind == "limit_up" and q.get("limit_up") and q["price"] >= q["limit_up"] - 1e-6:
        return f"{name}({rule['symbol']}) 触及涨停 {q['limit_up']}"
    if kind == "limit_down" and q.get("limit_down") and q["price"] <= q["limit_down"] + 1e-6:
        return f"{name}({rule['symbol']}) 触及跌停 {q['limit_down']}"
    if kind in ("rsi14", "signal_buy", "signal_sell", "risk"):
        from ..quant.signals import analyze
        from ..quant.indicators import add_all
        bars, _ = provider.get_kline(rule["symbol"], "daily", "qfq", live=True)
        if kind == "rsi14":
            x = add_all(bars)["rsi14"][-1]
            if x is not None and OPS.get(op, OPS[">="])(x, val):
                return f"{name}({rule['symbol']}) RSI14 = {x:.1f} {op} {val}"
            return None
        a = analyze(bars, is_st="ST" in name)
        today = [x for x in a.get("active", []) if x["days_ago"] == 0]
        if kind == "signal_buy" and a.get("decision") == "偏多条件触发":
            return f"{name}({rule['symbol']}) 偏多条件触发（得分 {a['score']}）：" + "；".join(x["reason"] for x in today if x["kind"] == "buy")
        if kind == "signal_sell" and a.get("decision") == "偏空条件触发":
            return f"{name}({rule['symbol']}) 偏空条件触发（得分 {a['score']}）：" + "；".join(x["reason"] for x in today if x["kind"] == "sell")
        if kind == "risk":
            rs = [x for x in a.get("risks", []) if x.get("days_ago") == 0]
            if rs:
                return f"{name}({rule['symbol']}) 风险预警：" + "；".join(f"{x['name']}—{x['reason']}" for x in rs)
    return None


def run_once(force: bool = False) -> dict:
    db = get_db()
    started = now_cn()
    cal, _ = provider.get_calendar()
    if not force and not cal.is_trading_time(started):
        return {"skipped": True, "reason": f"当前{cal.session_state(started)}，非交易时段不检查"}
    filled = 0
    try:
        filled = paper.match_pending()
    except Exception as e:  # noqa: BLE001
        log.warning("撮合失败 %s", e)
    rules = db.query_dicts("SELECT * FROM alert_rule WHERE enabled ORDER BY id")
    triggered, errors = 0, []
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
    return {"checked": len(rules), "triggered": triggered, "filled_orders": filled, "errors": errors}


_scheduler: BackgroundScheduler | None = None


def _safe(fn):
    def run():
        try:
            return fn()
        except Exception:  # noqa: BLE001
            log.exception("后台任务 %s 失败", fn.__name__)
    run.__name__ = fn.__name__
    return run


def _refresh_fundamentals() -> int:
    from ..data import fundamentals
    return fundamentals.get_snapshot()[0].height     # 缓存未过期（1 天）时不会重复下载


def daily_predictions(max_symbols: int = 30) -> dict:
    """对自选股（最多 30 只）用默认模型生成 5 日预测并写入不可篡改的预测记录；再评估已到期的预测。
    只在交易日收盘后、下一交易日开盘前生成，保证预测“可执行”。"""
    from ..quant import ml
    cal, _ = provider.get_calendar()
    now = now_cn()
    if not cal.is_trading_day(now.date()) or now.hour < 15:
        return {"skipped": "非交易日或未收盘"}
    syms = [r["symbol"] for r in get_db().query_dicts("SELECT symbol FROM watchlist ORDER BY added_at LIMIT ?", [max_symbols])]
    bench, _ = provider.get_index_daily(SETTINGS.benchmark_symbol)
    logged, errors = 0, []
    for s in syms:
        try:
            bars, _ = provider.get_kline(s, "daily", "hfq", live=False)
            if bars["date"].max() < now.date():
                errors.append(f"{s}: 今日日线未更新")
                continue
            if predlog.record(s, ml.predict(bars, bench, 5, "gbdt"), source="scheduled"):
                logged += 1
        except Exception as e:  # noqa: BLE001
            errors.append(f"{s}: {e}")
    ev = predlog.evaluate_pending()
    return {"logged": logged, "evaluated": ev["evaluated"], "errors": errors[:10]}


def start_scheduler(interval_minutes: int = SETTINGS.monitor_interval_minutes) -> BackgroundScheduler:
    global _scheduler
    if _scheduler is None:
        _scheduler = BackgroundScheduler(timezone=str(CN_TZ))
        _scheduler.add_job(run_once, "interval", minutes=interval_minutes, id="monitor", max_instances=1, coalesce=True)
        _scheduler.add_job(provider.warm_cache, "interval", minutes=20, id="warm", max_instances=1, coalesce=True,
                           next_run_time=now_cn() + timedelta(seconds=5))
        # 收盘后：作废当日未成交委托、记录模拟账户净值
        _scheduler.add_job(_safe(paper.daily_close), "cron", day_of_week="mon-fri", hour=15, minute=10, id="paper_close",
                           max_instances=1, coalesce=True, misfire_grace_time=6 * 3600)
        # 晚间：为自选股生成次日预测（入场前生成，计入真实成绩），并评估到期预测
        _scheduler.add_job(_safe(daily_predictions), "cron", day_of_week="mon-fri", hour=18, minute=30, id="predictions",
                           max_instances=1, coalesce=True, misfire_grace_time=12 * 3600)
        _scheduler.add_job(_safe(_refresh_fundamentals), "cron", hour=19, minute=30, id="fundamentals", max_instances=1, coalesce=True,
                           misfire_grace_time=24 * 3600, next_run_time=now_cn() + timedelta(minutes=2))
        _scheduler.add_job(_safe(cache.purge_blobs), "cron", hour=3, minute=0, id="purge", max_instances=1, coalesce=True,
                           misfire_grace_time=24 * 3600)
        _scheduler.start()
    return _scheduler


def scheduler_status() -> dict:
    job = _scheduler.get_job("monitor") if _scheduler else None
    jobs = [{"id": j.id, "next_run": j.next_run_time.isoformat() if j.next_run_time else None, "trigger": str(j.trigger)}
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
        time.sleep(3600)


if __name__ == "__main__":
    main()
