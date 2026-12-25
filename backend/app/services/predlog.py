"""不可事后修改的历史预测记录。

设计：
- 只追加：平台不提供任何修改/删除预测记录的接口；
- 不重复：同一只股票、同一天、同一预测期和模型，计分资格也相同的预测只记第一次，重复预测不能反复计分；
- 哈希链：每条记录保存“前一条记录的哈希”，并对自身关键字段 + 前一条哈希做 SHA-256。
  任何人事后改动一条记录（概率、日期……）都会让它和之后所有记录的哈希校验失败；
- 公平计分：预测的“入场日”= as_of 之后的第一个交易日开盘。只有在入场日 09:30 之前生成的预测才计入成绩
  （之后生成的预测，使用者已无法在 T+1 开盘按预测行动，记为“不计分”）；
- 结果评估：等到第 h 个交易日收盘、日 K 可得后，用后复权价格计算 收盘(t+h)/开盘(t+1)−1，与预测时的标签口径完全一致。
"""
from __future__ import annotations

import hashlib
import json
import threading
from datetime import date, datetime, time

import numpy as np

from ..config import CN_TZ
from ..data import provider
from ..data.cache import now_cn
from ..db import get_db

_lock = threading.Lock()
GENESIS = "0" * 64
_FIELDS = ("id", "created_at", "symbol", "as_of", "horizon", "model", "prob_up", "p05", "p95", "oos_auc",
           "has_edge", "entry_date", "eligible", "source", "payload")


def _canonical(row: dict) -> str:
    def norm(v):
        if isinstance(v, float):
            return f"{v:.10g}"
        if isinstance(v, datetime):
            return v.astimezone(CN_TZ).isoformat(timespec="microseconds")
        return str(v)
    return "|".join(f"{k}={norm(row[k])}" for k in _FIELDS)


def _hash(row: dict, prev_hash: str) -> str:
    return hashlib.sha256((prev_hash + "|" + _canonical(row)).encode("utf-8")).hexdigest()


_SAME = "symbol=? AND as_of=? AND horizon=? AND model=? AND eligible=?"


def record(symbol: str, result: dict, source: str = "manual") -> dict | None:
    """把一次 ml.predict 的结果写入预测记录，返回这条记录（失败或结果含错误时返回 None）。

    已经有同样的记录（股票、日期、预测期、模型、计分资格都相同）时不再写入，返回第一次的那条，duplicate 为 True。"""
    if not result or result.get("error") or "prediction" not in result:
        return None
    cal, _ = provider.get_calendar()
    as_of = datetime.fromisoformat(result["as_of"]).date()
    entry = cal.next_trading_day(as_of)
    now = now_cn()
    eligible = now < datetime.combine(entry, time(9, 30), tzinfo=CN_TZ)
    pred, oos = result["prediction"], result.get("oos", {})
    payload = json.dumps({"verdict": result.get("verdict"), "auc_ci95": oos.get("auc_ci95"), "brier_skill": oos.get("brier_skill"),
                          "ensemble_size": pred.get("ensemble_size")}, ensure_ascii=False, sort_keys=True)
    with _lock:
        db = get_db()
        with db.transaction() as tx:
            same = tx.query_dicts(f"SELECT * FROM prediction_log WHERE {_SAME} ORDER BY id LIMIT 1",
                                  [symbol, as_of, int(result["horizon"]), result.get("model"), eligible])
            if same:
                return {**same[0], "duplicate": True}
            last = tx.execute("SELECT id, hash FROM prediction_log ORDER BY id DESC LIMIT 1")
            pid = (last[0][0] + 1) if last else 1
            prev = last[0][1] if last else GENESIS
            row = {"id": pid, "created_at": now, "symbol": symbol, "as_of": as_of, "horizon": int(result["horizon"]),
                   "model": result.get("model"), "prob_up": float(pred["prob_up"]), "p05": float(pred["p05"]), "p95": float(pred["p95"]),
                   "oos_auc": float(oos.get("auc") or 0.5), "has_edge": bool(result.get("has_edge")), "entry_date": entry,
                   "eligible": eligible, "source": source, "payload": payload}
            h = _hash(row, prev)
            tx.execute("INSERT INTO prediction_log VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       [row[k] for k in _FIELDS] + [prev, h])
    return {**row, "prev_hash": prev, "hash": h, "duplicate": False}


def recorded(as_of: date, horizon: int, model: str) -> set[str]:
    """这一天已经有计分预测的股票。"""
    return {r[0] for r in get_db().execute("SELECT DISTINCT symbol FROM prediction_log WHERE as_of=? AND horizon=? AND model=? AND eligible",
                                           [as_of, horizon, model])}


def verify_chain() -> dict:
    rows = get_db().query_dicts("SELECT * FROM prediction_log ORDER BY id")
    prev, broken = GENESIS, []
    for r in rows:
        if r["prev_hash"] != prev or _hash(r, prev) != r["hash"]:
            broken.append(r["id"])
        prev = r["hash"]
    return {"records": len(rows), "intact": not broken, "broken_ids": broken[:50],
            "head_hash": prev if rows else None}


def evaluate_pending(limit: int = 200) -> dict:
    """为已到期（第 h 个交易日已收盘）的预测计算实际结果。"""
    db = get_db()
    rows = db.query_dicts(
        "SELECT p.* FROM prediction_log p LEFT JOIN prediction_outcome o ON o.prediction_id = p.id "
        "WHERE o.prediction_id IS NULL ORDER BY p.id LIMIT ?", [limit])
    cal, _ = provider.get_calendar()
    last_bar = cal.last_complete_bar_date(now_cn())
    done, waiting, errors = 0, 0, []
    bars_cache: dict[str, object] = {}
    for r in rows:
        if r["entry_date"] > last_bar:
            waiting += 1
            continue
        try:
            if r["symbol"] not in bars_cache:
                bars_cache[r["symbol"]] = provider.get_kline(r["symbol"], "daily", "hfq", live=False)[0]
            bars = bars_cache[r["symbol"]]
        except provider.DataUnavailable as e:
            errors.append(f"{r['symbol']}: {e}")
            continue
        ds = bars["date"].to_list()
        # 入场：入场日（或其后第一个有成交的交易日，停牌时顺延）开盘
        try:
            i = next(k for k, d in enumerate(ds) if d >= r["entry_date"])
        except StopIteration:
            waiting += 1
            continue
        j = i + int(r["horizon"]) - 1
        if j >= len(ds) or ds[j] > last_bar:
            waiting += 1
            continue
        entry_px, exit_px = float(bars["open"][i]), float(bars["close"][j])
        ret = exit_px / entry_px - 1
        db.execute("INSERT OR IGNORE INTO prediction_outcome VALUES (?,?,?,?,?,?,?,?,?)",
                   [r["id"], now_cn(), ds[i], ds[j], entry_px, exit_px, ret, ret > 0, "后复权日K（与训练标签口径一致）"])
        done += 1
    return {"evaluated": done, "waiting": waiting, "errors": errors}


_COUNTED = ("(SELECT * FROM prediction_log WHERE eligible "
            "QUALIFY row_number() OVER (PARTITION BY symbol, as_of, horizon, model ORDER BY id) = 1)")


def stats() -> dict:
    """真实预测成绩：只统计入场前生成、且已有结果的预测。同一预测重复记过几次的，只算第一次。"""
    db = get_db()
    rows = db.query_dicts(
        f"SELECT p.id, p.symbol, p.model, p.horizon, p.prob_up, o.up, o.realized_ret FROM {_COUNTED} p "
        "JOIN prediction_outcome o ON o.prediction_id = p.id ORDER BY p.id")
    total, eligible, counted = db.execute(f"SELECT (SELECT count(*) FROM prediction_log), (SELECT count(*) FROM prediction_log WHERE eligible), "
                                          f"(SELECT count(*) FROM {_COUNTED})")[0]
    out = {"logged": total, "eligible": counted, "evaluated": len(rows), "duplicates": eligible - counted}
    if not rows:
        out["note"] = "尚无已到期的可计分预测。预测在入场日后第 h 个交易日收盘后才能评估。"
        return out
    p = np.array([r["prob_up"] for r in rows])
    y = np.array([1 if r["up"] else 0 for r in rows])
    base = float(y.mean())
    out.update({
        "hit_rate": float(((p > 0.5).astype(int) == y).mean()), "actual_up_rate": base, "mean_prob": float(p.mean()),
        "brier": float(np.mean((p - y) ** 2)), "brier_always_half": 0.25,
        "brier_actual_base_rate": float(np.mean((base - y) ** 2)),
        "mean_return_when_prob_gt_half": float(np.mean([r["realized_ret"] for r in rows if r["prob_up"] > 0.5])) if (p > 0.5).any() else None,
        "mean_return_when_prob_le_half": float(np.mean([r["realized_ret"] for r in rows if r["prob_up"] <= 0.5])) if (p <= 0.5).any() else None,
    })
    if len(rows) >= 20 and 0 < y.sum() < len(y):
        from sklearn.metrics import roc_auc_score
        out["auc"] = float(roc_auc_score(y, p))
    out["note"] = ("样本少于 30 条时统计意义很弱；“brier_actual_base_rate”用到了事后才知道的真实上涨比例，只作参照下限。"
                   if len(rows) < 30 else "")
    return out


def recent(limit: int = 100) -> list[dict]:
    return get_db().query_dicts(
        "SELECT p.id, p.created_at, p.symbol, p.as_of, p.horizon, p.model, p.prob_up, p.p05, p.p95, p.oos_auc, p.has_edge, "
        "p.entry_date, p.eligible, p.source, p.hash, o.exit_date, o.realized_ret, o.up FROM prediction_log p "
        "LEFT JOIN prediction_outcome o ON o.prediction_id = p.id ORDER BY p.id DESC LIMIT ?", [limit])
