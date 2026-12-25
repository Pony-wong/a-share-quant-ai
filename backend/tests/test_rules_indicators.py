"""A 股交易规则与技术指标的正确性测试。"""
from datetime import date

import numpy as np
import polars as pl
import pytest

from app.quant import indicators as ind
from app.quant import rules


# ----------------------------- 交易规则 -----------------------------
@pytest.mark.parametrize("code,on,st,expected", [
    ("600519", date(2024, 1, 2), False, 0.10),
    ("000001", date(2026, 7, 3), True, 0.05),     # 主板 ST 在 2026-07-06 之前是 5%
    ("000001", date(2026, 7, 6), True, 0.10),     # 当天起 10%
    ("300750", date(2020, 8, 21), False, 0.10),   # 创业板注册制前
    ("300750", date(2020, 8, 24), False, 0.20),   # 注册制后
    ("688981", date(2021, 1, 4), False, 0.20),
    ("830799", date(2023, 1, 3), False, 0.30),    # 北交所
    ("920000", date(2025, 1, 3), False, 0.30),
])
def test_limit_pct(code, on, st, expected):
    assert rules.limit_pct(code, on, st) == expected


def test_limit_price_rounding_half_up():
    # 10.05 × 1.1 = 11.055 → 交易所四舍五入为 11.06（Python 的 round 会得到 11.05 或 11.06 取决于浮点）
    up, dn = rules.limit_prices(10.05, 0.10)
    assert up == 11.06 and dn == 9.05
    assert rules.limit_prices(1525.52, 0.10) == (1678.07, 1372.97)   # 与腾讯行情给出的涨跌停价一致


def test_fees_min_commission_and_stamp_tax():
    f = rules.trade_fees(10_000, "buy", date(2024, 1, 2))
    assert f.commission == 5.0 and f.stamp_tax == 0.0          # 10000×0.025%=2.5 < 5 → 按 5 元
    s_new = rules.trade_fees(100_000, "sell", date(2024, 1, 2))
    s_old = rules.trade_fees(100_000, "sell", date(2023, 8, 25))
    assert s_new.stamp_tax == 50.0 and s_old.stamp_tax == 100.0   # 2023-08-28 印花税减半
    assert s_new.commission == 25.0 and s_new.transfer_fee == 1.0


def test_round_lot():
    assert rules.round_lot(250) == 200
    assert rules.round_lot(99) == 0
    assert rules.round_lot(150, "688981") == 0     # 科创板最少 200 股


# ----------------------------- 技术指标 -----------------------------
def test_ma_ema_values():
    df = pl.DataFrame({"close": [1.0, 2.0, 3.0, 4.0, 5.0]})
    out = df.with_columns(ind.ma("close", 3).alias("m"), ind.ema("close", 3).alias("e"))
    assert out["m"].to_list()[2:] == [2.0, 3.0, 4.0]
    # α=2/(3+1)=0.5：e = 1, 1.5, 2.25, 3.125, 4.0625
    assert np.allclose(out["e"].to_list(), [1, 1.5, 2.25, 3.125, 4.0625])


def test_macd_definition(bars):
    out = ind.add_macd(bars)
    e12 = bars["close"].ewm_mean(span=12, adjust=False)
    e26 = bars["close"].ewm_mean(span=26, adjust=False)
    assert np.allclose(out["dif"].to_numpy(), (e12 - e26).to_numpy())
    assert np.allclose(out["macd"].to_numpy(), 2 * (out["dif"] - out["dea"]).to_numpy())


def test_rsi_kdj_bounds(bars):
    out = ind.add_all(bars)
    rsi = out["rsi14"].drop_nulls().to_numpy()
    assert rsi.min() >= 0 and rsi.max() <= 100
    k = out["kdj_k"].drop_nulls().to_numpy()
    assert k.min() >= 0 and k.max() <= 100
    assert np.allclose(out["kdj_j"].drop_nulls().to_numpy(), (3 * out["kdj_k"] - 2 * out["kdj_d"]).drop_nulls().to_numpy())


def test_rsi_monotone_series():
    up = pl.DataFrame({"close": np.arange(1, 60, dtype=float)})
    assert ind.add_rsi(up, (14,))["rsi14"][-1] == pytest.approx(100.0)


def test_boll_and_atr(bars):
    out = ind.add_all(bars).drop_nulls(["boll_up", "atr"])
    assert (out["boll_up"] >= out["boll_mid"]).all() and (out["boll_mid"] >= out["boll_low"]).all()
    assert (out["atr"] > 0).all()
    # 布林带宽 = 2k·σ / MA
    sd = bars["close"].rolling_std(20, ddof=0)
    full = ind.add_boll(bars)
    assert np.allclose((full["boll_up"] - full["boll_mid"]).drop_nulls().to_numpy(), (2 * sd).drop_nulls().to_numpy())


def test_indicators_are_causal(bars):
    """因果性：用前 k 行计算的指标 == 用全部数据计算后取前 k 行。任何未来函数都会让这个测试失败。"""
    full = ind.add_all(bars)
    for k in (100, 333, 650):
        part = ind.add_all(bars.head(k))
        for c in ind.INDICATOR_COLUMNS:
            a, b = part[c].to_numpy().astype(float), full[c].head(k).to_numpy().astype(float)
            assert np.allclose(a, b, equal_nan=True), f"指标 {c} 在截断 {k} 时不一致"
