"""绩效与统计检验指标。所有公式在教学中心有推导说明。"""
from __future__ import annotations

import math

import numpy as np
from scipy import stats as sps  # scikit-learn 的依赖，已随之安装

from ..config import SETTINGS

EULER_GAMMA = 0.5772156649


def returns_from_equity(equity: np.ndarray) -> np.ndarray:
    equity = np.asarray(equity, dtype=float)
    return equity[1:] / equity[:-1] - 1


def max_drawdown(equity: np.ndarray) -> tuple[float, int, int]:
    """最大回撤 MDD = max_t (1 − E_t / max_{s≤t} E_s)。返回 (回撤, 峰值下标, 谷底下标)。"""
    equity = np.asarray(equity, dtype=float)
    peak = np.maximum.accumulate(equity)
    dd = equity / peak - 1
    trough = int(np.argmin(dd))
    peak_i = int(np.argmax(equity[: trough + 1])) if trough > 0 else 0
    return float(-dd[trough]), peak_i, trough


def drawdown_series(equity: np.ndarray) -> np.ndarray:
    equity = np.asarray(equity, dtype=float)
    return equity / np.maximum.accumulate(equity) - 1


def sharpe(r: np.ndarray, rf: float = SETTINGS.risk_free_rate, periods: int = SETTINGS.trading_days_per_year) -> float:
    """年化夏普 = mean(r − rf/P) / std(r) × √P"""
    r = np.asarray(r, dtype=float)
    r = r[~np.isnan(r)]
    if len(r) < 2 or r.std(ddof=1) == 0:
        return float("nan")
    ex = r - rf / periods
    return float(ex.mean() / r.std(ddof=1) * math.sqrt(periods))


def sortino(r: np.ndarray, rf: float = SETTINGS.risk_free_rate, periods: int = SETTINGS.trading_days_per_year) -> float:
    r = np.asarray(r, dtype=float)
    ex = r - rf / periods
    downside = np.sqrt(np.mean(np.minimum(ex, 0) ** 2))
    return float(ex.mean() / downside * math.sqrt(periods)) if downside > 0 else float("nan")


def probabilistic_sharpe(r: np.ndarray, sr_benchmark: float = 0.0, rf: float = SETTINGS.risk_free_rate,
                         periods: int = SETTINGS.trading_days_per_year) -> float:
    """PSR（Bailey & López de Prado, 2012）：真实夏普 > 基准夏普 的概率。
    PSR = Φ( (ŜR − SR*)·√(n−1) / √(1 − γ₃·ŜR + (γ₄−1)/4·ŜR²) )，ŜR 为未年化的单期（超额无风险利率）夏普，
    与 sharpe() 的口径一致（同样扣除 rf），因此 DSR 中的 SR*（由各次尝试的夏普算出）与 ŜR 可直接比较。"""
    r = np.asarray(r, dtype=float)
    r = r[~np.isnan(r)]
    n = len(r)
    if n < 10 or r.std(ddof=1) == 0:
        return float("nan")
    sr = (r.mean() - rf / periods) / r.std(ddof=1)
    g3 = sps.skew(r)
    g4 = sps.kurtosis(r, fisher=False)
    denom = math.sqrt(max(1 - g3 * sr + (g4 - 1) / 4 * sr * sr, 1e-12))
    return float(sps.norm.cdf((sr - sr_benchmark) * math.sqrt(n - 1) / denom))


def deflated_sharpe(r: np.ndarray, trial_srs: list[float]) -> dict:
    """DSR：考虑“试了 N 组参数挑最好的”这一多重检验后，最优夏普仍显著的概率。
    SR* = √Var(SR_trials) · [ (1−γ)·Φ⁻¹(1 − 1/N) + γ·Φ⁻¹(1 − 1/(N·e)) ]"""
    srs = np.array([s for s in trial_srs if not math.isnan(s)])
    n_trials = len(srs)
    if n_trials < 2:
        return {"dsr": probabilistic_sharpe(r), "sr_star": 0.0, "trials": n_trials}
    var = srs.var(ddof=1)
    z1 = sps.norm.ppf(1 - 1 / n_trials)
    z2 = sps.norm.ppf(1 - 1 / (n_trials * math.e))
    sr_star = math.sqrt(var) * ((1 - EULER_GAMMA) * z1 + EULER_GAMMA * z2)
    return {"dsr": probabilistic_sharpe(r, sr_star), "sr_star": float(sr_star), "trials": n_trials}


def alpha_beta(r: np.ndarray, b: np.ndarray, rf: float = SETTINGS.risk_free_rate,
               periods: int = SETTINGS.trading_days_per_year) -> tuple[float, float]:
    """CAPM 回归：r − rf = α + β (b − rf) + ε，返回 (年化 α, β)。"""
    m = ~(np.isnan(r) | np.isnan(b))
    if m.sum() < 20 or np.var(b[m]) == 0:
        return float("nan"), float("nan")
    x, y = b[m] - rf / periods, r[m] - rf / periods
    beta = float(np.cov(x, y, ddof=1)[0, 1] / np.var(x, ddof=1))
    alpha = float((y.mean() - beta * x.mean()) * periods)
    return alpha, beta


def performance(equity: np.ndarray, dates: list, bench_equity: np.ndarray | None = None,
                trades: list[dict] | None = None, round_trips: list[dict] | None = None) -> dict:
    equity = np.asarray(equity, dtype=float)
    r = returns_from_equity(equity)
    n = len(equity)
    years = max((n - 1) / SETTINGS.trading_days_per_year, 1e-9)
    total = equity[-1] / equity[0] - 1
    cagr = (equity[-1] / equity[0]) ** (1 / years) - 1 if equity[-1] > 0 else -1.0
    vol = float(np.std(r, ddof=1) * math.sqrt(SETTINGS.trading_days_per_year)) if len(r) > 1 else float("nan")
    mdd, pk, tr = max_drawdown(equity)
    out = {
        "start": str(dates[0]), "end": str(dates[-1]), "days": n,
        "total_return": float(total), "cagr": float(cagr), "volatility": vol,
        "sharpe": sharpe(r), "sortino": sortino(r), "psr": probabilistic_sharpe(r),
        "max_drawdown": mdd, "mdd_peak": str(dates[pk]), "mdd_trough": str(dates[tr]),
        "calmar": float(cagr / mdd) if mdd > 0 else float("nan"),
        "skew": float(sps.skew(r)) if len(r) > 2 else None, "kurtosis": float(sps.kurtosis(r)) if len(r) > 3 else None,
    }
    if bench_equity is not None:
        b = returns_from_equity(bench_equity)
        btotal = bench_equity[-1] / bench_equity[0] - 1
        alpha, beta = alpha_beta(r, b)
        active = r - b
        te = np.nanstd(active, ddof=1) * math.sqrt(SETTINGS.trading_days_per_year)
        out.update({
            "benchmark_return": float(btotal),
            "benchmark_cagr": float((bench_equity[-1] / bench_equity[0]) ** (1 / years) - 1),
            "benchmark_mdd": max_drawdown(bench_equity)[0], "benchmark_sharpe": sharpe(b),
            "excess_return": float(total - btotal), "alpha": alpha, "beta": beta,
            "information_ratio": float(np.nanmean(active) * SETTINGS.trading_days_per_year / te) if te > 0 else float("nan"),
        })
    if round_trips is not None:
        pnl = np.array([t["pnl"] for t in round_trips], dtype=float)
        wins = pnl[pnl > 0]
        losses = pnl[pnl <= 0]
        out.update({
            "round_trips": len(pnl), "win_rate": float(len(wins) / len(pnl)) if len(pnl) else float("nan"),
            "avg_win": float(wins.mean()) if len(wins) else 0.0, "avg_loss": float(losses.mean()) if len(losses) else 0.0,
            "profit_factor": float(wins.sum() / -losses.sum()) if len(losses) and losses.sum() < 0 else float("nan"),
            "avg_holding_days": float(np.mean([t["days"] for t in round_trips])) if round_trips else float("nan"),
        })
    if trades is not None:
        out["trades"] = len(trades)
        out["total_fees"] = float(sum(t["fees"] for t in trades))
        out["blocked_orders"] = 0
    return out


def clean(obj):
    """把 NaN/inf 转成 None，便于 JSON 序列化。"""
    if isinstance(obj, dict):
        return {k: clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [clean(v) for v in obj]
    if isinstance(obj, (float, np.floating)):
        f = float(obj)
        return None if math.isnan(f) or math.isinf(f) else f
    if isinstance(obj, np.integer):
        return int(obj)
    if isinstance(obj, np.bool_):
        return bool(obj)
    return obj
