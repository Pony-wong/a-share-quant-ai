"""技术条件触发与风险提示（偏多 / 偏空 / 无明显方向）。

每条规则 = 一个布尔条件（只用当日及以前数据）+ 人类可读的触发依据。
对每条规则，用本股历史上的所有触发点统计“触发后第 h 日的收益”，
并与“任意一天买入”的无条件基线对比，让使用者判断规则是否真的有信息量。
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Callable

import numpy as np
import polars as pl

from .indicators import add_all

C = pl.col


def cross_up(a: pl.Expr, b: pl.Expr) -> pl.Expr:
    return (a > b) & (a.shift(1) <= b.shift(1))


def cross_down(a: pl.Expr, b: pl.Expr) -> pl.Expr:
    return (a < b) & (a.shift(1) >= b.shift(1))


@dataclass(frozen=True)
class Rule:
    id: str
    name: str
    kind: str            # buy / sell / risk / trend
    weight: float
    expr: Callable[[], pl.Expr]
    explain: Callable[[dict], str]
    logic: str           # 规则的文字定义（教学用）


def _f(x, nd=2):
    return "—" if x is None or (isinstance(x, float) and math.isnan(x)) else f"{x:.{nd}f}"


RULES: list[Rule] = [
    Rule("macd_golden", "MACD 金叉", "buy", 1.0, lambda: cross_up(C("dif"), C("dea")),
         lambda r: f"DIF({_f(r['dif'],3)}) 上穿 DEA({_f(r['dea'],3)})" + ("，位于零轴下方（弱势反弹，可靠性较低）" if (r["dif"] or 0) < 0 else "，位于零轴上方（多头区域）"),
         "DIF 由下向上穿越 DEA"),
    Rule("macd_dead", "MACD 死叉", "sell", -1.0, lambda: cross_down(C("dif"), C("dea")),
         lambda r: f"DIF({_f(r['dif'],3)}) 下穿 DEA({_f(r['dea'],3)})", "DIF 由上向下穿越 DEA"),
    Rule("kdj_golden_low", "KDJ 低位金叉", "buy", 0.8, lambda: cross_up(C("kdj_k"), C("kdj_d")) & (C("kdj_j") < 30),
         lambda r: f"K({_f(r['kdj_k'],1)}) 上穿 D({_f(r['kdj_d'],1)})，J={_f(r['kdj_j'],1)} 处于超卖区", "K 上穿 D 且 J<30"),
    Rule("kdj_dead_high", "KDJ 高位死叉", "sell", -0.8, lambda: cross_down(C("kdj_k"), C("kdj_d")) & (C("kdj_j") > 80),
         lambda r: f"K({_f(r['kdj_k'],1)}) 下穿 D({_f(r['kdj_d'],1)})，J={_f(r['kdj_j'],1)} 处于超买区", "K 下穿 D 且 J>80"),
    Rule("rsi_oversold_exit", "RSI 脱离超卖", "buy", 0.8, lambda: cross_up(C("rsi14"), pl.lit(30.0)),
         lambda r: f"RSI14 从 30 以下回升至 {_f(r['rsi14'],1)}", "RSI14 上穿 30"),
    Rule("rsi_overbought_exit", "RSI 跌离超买", "sell", -0.8, lambda: cross_down(C("rsi14"), pl.lit(70.0)),
         lambda r: f"RSI14 从 70 以上回落至 {_f(r['rsi14'],1)}", "RSI14 下穿 70"),
    Rule("boll_lower_rebound", "布林下轨回升", "buy", 0.6, lambda: (C("close").shift(1) < C("boll_low").shift(1)) & (C("close") > C("boll_low")),
         lambda r: f"昨日收盘跌破下轨，今日收盘 {_f(r['close'])} 重回下轨 {_f(r['boll_low'])} 之上", "昨收<下轨 且 今收>下轨"),
    Rule("boll_upper_reject", "布林上轨回落", "sell", -0.6, lambda: (C("close").shift(1) > C("boll_up").shift(1)) & (C("close") < C("boll_up")),
         lambda r: f"昨日收盘突破上轨，今日收盘 {_f(r['close'])} 跌回上轨 {_f(r['boll_up'])} 之下", "昨收>上轨 且 今收<上轨"),
    Rule("ma_golden", "均线金叉(5/20)", "buy", 1.0, lambda: cross_up(C("ma5"), C("ma20")),
         lambda r: f"MA5({_f(r['ma5'])}) 上穿 MA20({_f(r['ma20'])})", "MA5 上穿 MA20"),
    Rule("ma_dead", "均线死叉(5/20)", "sell", -1.0, lambda: cross_down(C("ma5"), C("ma20")),
         lambda r: f"MA5({_f(r['ma5'])}) 下穿 MA20({_f(r['ma20'])})", "MA5 下穿 MA20"),
    Rule("volume_breakout", "放量突破", "buy", 1.2,
         lambda: (C("close") > C("high").shift(1).rolling_max(20)) & (C("volume") > 1.8 * C("vol_ma20").shift(1)),
         lambda r: f"收盘 {_f(r['close'])} 创 20 日新高，成交量为 20 日均量的 {_f(r['vol_ratio20'],1)} 倍", "收盘>前20日最高 且 量>1.8×20日均量"),
    Rule("breakdown", "放量破位", "sell", -1.2,
         lambda: (C("close") < C("low").shift(1).rolling_min(20)) & (C("volume") > 1.5 * C("vol_ma20").shift(1)),
         lambda r: f"收盘 {_f(r['close'])} 跌破 20 日最低，成交量为均量的 {_f(r['vol_ratio20'],1)} 倍", "收盘<前20日最低 且 量>1.5×均量"),
    Rule("trend_up", "多头排列", "trend", 0.5,
         lambda: (C("close") > C("ma20")) & (C("ma20") > C("ma60")) & (C("ma20") > C("ma20").shift(5)),
         lambda r: f"收盘 > MA20({_f(r['ma20'])}) > MA60({_f(r['ma60'])})，且 MA20 向上", "C>MA20>MA60 且 MA20 五日上升"),
    Rule("trend_down", "空头排列", "trend", -0.5,
         lambda: (C("close") < C("ma20")) & (C("ma20") < C("ma60")) & (C("ma20") < C("ma20").shift(5)),
         lambda r: f"收盘 < MA20({_f(r['ma20'])}) < MA60({_f(r['ma60'])})，且 MA20 向下", "C<MA20<MA60 且 MA20 五日下降"),
    # ---- 风险预警 ----
    Rule("atr_stop", "ATR 吊灯止损触发", "risk", -1.0,
         lambda: C("close") < C("close").rolling_max(22) - 3 * C("atr"),
         lambda r: f"收盘 {_f(r['close'])} 低于 22 日最高收盘 − 3×ATR（ATR={_f(r['atr'])}）", "C < HHV(C,22) − 3·ATR"),
    Rule("high_vol", "波动率异常放大", "risk", -0.5,
         lambda: C("atr_pct") > 2 * C("atr_pct").rolling_median(250, min_samples=60),
         lambda r: f"ATR/价格 = {_f((r['atr_pct'] or 0)*100)}%，超过近一年中位数的 2 倍", "ATR% > 2×一年中位数"),
    Rule("deep_drawdown", "深度回撤", "risk", -0.5,
         lambda: C("close") / C("close").rolling_max(60) - 1 < -0.20,
         lambda r: "较 60 日最高收盘回撤超过 20%", "C / HHV(C,60) − 1 < −20%"),
    Rule("five_down", "连续 5 日下跌", "risk", -0.3,
         lambda: (C("close").diff() < 0).cast(pl.Int8).rolling_sum(5) == 5,
         lambda r: "连续 5 个交易日收盘下跌", "连续 5 日 ΔC<0"),
    Rule("low_liquidity", "流动性不足", "risk", -0.3,
         lambda: C("amount").rolling_mean(20) < 3e7,
         lambda r: "近 20 日日均成交额低于 3000 万元，大额买卖冲击成本高", "20 日均成交额 < 3000 万"),
]
RULE_MAP = {r.id: r for r in RULES}
HORIZONS = (5, 10, 20)


def evaluate_rules(df: pl.DataFrame) -> pl.DataFrame:
    """为每个交易日添加 sig_<rule_id> 布尔列。df 需已含指标列。"""
    return df.with_columns([r.expr().fill_null(False).alias(f"sig_{r.id}") for r in RULES])


def forward_returns(df: pl.DataFrame, horizons=HORIZONS) -> pl.DataFrame:
    """触发后收益：按 T+1 开盘买入、持有至第 h 日收盘计算（符合真实可执行性）。"""
    return df.with_columns([
        (C("close").shift(-h) / C("open").shift(-1) - 1).alias(f"fwd{h}") for h in horizons
    ])


def _wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (float("nan"), float("nan"))
    p = k / n
    den = 1 + z * z / n
    c = (p + z * z / (2 * n)) / den
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return (c - h, c + h)


def _stats(x: np.ndarray) -> dict:
    x = x[~np.isnan(x)]
    n = len(x)
    if n == 0:
        return {"n": 0}
    wins = int((x > 0).sum())
    lo, hi = _wilson(wins, n)
    sd = float(x.std(ddof=1)) if n > 1 else float("nan")
    return {"n": n, "mean": float(x.mean()), "median": float(np.median(x)), "win_rate": wins / n,
            "win_ci": [lo, hi], "t_stat": float(x.mean() / (sd / math.sqrt(n))) if n > 1 and sd > 0 else None,
            "worst": float(x.min()), "best": float(x.max())}


def _non_overlapping(idx: np.ndarray, h: int) -> np.ndarray:
    """从触发日中贪心挑出两两间隔 ≥ h 的子集：持有期不重叠，样本才近似独立。"""
    out, last = [], -10**9
    for i in idx:
        if i - last >= h:
            out.append(i)
            last = i
    return np.array(out, dtype=int)


def rule_history(df: pl.DataFrame, rule_id: str, horizons=HORIZONS) -> dict:
    """单条规则在本股历史上的表现，同时给出无条件基线。

    统计口径：均值/胜率用全部触发日；但相邻触发日的持有期重叠、收益高度相关，
    直接把它们当独立样本会夸大显著性。因此 t 统计量、胜率置信区间改用“持有期互不重叠”的触发子集计算，
    并给出与基线的差异检验（Welch t）。"""
    out = {"rule": rule_id, "by_horizon": {}}
    mask = df[f"sig_{rule_id}"].to_numpy()
    rule = RULE_MAP[rule_id]
    for h in horizons:
        fr = df[f"fwd{h}"].to_numpy().astype(float)
        cond = _stats(fr[mask])
        base = _stats(fr)
        idx = _non_overlapping(np.where(mask & ~np.isnan(fr))[0], h)
        ind = _stats(fr[idx]) if len(idx) else {"n": 0}
        base_ind = _stats(fr[::h])
        if cond.get("n"):
            cond["n_independent"] = ind.get("n", 0)
            cond["t_stat"] = ind.get("t_stat")
            cond["win_ci"] = ind.get("win_ci", [None, None])
            diff_t = None
            if ind.get("n", 0) > 1 and base_ind.get("n", 0) > 1:
                a, b = fr[idx], fr[::h]
                a, b = a[~np.isnan(a)], b[~np.isnan(b)]
                se = math.sqrt(a.var(ddof=1) / len(a) + b.var(ddof=1) / len(b))
                diff_t = float((a.mean() - b.mean()) / se) if se > 0 else None
            cond["diff_vs_baseline_t"] = diff_t
            cond["significant"] = diff_t is not None and abs(diff_t) >= 2 and ind.get("n", 0) >= 20
        if base.get("n"):
            base["t_stat"] = base_ind.get("t_stat")
        # 卖出/风险类信号：“胜率”指之后下跌的比例
        if rule.kind in ("sell", "risk") and cond.get("n"):
            cond["win_rate_inverse"] = 1 - cond["win_rate"]
        out["by_horizon"][str(h)] = {"signal": cond, "baseline": base}
    out["triggers"] = int(mask.sum())
    out["note"] = "t 值与胜率区间基于持有期互不重叠的触发样本；|与基线差异 t| ≥ 2 且独立样本 ≥ 20 才标记为显著。样本内统计，不代表未来。"
    return out


def analyze(bars: pl.DataFrame, is_st: bool = False, lookback: int = 3) -> dict:
    """生成当前综合信号、触发依据、历史表现与风险提示。bars 至少 80 根日 K。"""
    df = forward_returns(evaluate_rules(add_all(bars)))
    n = len(df)
    if n < 80:
        return {"error": "历史数据不足 80 个交易日，无法可靠计算信号"}
    last = df.row(n - 1, named=True)
    decay = [1.0, 0.6, 0.3][:lookback]
    active, score = [], 0.0
    for r in RULES:
        col = df[f"sig_{r.id}"]
        for lag, w in enumerate(decay):
            if col[n - 1 - lag]:
                row = df.row(n - 1 - lag, named=True)
                contrib = r.weight * (w if r.kind not in ("trend", "risk") else 1.0)
                score += contrib if r.kind != "risk" else 0.0
                hist = rule_history(df, r.id)
                active.append({"id": r.id, "name": r.name, "kind": r.kind, "date": str(row["date"]), "days_ago": lag,
                               "reason": r.explain(row), "logic": r.logic, "weight": r.weight, "contribution": contrib,
                               "history": hist})
                break
    risks = [a for a in active if a["kind"] == "risk"]
    if is_st:
        risks.append({"id": "st", "name": "ST/风险警示股", "kind": "risk", "reason": "公司被实施风险警示，存在退市风险，涨跌幅限制不同", "days_ago": 0})
    severe = sum(1 for r in risks if r["id"] in ("atr_stop", "deep_drawdown", "st"))
    if score >= 1.5:
        decision, note = "偏多条件触发", "多个看多规则同时触发"
        if severe:
            decision, note = "无明显方向", f"虽然看多得分 {score:.1f}，但存在 {severe} 项严重风险，不再标为偏多"
    elif score <= -1.5:
        decision, note = "偏空条件触发", "多个看空规则同时触发"
    else:
        decision, note = "无明显方向", "看多/看空依据不足或相互抵消"
    return {
        "date": str(last["date"]), "close": last["close"], "score": round(score, 2), "decision": decision,
        "decision_note": note, "active": active, "risks": risks,
        "snapshot": {k: last.get(k) for k in ("ma5", "ma20", "ma60", "dif", "dea", "macd", "kdj_k", "kdj_d", "kdj_j",
                                               "rsi6", "rsi14", "boll_up", "boll_mid", "boll_low", "atr", "atr_pct")},
        "method": "综合得分 = Σ 规则权重 × 时间衰减（当日 1.0 / 前1日 0.6 / 前2日 0.3）；≥1.5 标为偏多，≤−1.5 标为偏空，其余为无明显方向；存在严重风险时不标偏多。",
        "caveat": "历史表现为本股样本内统计，样本少时置信区间很宽；过去表现不代表未来，不构成投资建议。",
    }


def signal_markers(bars: pl.DataFrame, kinds=("buy", "sell")) -> list[dict]:
    """K 线图上的信号标记点。"""
    df = evaluate_rules(add_all(bars))
    out = []
    for r in RULES:
        if r.kind not in kinds:
            continue
        hit = df.filter(C(f"sig_{r.id}"))
        for row in hit.select("date", "close", "high", "low").iter_rows(named=True):
            out.append({"date": str(row["date"]), "rule": r.id, "name": r.name, "kind": r.kind,
                        "price": row["low"] if r.kind == "buy" else row["high"]})
    return out


def all_rule_stats(bars: pl.DataFrame) -> list[dict]:
    df = forward_returns(evaluate_rules(add_all(bars)))
    return [{"id": r.id, "name": r.name, "kind": r.kind, "logic": r.logic, **rule_history(df, r.id)} for r in RULES]
