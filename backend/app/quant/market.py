"""市场情绪、热点与行业轮动分析。"""
from __future__ import annotations

import numpy as np
import polars as pl

from .metrics import clean

SENTIMENT_WEIGHTS = {"breadth": 0.35, "limit_ratio": 0.20, "seal_rate": 0.15, "median_move": 0.20, "height": 0.10}


def _level(score: float) -> str:
    return "冰点" if score < 20 else "低迷" if score < 40 else "中性" if score < 60 else "活跃" if score < 80 else "过热"


def sentiment(spot: pl.DataFrame | None, zt: int | None, dt: int | None, zb: int | None, max_lianban: int | None) -> dict:
    """情绪指数（0–100）：
        S = 100 × (0.35·上涨占比 + 0.20·涨停/(涨停+跌停) + 0.15·封板率 + 0.20·中位涨幅映射 + 0.10·连板高度)
    其中 中位涨幅映射 = clip((中位涨跌幅 + 3%) / 6%, 0, 1)，连板高度 = min(最高连板/7, 1)。"""
    comp, detail = {}, {}
    if spot is not None and not spot.is_empty():
        pc = spot["pct_chg"].drop_nulls().to_numpy()
        pc = pc[~np.isnan(pc)]
        active = spot.filter(pl.col("volume").fill_null(0) > 0)["pct_chg"].drop_nulls().to_numpy()
        up, down = int((active > 0).sum()), int((active < 0).sum())
        flat = int(len(active) - up - down)
        comp["breadth"] = up / max(up + down, 1)
        med = float(np.median(active)) if len(active) else 0.0
        comp["median_move"] = float(np.clip((med + 3) / 6, 0, 1))
        edges = [-100, -9, -7, -5, -3, -1, 0, 1, 3, 5, 7, 9, 100]
        labels = ["≤-9%", "-9~-7", "-7~-5", "-5~-3", "-3~-1", "-1~0", "0~1", "1~3", "3~5", "5~7", "7~9", "≥9%"]
        hist = np.histogram(active, bins=edges)[0]
        # 0 单独列为平盘
        detail.update({"up": up, "down": down, "flat": flat, "median_pct": med, "mean_pct": float(active.mean()) if len(active) else None,
                       "distribution": [{"bucket": l, "count": int(c)} for l, c in zip(labels, hist)],
                       "total_amount": float(spot["amount"].fill_null(0).sum()), "suspended": int(len(spot) - len(active))})
    if zt is not None and dt is not None:
        comp["limit_ratio"] = zt / (zt + dt) if (zt + dt) else 0.5
        detail.update({"limit_up": zt, "limit_down": dt})
    if zt is not None and zb is not None:
        comp["seal_rate"] = zt / (zt + zb) if (zt + zb) else 0.5
        detail.update({"broken": zb, "seal_rate": comp["seal_rate"]})
    if max_lianban is not None:
        comp["height"] = min(max_lianban / 7, 1.0)
        detail["max_lianban"] = max_lianban
    if not comp:
        return {"error": "无可用数据计算情绪"}
    tw = sum(SENTIMENT_WEIGHTS[k] for k in comp)
    s = 100 * sum(SENTIMENT_WEIGHTS[k] * v for k, v in comp.items()) / tw
    return clean({"score": s, "level": _level(s), "components": comp, "weights": SENTIMENT_WEIGHTS, **detail,
                  "formula": sentiment.__doc__.strip(),
                  "note": "情绪指数是对当日市场广度与短线资金活跃度的描述性统计，不是择时信号。" + ("" if tw == 1 else "（部分分项数据缺失，已按可用分项重新归一）")})


def rotation_matrix(ranks: dict[str, pl.DataFrame]) -> dict:
    """行业 × 周期 涨跌幅矩阵 + 动量变化（短期排名 − 长期排名）。"""
    frames = []
    for h, df in ranks.items():
        if df is None or df.is_empty():
            continue
        frames.append(df.select("name", pl.col("pct_chg").alias(h)))
    if not frames:
        return {"error": "无行业排行数据"}
    m = frames[0]
    for f in frames[1:]:
        m = m.join(f, on="name", how="full", coalesce=True)
    hs = [c for c in m.columns if c != "name"]
    short, long_ = hs[0], hs[-1]
    m = m.with_columns(
        pl.col(short).rank(descending=True).alias("rank_short"), pl.col(long_).rank(descending=True).alias("rank_long"),
    ).with_columns((pl.col("rank_long") - pl.col("rank_short")).alias("rank_change")).sort(short, descending=True, nulls_last=True)
    rising = m.sort("rank_change", descending=True).head(8)
    fading = m.sort("rank_change").head(8)
    return clean({"horizons": hs, "rows": m.to_dicts(), "rising": rising.to_dicts(), "fading": fading.to_dicts(),
                  "explain": f"rank_change = {long_}排名 − {short}排名；为正表示近期相对强度明显提升（资金可能正在轮入）。"})


def hot_industries_from_pool(zt: pl.DataFrame | None) -> list[dict]:
    if zt is None or zt.is_empty() or "所属行业" not in zt.columns:
        return []
    g = zt.group_by("所属行业").agg(pl.len().alias("count"), pl.col("名称").head(5).alias("stocks"),
                                    pl.col("连板数").max().alias("max_lianban")).sort("count", descending=True).head(12)
    return g.rename({"所属行业": "industry"}).to_dicts()
