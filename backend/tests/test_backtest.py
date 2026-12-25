"""回测引擎：未来函数、T+1、涨跌停、停牌、费用、除权除息。"""
from datetime import date

import numpy as np
import polars as pl
import pytest

from app.quant import backtest as bt
from app.quant import metrics as M
from app.quant import signals as sg
from conftest import synthetic_bars, trading_days, with_adjust


def panel_from(prices_open, prices_close, volume=None, adj=None, code="600000"):
    n = len(prices_open)
    f = lambda xs: [float(x) for x in xs]  # noqa: E731
    df = pl.DataFrame({"date": trading_days(n), "open": f(prices_open), "close": f(prices_close),
                       "volume": f(volume if volume is not None else [1e6] * n),
                       "adj_factor": f(adj if adj is not None else [1.0] * n)})
    return bt.build_panel({code: df})


@pytest.mark.parametrize("strategy", list(bt.STRATEGIES))
def test_strategies_have_no_lookahead(strategy, daily_bars):
    """截断不变性：只给前 k 天数据算出的目标仓位，必须与全样本结果的前 k 天完全一致。"""
    full = bt.strategy_targets(daily_bars, strategy, {})
    for k in (300, 555):
        part = bt.strategy_targets(daily_bars.head(k), strategy, {})
        assert np.array_equal(np.nan_to_num(part, nan=-1), np.nan_to_num(full[:k], nan=-1)), f"{strategy} 存在未来函数"


def test_signal_executes_next_open():
    # 第 0 天收盘发出满仓信号 → 第 1 天开盘成交，成交价 = 第 1 天开盘价 × (1+滑点)
    p = panel_from([10, 11, 12, 13], [10.5, 11.5, 12.5, 13.5])
    tg = np.array([[1.0], [1.0], [1.0], [1.0]])
    res = bt.run_engine(p, tg, bt.BacktestConfig(initial_cash=100_000, slippage_bps=10))
    first = res["trades"][0]
    assert first["date"] == str(p.dates[1]) and first["price"] == pytest.approx(11 * 1.001, rel=1e-6)
    assert res["equity"][0] == pytest.approx(100_000)   # 第 0 天没有交易


def test_cannot_buy_at_limit_up_open():
    # 第 1 天开盘即涨停（10 × 1.1 = 11.00）→ 无法买入；第 2 天正常开盘才买到
    p = panel_from([10, 11.0, 11.5], [10, 11.0, 11.6])
    res = bt.run_engine(p, np.array([[1.0], [1.0], [1.0]]), bt.BacktestConfig(initial_cash=100_000))
    assert any("涨停" in e["event"] for e in res["events"])
    assert res["trades"][0]["date"] == str(p.dates[2])


def test_cannot_sell_at_limit_down_open():
    p = panel_from([10, 10, 9.0, 8.5], [10, 10, 9.0, 8.6])  # 第 2 天开盘跌停 9.00
    tg = np.array([[1.0], [0.0], [0.0], [0.0]])
    res = bt.run_engine(p, tg, bt.BacktestConfig(initial_cash=100_000))
    sells = [t for t in res["trades"] if t["side"] == "卖出"]
    assert any("跌停" in e["event"] for e in res["events"])
    assert sells and sells[0]["date"] == str(p.dates[3])


def test_suspended_day_no_trade():
    p = panel_from([10, 10.1, 10.2, 10.3], [10, 10.1, 10.2, 10.3], volume=[1e6, 0, 1e6, 1e6])
    res = bt.run_engine(p, np.array([[1.0]] * 4), bt.BacktestConfig(initial_cash=100_000))
    assert res["trades"][0]["date"] == str(p.dates[2])
    assert any("停牌" in e["event"] for e in res["events"])


def test_t_plus_one_in_engine():
    """同一天先买后卖不可能发生：引擎每天只在开盘执行一次，且记录 bought_on 阻止当日卖出。"""
    p = panel_from([10] * 5, [10] * 5)
    tg = np.array([[1.0], [0.0], [1.0], [0.0], [0.0]])
    res = bt.run_engine(p, tg, bt.BacktestConfig(initial_cash=100_000))
    by_day = {}
    for t in res["trades"]:
        by_day.setdefault(t["date"], set()).add(t["side"])
    assert all(len(s) == 1 for s in by_day.values())


def test_fees_and_lots():
    p = panel_from([10.0] * 3, [10.0] * 3)
    res = bt.run_engine(p, np.array([[1.0], [0.0], [0.0]]), bt.BacktestConfig(initial_cash=100_000, slippage_bps=0))
    buy, sell = res["trades"][0], res["trades"][1]
    assert buy["shares"] % 100 == 0
    amt = buy["shares"] * 10
    d0 = p.dates[1]   # 2020 年：过户费 0.002%（2022-04-29 前），印花税 0.1%（2023-08-28 前）
    assert buy["fees"] == pytest.approx(max(amt * 0.00025, 5) + amt * 0.00002, abs=0.02)
    assert sell["stamp_tax"] == pytest.approx(amt * 0.001, abs=0.01)
    from app.quant.rules import trade_fees
    assert buy["fees"] == pytest.approx(trade_fees(amt, "buy", d0).total, abs=0.01)
    # 价格不变时一买一卖必然亏掉费用
    assert res["equity"][-1] == pytest.approx(100_000 - buy["fees"] - sell["fees"], abs=0.05)


def test_dividend_reinvestment_via_adj_factor():
    # 第 2 天除息：不复权价从 10 跌到 9，复权因子 1 → 10/9，总资产应保持不变
    p = panel_from([10, 10, 9, 9], [10, 10, 9, 9], adj=[1, 1, 10 / 9, 10 / 9])
    res = bt.run_engine(p, np.array([[1.0]] * 4), bt.BacktestConfig(initial_cash=100_000, slippage_bps=0))
    eq = res["equity"]
    assert eq[2] == pytest.approx(eq[1], rel=1e-9)


def test_backtest_single_and_metrics(daily_bars):
    r = bt.backtest_single(daily_bars, "600000", "ma_cross", {"fast": 5, "slow": 20})
    m = r["metrics"]
    assert 0 <= m["max_drawdown"] <= 1
    assert len(r["curve"]["equity"]) == len(daily_bars)
    assert m["trades"] > 0


def test_walk_forward_and_scan(daily_bars):
    wf = bt.walk_forward(daily_bars, "600000", "ma_cross", folds=3, min_train_days=400)
    assert len(wf["folds"]) == 3
    for f in wf["folds"]:
        assert f["train_end"] < f["test_start"]     # 只用过去数据选参
    scan = bt.param_scan(daily_bars, "600000", "rsi")
    assert 0 <= scan["deflated"]["dsr"] <= 1


def test_rotation(daily_bars):
    bars = {f"60000{i}": with_adjust(synthetic_bars(700, seed=i)) for i in range(4)}
    res = bt.backtest_rotation(bars, None, top_n=2, lookback=60, skip=5, rebalance_every=20)
    assert res["metrics"]["trades"] > 0
    assert max(res["curve"]["exposure"]) <= 1.0001


# ----------------------------- 绩效指标 -----------------------------
def test_max_drawdown_known():
    mdd, pk, tr = M.max_drawdown(np.array([1, 1.2, 0.9, 1.1, 0.6, 1.3]))
    assert mdd == pytest.approx(0.5) and pk == 1 and tr == 4


def test_sharpe_psr_dsr():
    rng = np.random.default_rng(1)
    good = rng.normal(0.002, 0.01, 1000)
    noise = rng.normal(0.0, 0.01, 1000)
    assert M.sharpe(good) > M.sharpe(noise)
    assert M.probabilistic_sharpe(good) > 0.95
    srs = [M.sharpe(rng.normal(0, 0.01, 1000)) / np.sqrt(252) for _ in range(50)]
    d = M.deflated_sharpe(good, srs)
    assert d["dsr"] <= M.probabilistic_sharpe(good)   # 多重测试惩罚只会降低显著性


def test_signal_rules_causal(bars):
    full = sg.evaluate_rules(sg.add_all(bars))
    part = sg.evaluate_rules(sg.add_all(bars.head(400)))
    for r in sg.RULES:
        assert part[f"sig_{r.id}"].to_list() == full[f"sig_{r.id}"].head(400).to_list(), r.id


def test_forward_return_is_next_open(bars):
    fr = sg.forward_returns(bars)
    i = 10
    assert fr["fwd5"][i] == pytest.approx(bars["close"][i + 5] / bars["open"][i + 1] - 1)


def test_analyze_output(bars):
    a = sg.analyze(bars)
    assert a["decision"] in ("偏多条件触发", "偏空条件触发", "无明显方向")
    for x in a["active"]:
        assert x["reason"] and "history" in x
