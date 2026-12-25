"""技术指标（Polars 实现）。

所有指标都是“因果”的：第 t 行只使用第 0..t 行的数据，因此不会引入未来函数。
输入 DataFrame 至少包含 open/high/low/close/volume 列，按日期升序。
"""
from __future__ import annotations

import numpy as np
import polars as pl


def ma(col: str, n: int) -> pl.Expr:
    """简单移动平均 MA(n) = (C_t + C_{t-1} + ... + C_{t-n+1}) / n"""
    return pl.col(col).rolling_mean(window_size=n)


def ema(col: str | pl.Expr, n: int) -> pl.Expr:
    """指数移动平均 EMA_t = α·C_t + (1-α)·EMA_{t-1}，α = 2/(n+1)"""
    e = pl.col(col) if isinstance(col, str) else col
    return e.ewm_mean(span=n, adjust=False)


def sma_cn(e: pl.Expr, n: int, m: int = 1) -> pl.Expr:
    """通达信 SMA(X,N,M) = (M·X + (N-M)·Y')/N，即 α = M/N 的指数平滑（Wilder 平滑是 M=1）。"""
    return e.ewm_mean(alpha=m / n, adjust=False)


def add_ma(df: pl.DataFrame, windows=(5, 10, 20, 60)) -> pl.DataFrame:
    return df.with_columns([ma("close", n).alias(f"ma{n}") for n in windows])


def add_ema(df: pl.DataFrame, windows=(12, 26)) -> pl.DataFrame:
    return df.with_columns([ema("close", n).alias(f"ema{n}") for n in windows])


def add_macd(df: pl.DataFrame, fast: int = 12, slow: int = 26, signal: int = 9) -> pl.DataFrame:
    """MACD：DIF = EMA12 − EMA26；DEA = EMA9(DIF)；柱 = 2 × (DIF − DEA)（国内软件惯例乘 2）"""
    df = df.with_columns((ema("close", fast) - ema("close", slow)).alias("dif"))
    df = df.with_columns(ema("dif", signal).alias("dea"))
    return df.with_columns((2 * (pl.col("dif") - pl.col("dea"))).alias("macd"))


def _kdj_np(rsv: np.ndarray, init: float = 50.0) -> tuple[np.ndarray, np.ndarray]:
    k = np.full_like(rsv, np.nan)
    d = np.full_like(rsv, np.nan)
    pk, pd_ = init, init
    for i, r in enumerate(rsv):
        if np.isnan(r):
            continue
        pk = 2 / 3 * pk + 1 / 3 * r
        pd_ = 2 / 3 * pd_ + 1 / 3 * pk
        k[i], d[i] = pk, pd_
    return k, d


def add_kdj(df: pl.DataFrame, n: int = 9, m1: int = 3, m2: int = 3) -> pl.DataFrame:
    """KDJ：RSV = (C − LLV(L,n)) / (HHV(H,n) − LLV(L,n)) × 100
    K = (2/3)K' + (1/3)RSV，D = (2/3)D' + (1/3)K，J = 3K − 2D，K、D 初值 50。"""
    llv = pl.col("low").rolling_min(n)
    hhv = pl.col("high").rolling_max(n)
    rsv = df.select(
        pl.when(hhv - llv > 0).then((pl.col("close") - llv) / (hhv - llv) * 100).otherwise(50.0).alias("rsv")
    )["rsv"].to_numpy().astype(float)
    k, d = _kdj_np(rsv)
    return df.with_columns(pl.Series("kdj_k", k), pl.Series("kdj_d", d)).with_columns(
        (3 * pl.col("kdj_k") - 2 * pl.col("kdj_d")).alias("kdj_j")
    ).with_columns([pl.col(c).fill_nan(None) for c in ("kdj_k", "kdj_d", "kdj_j")])


def add_rsi(df: pl.DataFrame, windows=(6, 14)) -> pl.DataFrame:
    """RSI(n) = 100 × SMA(max(ΔC,0), n, 1) / SMA(|ΔC|, n, 1)（Wilder 平滑）"""
    delta = pl.col("close").diff()
    exprs = []
    for n in windows:
        up = sma_cn(delta.clip(lower_bound=0.0), n)   # clip 保留首行空值，使分子分母的平滑起点一致
        tot = sma_cn(delta.abs(), n)
        exprs.append(pl.when(tot > 0).then(100 * up / tot).otherwise(50.0).alias(f"rsi{n}"))
    out = df.with_columns(exprs)
    # 前 n 行样本不足，置空避免误导
    return out.with_columns([
        pl.when(pl.int_range(pl.len()) >= n).then(pl.col(f"rsi{n}")).otherwise(None).alias(f"rsi{n}") for n in windows
    ])


def add_boll(df: pl.DataFrame, n: int = 20, k: float = 2.0) -> pl.DataFrame:
    """布林带：中轨 = MA(n)，上/下轨 = 中轨 ± k·σ(n)（总体标准差 ddof=0，与 Bollinger 原始定义一致）"""
    mid = ma("close", n)
    sd = pl.col("close").rolling_std(n, ddof=0)
    df = df.with_columns(mid.alias("boll_mid"), (mid + k * sd).alias("boll_up"), (mid - k * sd).alias("boll_low"))
    return df.with_columns(
        ((pl.col("close") - pl.col("boll_low")) / (pl.col("boll_up") - pl.col("boll_low"))).alias("boll_pctb"),
        ((pl.col("boll_up") - pl.col("boll_low")) / pl.col("boll_mid")).alias("boll_width"),
    )


def add_atr(df: pl.DataFrame, n: int = 14) -> pl.DataFrame:
    """真实波幅 TR = max(H−L, |H−C'|, |L−C'|)；ATR = Wilder 平滑 TR（α=1/n）"""
    pc = pl.col("close").shift(1)
    tr = pl.max_horizontal(pl.col("high") - pl.col("low"), (pl.col("high") - pc).abs(), (pl.col("low") - pc).abs())
    df = df.with_columns(tr.alias("tr"))
    df = df.with_columns(sma_cn(pl.col("tr"), n).alias("atr"))
    return df.with_columns(
        pl.when(pl.int_range(pl.len()) >= n).then(pl.col("atr")).otherwise(None).alias("atr")
    ).with_columns((pl.col("atr") / pl.col("close")).alias("atr_pct"))


def add_obv(df: pl.DataFrame) -> pl.DataFrame:
    """能量潮 OBV：收涨加成交量、收跌减成交量的累计和"""
    sign = pl.col("close").diff().sign().fill_null(0)
    return df.with_columns((sign * pl.col("volume")).cum_sum().alias("obv"))


def add_volume(df: pl.DataFrame) -> pl.DataFrame:
    return df.with_columns(
        pl.col("volume").rolling_mean(5).alias("vol_ma5"),
        pl.col("volume").rolling_mean(20).alias("vol_ma20"),
    ).with_columns((pl.col("volume") / pl.col("vol_ma20").shift(1)).alias("vol_ratio20"))


def add_all(df: pl.DataFrame) -> pl.DataFrame:
    """一次性计算平台用到的全部指标。"""
    df = df.sort("date")
    df = add_ma(df)
    df = add_ema(df)
    df = add_macd(df)
    df = add_kdj(df)
    df = add_rsi(df)
    df = add_boll(df)
    df = add_atr(df)
    df = add_obv(df)
    df = add_volume(df)
    return df.with_columns(pl.col("close").pct_change().alias("ret1"))


INDICATOR_COLUMNS = ["ma5", "ma10", "ma20", "ma60", "ema12", "ema26", "dif", "dea", "macd", "kdj_k", "kdj_d", "kdj_j",
                     "rsi6", "rsi14", "boll_mid", "boll_up", "boll_low", "boll_pctb", "atr", "atr_pct", "obv",
                     "vol_ma5", "vol_ma20"]
