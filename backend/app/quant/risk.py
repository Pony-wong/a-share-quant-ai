"""组合风险分析：波动率、VaR/CVaR、Beta、最大回撤、相关性、风险贡献、集中度。"""
from __future__ import annotations

import math

import numpy as np
import polars as pl
from scipy import stats as sps

from .metrics import alpha_beta, clean, max_drawdown

P = 252


def portfolio_risk(returns: pl.DataFrame, weights: dict[str, float], bench_ret: pl.DataFrame | None = None,
                   names: dict | None = None, industries: dict | None = None, value: float = 0.0) -> dict:
    """returns：列 date + 各股票代码的日收益（复权）。weights：当前市值权重（和为 1）。"""
    names = names or {}
    codes = [c for c in weights if c in returns.columns]
    if not codes:
        return {"error": "没有可用的持仓收益数据"}
    R = returns.select(codes).to_numpy()
    mask = ~np.isnan(R).any(axis=1)
    R = R[mask]
    dates = returns["date"].to_numpy()[mask]
    w = np.array([weights[c] for c in codes])
    w = w / w.sum()
    if len(R) < 30:
        return {"error": "共同交易日不足 30 天"}
    cov = np.cov(R, rowvar=False, ddof=1) if len(codes) > 1 else np.array([[np.var(R[:, 0], ddof=1)]])
    port_var = float(w @ cov @ w)
    port_vol = math.sqrt(port_var * P)
    pr = R @ w
    # 风险贡献：RC_i = w_i (Σw)_i / σ_p，Σ RC_i = σ_p
    mrc = cov @ w
    rc = w * mrc / math.sqrt(port_var) if port_var > 0 else np.zeros_like(w)
    rc_pct = rc / rc.sum() if rc.sum() != 0 else rc
    var95 = float(-np.percentile(pr, 5))
    cvar95 = float(-pr[pr <= np.percentile(pr, 5)].mean())
    pvar95 = float(-(pr.mean() + sps.norm.ppf(0.05) * pr.std(ddof=1)))
    eq = np.cumprod(1 + pr)
    mdd, pk, tr = max_drawdown(np.concatenate([[1.0], eq]))
    corr = np.corrcoef(R, rowvar=False) if len(codes) > 1 else np.array([[1.0]])
    beta = alpha = None
    if bench_ret is not None:
        b = pl.DataFrame({"date": dates}).join(bench_ret, on="date", how="left")["bench"].to_numpy().astype(float)
        alpha, beta = alpha_beta(pr, b)
    hhi = float((w ** 2).sum())
    warnings = []
    for c, wi in zip(codes, w):
        if wi > 0.3:
            warnings.append(f"{names.get(c, c)} 仓位 {wi:.0%}，单票集中度过高（>30%）")
    for i in range(len(codes)):
        for j in range(i + 1, len(codes)):
            if corr[i, j] > 0.8:
                warnings.append(f"{names.get(codes[i], codes[i])} 与 {names.get(codes[j], codes[j])} 相关系数 {corr[i, j]:.2f}，分散效果弱")
    ind_exp = {}
    if industries:
        for c, wi in zip(codes, w):
            k = industries.get(c) or "未知"
            ind_exp[k] = ind_exp.get(k, 0) + float(wi)
        for k, v in ind_exp.items():
            if v > 0.5 and k != "未知":
                warnings.append(f"行业“{k}”暴露 {v:.0%}，行业集中风险高")
    if port_vol > 0.4:
        warnings.append(f"组合年化波动率 {port_vol:.0%}，高于 40%")
    return clean({
        "codes": codes, "names": [names.get(c, c) for c in codes], "weights": w.tolist(),
        "annual_vol": port_vol, "var95_1d": var95, "cvar95_1d": cvar95, "param_var95_1d": pvar95,
        "var95_amount": var95 * value if value else None, "cvar95_amount": cvar95 * value if value else None,
        "max_drawdown_hist": mdd, "beta": beta, "alpha": alpha, "hhi": hhi, "effective_n": 1 / hhi,
        "risk_contribution": [{"symbol": c, "name": names.get(c, c), "weight": float(wi), "rc_pct": float(r)}
                              for c, wi, r in zip(codes, w, rc_pct)],
        "corr": corr.round(3).tolist(), "industry_exposure": ind_exp, "warnings": warnings,
        "individual_vol": (np.std(R, axis=0, ddof=1) * math.sqrt(P)).tolist(),
        "sample": {"start": str(dates[0]), "end": str(dates[-1]), "days": int(len(R))},
        "method": "历史模拟法：用当前权重 × 近一年日收益重构组合收益；VaR95 为第 5 百分位损失，CVaR 为超过 VaR 部分的平均损失。",
    })
