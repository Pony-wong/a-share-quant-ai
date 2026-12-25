"""第二阶段审计新增测试：独立交叉验证、A 股规则、数据一致性、并发、安全、预测记录。

“独立计算”= 不调用被测模块，而是用逐行 Python 循环 / numpy 直接按教科书公式重新实现，再与平台结果比对。
"""
from __future__ import annotations

import math
import threading
from datetime import date, datetime, timedelta

import numpy as np
import polars as pl
import pytest
import scipy.stats as sps

from app.config import CN_TZ
from app.quant import backtest as bt
from app.quant import metrics as M
from app.quant import rules as R
from app.quant.indicators import add_all
from conftest import synthetic_bars, trading_days


# =============================== 指标：独立循环实现 ===============================
def _ref_ema(x, n=None, alpha=None):
    a = alpha if alpha is not None else 2 / (n + 1)
    out, prev = [], None
    for v in x:
        if v is None or (isinstance(v, float) and math.isnan(v)):
            out.append(prev if prev is not None else float("nan"))
            continue
        prev = v if prev is None else a * v + (1 - a) * prev
        out.append(prev)
    return np.array(out)


def test_indicators_match_textbook_loops():
    df = add_all(synthetic_bars(400, seed=7))
    c = df["close"].to_numpy()
    # MA20
    ma20 = np.array([np.nan] * 19 + [c[i - 19:i + 1].mean() for i in range(19, len(c))])
    np.testing.assert_allclose(df["ma20"].to_numpy(), ma20, rtol=1e-10, equal_nan=True)
    # MACD：DIF = EMA12−EMA26，DEA = EMA9(DIF)，柱 = 2(DIF−DEA)
    dif = _ref_ema(c, 12) - _ref_ema(c, 26)
    dea = _ref_ema(dif, 9)
    np.testing.assert_allclose(df["dif"].to_numpy(), dif, rtol=1e-9)
    np.testing.assert_allclose(df["macd"].to_numpy(), 2 * (dif - dea), rtol=1e-7, atol=1e-10)
    # RSI14（Wilder）：从第 2 天起平滑
    d = np.diff(c)
    up = _ref_ema(np.maximum(d, 0), alpha=1 / 14)
    tot = _ref_ema(np.abs(d), alpha=1 / 14)
    rsi = 100 * up / tot
    got = df["rsi14"].to_numpy()[1:]
    np.testing.assert_allclose(got[13:], rsi[13:], rtol=1e-9)
    # 布林带（总体标准差）
    i = 100
    w = c[i - 19:i + 1]
    assert df["boll_up"][i] == pytest.approx(w.mean() + 2 * w.std(ddof=0), rel=1e-10)


# =============================== 绩效指标：独立实现 ===============================
def test_metrics_match_independent_formulas():
    rng = np.random.default_rng(3)
    r = rng.normal(0.0005, 0.015, 1500)
    b = 0.6 * r + rng.normal(0, 0.01, 1500)
    rf = 0.02 / 252
    assert M.sharpe(r) == pytest.approx((r - rf).mean() / r.std(ddof=1) * math.sqrt(252), rel=1e-12)
    dn = np.sqrt(np.mean(np.minimum(r - rf, 0) ** 2))
    assert M.sortino(r) == pytest.approx((r - rf).mean() / dn * math.sqrt(252), rel=1e-12)
    eq = np.cumprod(1 + r)
    mdd_ref = max(1 - eq[k] / eq[:k + 1].max() for k in range(len(eq)))
    assert M.max_drawdown(eq)[0] == pytest.approx(mdd_ref, rel=1e-12)
    # CAPM：与 numpy 最小二乘回归一致
    beta_ref, a_ref = np.polyfit(b - rf, r - rf, 1)
    a, beta = M.alpha_beta(r, b)
    assert beta == pytest.approx(beta_ref, rel=1e-9) and a == pytest.approx(a_ref * 252, rel=1e-9)
    # PSR：Bailey & López de Prado 公式逐项重算
    sr = ((r - rf).mean()) / r.std(ddof=1)
    g3, g4 = sps.skew(r), sps.kurtosis(r, fisher=False)
    psr_ref = sps.norm.cdf(sr * math.sqrt(len(r) - 1) / math.sqrt(1 - g3 * sr + (g4 - 1) / 4 * sr ** 2))
    assert M.probabilistic_sharpe(r) == pytest.approx(psr_ref, rel=1e-12)


def test_psr_is_calibrated_under_null():
    """零真实夏普（扣除 rf 后）时，PSR > 0.95 的比例应约为 5%（检验 PSR 没有系统性高估显著性）。"""
    rng = np.random.default_rng(11)
    rf = 0.02 / 252
    hits = sum(M.probabilistic_sharpe(rng.normal(rf, 0.02, 500)) > 0.95 for _ in range(1000))
    assert 25 <= hits <= 80, hits


def test_dsr_controls_selection_bias():
    """从 20 个纯噪声策略中挑夏普最高的：PSR(对 0) 经常 > 0.95（虚假发现），而 DSR 应把虚假发现率压到 ≈ 5% 以下。"""
    rng = np.random.default_rng(5)
    rf = 0.02 / 252
    psr_fp = dsr_fp = 0
    for _ in range(200):
        rs = rng.normal(rf, 0.02, (20, 500))
        srs = [((x - rf).mean()) / x.std(ddof=1) for x in rs]
        best = rs[int(np.argmax(srs))]
        psr_fp += M.probabilistic_sharpe(best) > 0.95
        dsr_fp += M.deflated_sharpe(best, srs)["dsr"] > 0.95
    assert psr_fp > 60          # 不做多重检验修正时，约一半以上是“假显著”
    assert dsr_fp <= 20, dsr_fp


# =============================== 交易规则 ===============================
def test_stamp_tax_and_transfer_fee_history():
    assert R.stamp_tax_rate(date(2004, 6, 1), "sell") == 0.002
    assert R.stamp_tax_rate(date(2007, 6, 1), "buy") == 0.003
    assert R.stamp_tax_rate(date(2008, 5, 1), "buy") == 0.001
    assert R.stamp_tax_rate(date(2008, 10, 1), "buy") == 0.0
    assert R.stamp_tax_rate(date(2020, 1, 1), "sell") == 0.001
    assert R.stamp_tax_rate(date(2023, 8, 28), "sell") == 0.0005
    fee = R.FeeConfig() if hasattr(R, "FeeConfig") else None
    # 2015-08 前：沪市按股数（每股 0.0006 元，最低 1 元），深市不收
    assert R.transfer_fee(100_000, date(2013, 1, 4), fee, "600000", 10_000) == pytest.approx(6.0)
    assert R.transfer_fee(1_000, date(2013, 1, 4), fee, "600000", 100) == pytest.approx(1.0)
    assert R.transfer_fee(100_000, date(2013, 1, 4), fee, "000001", 10_000) == 0.0
    assert R.transfer_fee(100_000, date(2020, 1, 2), fee, "000001", 10_000) == pytest.approx(2.0)
    assert R.transfer_fee(100_000, date(2023, 1, 3), fee, "000001", 10_000) == pytest.approx(1.0)


def test_lot_rules_by_board():
    assert R.valid_buy_qty(200, "688001") and R.valid_buy_qty(201, "688001") and not R.valid_buy_qty(199, "688001")
    assert R.valid_buy_qty(101, "830799") and not R.valid_buy_qty(99, "830799")
    assert R.valid_buy_qty(300, "600000") and not R.valid_buy_qty(350, "600000")
    # 卖出：零股须一次性卖出
    assert R.valid_sell_qty(50, 50, "600000") and not R.valid_sell_qty(50, 150, "600000")
    assert R.round_sell_lot(130, 150, "600000") == 150      # 剩余 50 股不足一手 → 全部卖出
    assert R.round_sell_lot(130, 350, "600000") == 100


def test_ipo_no_limit_windows():
    assert R.ipo_no_limit("688001", date(2024, 1, 2), date(2024, 1, 8), 4)          # 科创板前 5 日
    assert not R.ipo_no_limit("688001", date(2024, 1, 2), date(2024, 1, 9), 5)
    assert R.ipo_no_limit("300750", date(2021, 1, 4), date(2021, 1, 6), 2)         # 注册制创业板
    assert not R.ipo_no_limit("300750", date(2018, 6, 11), date(2018, 6, 12), 1)   # 核准制：仅首日
    assert R.ipo_no_limit("600000", date(2023, 5, 4), date(2023, 5, 8), 2)         # 主板注册制（2023-04-10 起）


def test_engine_cash_matches_hand_calculation():
    """一买一卖的完整资金流，逐项手算比对：佣金(最低5元)、过户费、印花税、滑点、T+1 开盘成交。"""
    days = trading_days(4, date(2024, 1, 2))
    df = pl.DataFrame({"date": days, "open": [10.0, 10.0, 11.0, 12.0], "close": [10.0, 10.5, 11.5, 12.0],
                       "volume": [1e6] * 4, "adj_factor": [1.0] * 4})
    p = bt.build_panel({"600000": df})
    tg = np.array([[0.5], [0.5], [0.0], [0.0]])
    cfg = bt.BacktestConfig(initial_cash=20_000, slippage_bps=10)
    res = bt.run_engine(p, tg, cfg)
    buy_px = 10.0 * 1.001
    qty = 900                                              # 0.5×20000/10.01 = 999 → 向下取整手 900
    buy_amt = qty * buy_px
    buy_fee = round(max(buy_amt * 0.00025, 5), 2) + round(buy_amt * 0.00001, 2)    # 各项费用按分四舍五入（与券商交割单一致）
    sell_px = 12.0 * 0.999                                 # 第 2 天收盘目标=0 → 第 3 天开盘(12.0)卖出
    sell_amt = qty * sell_px
    sell_fee = round(max(sell_amt * 0.00025, 5), 2) + round(sell_amt * 0.00001, 2) + round(sell_amt * 0.0005, 2)
    cash_ref = 20_000 - buy_amt - buy_fee + sell_amt - sell_fee
    assert [t["side"] for t in res["trades"]] == ["买入", "卖出"]
    assert res["trades"][0]["shares"] == qty
    assert res["cash"] == pytest.approx(cash_ref, abs=1e-6)


def test_engine_ipo_window_allows_buy_above_limit():
    """科创板新股上市第 3 天开盘 +30%：无 listing 信息时按 20% 涨停拒绝买入；识别为上市前 5 日后应能成交。"""
    days = trading_days(6, date(2024, 3, 4))
    df = pl.DataFrame({"date": days, "open": [30.0, 33, 43, 44, 45, 46], "close": [33.0, 33, 44, 45, 46, 47],
                       "volume": [1e6] * 6, "adj_factor": [1.0] * 6})
    tg = np.array([[np.nan], [0.5], [0.5], [0.5], [0.5], [0.5]])
    p = bt.build_panel({"688999": df})
    blocked = bt.run_engine(p, tg, bt.BacktestConfig(initial_cash=1_000_000))
    assert blocked["trades"][0]["date"] != str(days[2])
    ok = bt.run_engine(p, tg, bt.BacktestConfig(initial_cash=1_000_000, listing={"688999": (days[0], days)}))
    assert ok["trades"][0]["date"] == str(days[2])


def test_walk_forward_is_cost_consistent():
    bars = synthetic_bars(1400, seed=9)
    bars = bars.with_columns(pl.col("close").alias("hfq_close"), pl.col("open").alias("hfq_open"),
                             pl.col("high").alias("hfq_high"), pl.col("low").alias("hfq_low"), pl.lit(1.0).alias("adj_factor"))
    cheap = bt.walk_forward(bars, "600000", "ma_cross", folds=3, cfg=bt.BacktestConfig(slippage_bps=0, commission_rate=0))
    dear = bt.walk_forward(bars, "600000", "ma_cross", folds=3, cfg=bt.BacktestConfig(slippage_bps=100))
    assert "口径一致" in cheap["degradation"]["note"]
    # 成本会同时降低样本内和样本外夏普（以前样本内不含成本，退化比被夸大）
    assert dear["degradation"]["in_sample_sharpe"] < cheap["degradation"]["in_sample_sharpe"]
    assert dear["metrics"]["sharpe"] < cheap["metrics"]["sharpe"]
    for f in cheap["folds"]:
        assert f["train_end"] < f["test_start"]


# =============================== 信号统计 ===============================
def test_signal_stats_use_non_overlapping_samples():
    from app.quant import signals as sg
    df = sg.forward_returns(sg.evaluate_rules(add_all(synthetic_bars(1500, seed=2))))
    checked = 0
    for rule in sg.RULES:
        s = sg.rule_history(df, rule.id)["by_horizon"]["10"]["signal"]
        if s.get("n", 0) >= 5:
            assert s["n_independent"] <= s["n"]
            checked += 1
            # 随机游走上不应有大量规则被判为显著（多重比较下允许偶发）
    sig = sum(bool(sg.rule_history(df, r.id)["by_horizon"]["10"]["signal"].get("significant")) for r in sg.RULES)
    assert checked >= 5 and sig <= 3, (checked, sig)


# =============================== 数据层 ===============================
def test_kline_upsert_dedups_and_is_atomic(monkeypatch):
    from app.data import cache
    days = trading_days(5, date(2024, 1, 2))
    mk = lambda v: pl.DataFrame({"date": days, **{c: [v] * 5 for c in ("open", "high", "low", "close")},  # noqa: E731
                                 "volume": [1.0] * 5, "amount": [1.0] * 5, "turnover": [1.0] * 5})
    cache.upsert_kline("t00001", "none", mk(1.0), replace_all=True)
    dup = pl.concat([mk(2.0), mk(2.0).tail(1)])                  # 含重复日期
    cache.upsert_kline("t00001", "none", dup, replace_all=True)
    got = cache.read_kline("t00001", "none")
    assert len(got) == 5 and got["close"].to_list() == [2.0] * 5
    # 注入失败：插入阶段报错时，删除操作必须回滚，旧数据完好
    import duckdb
    orig = duckdb.DuckDBPyConnection.register

    def boom(self, *a, **k):
        raise RuntimeError("注入故障")
    monkeypatch.setattr(duckdb.DuckDBPyConnection, "register", boom)
    with pytest.raises(RuntimeError):
        cache.upsert_kline("t00001", "none", mk(3.0), replace_all=True)
    monkeypatch.setattr(duckdb.DuckDBPyConnection, "register", orig)
    assert cache.read_kline("t00001", "none")["close"].to_list() == [2.0] * 5


def test_benchmark_falls_back_to_price_index(monkeypatch):
    from app.data import provider
    from app.data.calendar import TradingCalendar
    cal = TradingCalendar(trading_days(1500, date(2019, 1, 1)))
    monkeypatch.setattr(provider, "get_calendar", lambda: (cal, None))
    monkeypatch.setattr(provider.cache, "get_frame_any_age", lambda key: None)

    def down(*a, **k):
        raise provider.DataUnavailable("中证指数公司: 网络故障（测试注入）")
    monkeypatch.setattr(provider.GUARDS["csindex"], "call", down)
    idx = pl.DataFrame({"date": cal.days[-300:], "close": [1.0] * 300})
    monkeypatch.setattr(provider, "get_index_daily", lambda s: (idx, provider.Meta("新浪", "t", note="价格指数")))
    df, meta = provider.get_benchmark_daily()
    assert len(df) == 300 and "不含分红" in meta.note and "高估" in meta.note


def test_source_guard_circuit_breaker():
    from app.data.provider import DataUnavailable, SourceGuard
    g = SourceGuard("测试源", 0.0, cooldown=60)
    for _ in range(3):
        with pytest.raises(DataUnavailable):
            g.call(lambda: (_ for _ in ()).throw(TimeoutError("timeout")))
    assert not g.available()
    with pytest.raises(DataUnavailable, match="冷却中"):
        g.call(lambda: 1)
    g2 = SourceGuard("限流源", 0.0, cooldown=60)
    with pytest.raises(DataUnavailable):
        g2.call(lambda: (_ for _ in ()).throw(RuntimeError("HTTP 429 Too Many Requests")))
    assert not g2.available()                    # 一次限流就立即熔断


# =============================== 模拟交易 ===============================
@pytest.fixture
def market(monkeypatch):
    from app.data import provider
    from app.data.calendar import TradingCalendar
    from app.services import paper
    state = {"price": 10.0, "limit_up": 11.0, "limit_down": 9.0, "now": datetime(2026, 12, 14, 10, 0, tzinfo=CN_TZ)}
    cal = TradingCalendar(trading_days(400, date(2026, 1, 1)))

    def quotes(symbols, index=False):
        qt = state.get("quote_time") or state["now"]
        return {s: {"symbol": s, "name": "测试股", "price": state["price"], "limit_up": state["limit_up"], "limit_down": state["limit_down"],
                    "suspended": False, "time": qt.isoformat(), "date": qt.date().isoformat()} for s in symbols}, provider.Meta("测试", "t")
    monkeypatch.setattr(provider, "get_quotes", quotes)
    monkeypatch.setattr(provider, "get_calendar", lambda: (cal, None))
    monkeypatch.setattr(paper, "now_cn", lambda: state["now"])
    paper.reset_account(1_000_000)
    return state


def test_paper_no_double_fill_under_concurrency(market):
    from app.db import get_db
    from app.services import paper
    market["price"] = 11.0                                  # 涨停，挂单
    o = paper.place_order("600000", "buy", 1000)
    assert o["status"] == "pending"
    market["price"] = 10.0
    barrier = threading.Barrier(6)
    results = []

    def worker():
        barrier.wait()
        results.append(paper.match_pending())
    ts = [threading.Thread(target=worker) for _ in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    n = get_db().execute("SELECT count(*) FROM paper_trade WHERE order_id=?", [o["id"]])[0][0]
    assert n == 1 and sum(results) == 1
    assert paper.summary()["holdings"][0]["shares"] == 1000


def test_paper_rejects_stale_quote_and_expires_day_orders(market):
    from app.db import get_db
    from app.services import paper
    market["quote_time"] = market["now"] - timedelta(minutes=30)
    o = paper.place_order("600000", "buy", 100)
    assert o["status"] == "pending" and "未更新" in o["reason"]
    market["quote_time"] = None
    market["now"] = datetime(2026, 12, 14, 15, 30, tzinfo=CN_TZ)     # 收盘后
    r = paper.daily_close(market["now"])
    assert r["expired"] == 1
    assert get_db().query_dicts("SELECT status FROM paper_order WHERE id=?", [o["id"]])[0]["status"] == "expired"


def test_paper_star_and_odd_lot_rules(market):
    from app.services import paper
    assert paper.place_order("688001", "buy", 250)["status"] == "filled"     # 科创板 200 股起、1 股递增
    with pytest.raises(ValueError):
        paper.place_order("688001", "buy", 150)
    market["now"] = datetime(2026, 12, 15, 10, 0, tzinfo=CN_TZ)
    r = paper.place_order("688001", "sell", 100)                            # 科创板单笔卖出须 ≥200 股（或一次卖完全部）
    assert r["status"] == "rejected" and "不合规" in r["reason"]
    assert paper.place_order("688001", "sell", 201)["status"] == "filled"   # 201 股合规，剩 49 股零股
    assert paper.place_order("688001", "sell", 49)["status"] == "filled"    # 零股一次性卖出
    assert paper.summary()["holdings"] == []


# =============================== 预测记录 ===============================
def _fake_pred(as_of="2026-12-14", p=0.6):
    return {"as_of": as_of, "horizon": 5, "model": "gbdt", "has_edge": False, "verdict": "x",
            "prediction": {"prob_up": p, "p05": p - 0.1, "p95": p + 0.1, "ensemble_size": 25},
            "oos": {"auc": 0.51, "auc_ci95": [0.48, 0.54], "brier_skill": -0.01}}


def test_prediction_log_hash_chain_and_eligibility(monkeypatch):
    from app.data import provider
    from app.data.calendar import TradingCalendar
    from app.db import get_db
    from app.services import predlog
    cal = TradingCalendar(trading_days(400, date(2026, 1, 1)))
    monkeypatch.setattr(provider, "get_calendar", lambda: (cal, None))
    clock = {"now": datetime(2026, 12, 14, 18, 0, tzinfo=CN_TZ)}
    monkeypatch.setattr(predlog, "now_cn", lambda: clock["now"])
    a = predlog.record("600000", _fake_pred())
    assert a["eligible"] and a["entry_date"] == date(2026, 12, 15)
    clock["now"] = datetime(2026, 12, 15, 10, 0, tzinfo=CN_TZ)               # 入场日开盘后才生成 → 不计分
    b = predlog.record("600000", _fake_pred())
    assert not b["eligible"] and b["prev_hash"] == a["hash"]
    assert predlog.verify_chain()["intact"]
    # 篡改：直接改数据库里的概率 → 哈希链校验失败
    get_db().execute("UPDATE prediction_log SET prob_up = 0.9 WHERE id = ?", [a["id"]])
    v = predlog.verify_chain()
    assert not v["intact"] and a["id"] in v["broken_ids"]
    get_db().execute("UPDATE prediction_log SET prob_up = 0.6 WHERE id = ?", [a["id"]])
    assert predlog.verify_chain()["intact"]

    # 评估：用 T+1 开盘 → 第 5 日收盘
    days = cal.days
    i0 = days.index(date(2026, 12, 15))
    bars = pl.DataFrame({"date": days[i0 - 5:i0 + 6], "open": [float(k) for k in range(1, 12)],
                         "close": [float(k) + 0.5 for k in range(1, 12)]})
    monkeypatch.setattr(provider, "get_kline", lambda *a, **k: (bars, None))
    clock["now"] = datetime(2026, 12, 22, 16, 0, tzinfo=CN_TZ)
    ev = predlog.evaluate_pending()
    assert ev["evaluated"] == 2
    out = get_db().query_dicts("SELECT * FROM prediction_outcome WHERE prediction_id=?", [a["id"]])[0]
    assert out["entry_price"] == 6.0 and out["exit_price"] == 10.5 and out["exit_date"] == days[i0 + 4]
    st = predlog.stats()
    assert st["evaluated"] == 1          # 只统计入场前生成的那一条


def test_no_update_or_delete_routes_for_predictions():
    from app.main import app
    for r in app.routes:
        if "predictions" in getattr(r, "path", ""):
            assert not ({"PUT", "PATCH", "DELETE"} & set(getattr(r, "methods", set()))), r.path


# =============================== 机器学习 ===============================
def test_ml_on_random_walk_reports_no_edge():
    from app.quant import ml
    res = ml.compare_models(synthetic_bars(1400, seed=21), None, horizon=5, folds=4, models=["logistic", "gbdt"])
    assert {b["model"] for b in res["baselines"]} == {"random", "climatology", "momentum"}
    for m in res["models"]:
        assert abs(m["auc"] - 0.5) < 0.06
        for k in ("accuracy", "precision", "recall", "f1", "brier", "auc_ci95"):
            assert k in m


def test_ml_detects_planted_signal():
    """正向对照：人为构造“前 5 日收益为正 → 之后更可能上涨”的序列，验证流程确实能发现真实存在的可预测性。"""
    from app.quant import ml
    rng = np.random.default_rng(1)
    n = 1500
    r = np.zeros(n)
    for t in range(n):
        past = r[max(0, t - 5):t].sum()
        r[t] = 0.004 * np.sign(past) + rng.normal(0, 0.01)
    close = 10 * np.exp(np.cumsum(r))
    open_ = np.r_[close[0], close[:-1]]
    bars = pl.DataFrame({"date": trading_days(n), "open": open_, "high": np.maximum(open_, close) * 1.002,
                         "low": np.minimum(open_, close) * 0.998, "close": close, "volume": np.full(n, 1e6),
                         "amount": np.full(n, 1e7), "turnover": np.full(n, 1.0)})
    res = ml.compare_models(bars, None, horizon=5, folds=4, models=["logistic"])
    assert res["models"][0]["has_edge"] and res["models"][0]["auc"] > 0.6


# =============================== 安全 / 校验 / 资源 ===============================
def test_host_and_origin_guards():
    from fastapi.testclient import TestClient
    from app.main import app
    c = TestClient(app)
    assert c.get("/api/learn", headers={"host": "evil.example.com"}).status_code == 403
    assert c.post("/api/alerts/events/clear", headers={"origin": "http://evil.example.com"}).status_code == 403
    assert c.post("/api/alerts/events/clear", headers={"origin": "http://testserver"}).status_code == 200
    assert c.get("/api/learn", headers={"host": "127.0.0.1:8765"}).status_code == 200


def test_request_validation():
    from fastapi.testclient import TestClient
    from app.main import app
    c = TestClient(app)
    assert c.post("/api/backtest/run", json={"symbol": "600000", "slippage_bps": -1}).status_code == 422
    assert c.post("/api/backtest/run", json={"symbol": "600000", "mode": "hack"}).status_code == 422
    assert c.post("/api/positions", json={"symbol": "600000", "shares": 0, "cost": 10}).status_code == 422
    assert c.post("/api/alerts", json={"symbol": "600000", "kind": "price", "op": "!="}).status_code == 422
    assert c.post("/api/paper/order", json={"symbol": "600000", "side": "buy", "shares": -100}).status_code == 422


def test_job_registry_is_bounded():
    from app.api import jobs
    import time
    for _ in range(80):
        jobs.submit("t", lambda p: {"ok": 1})
    time.sleep(0.3)
    jobs.submit("t", lambda p: {"ok": 1})
    assert len(jobs._jobs) <= jobs.MAX_JOBS + 2


# =============================== 基本面：时点正确 ===============================
def test_statutory_deadlines():
    from app.data.fundamentals import statutory_deadline
    assert statutory_deadline(date(2024, 3, 31)) == date(2024, 4, 30)
    assert statutory_deadline(date(2024, 6, 30)) == date(2024, 8, 31)
    assert statutory_deadline(date(2024, 9, 30)) == date(2024, 10, 31)
    assert statutory_deadline(date(2024, 12, 31)) == date(2025, 4, 30)


def test_pit_alignment_never_uses_undisclosed_reports(monkeypatch):
    """2024 年报在 2025-04-03 公告 → 2025-04-07（下一交易日）才可用；在此之前任何一天都只能看到 2024 三季报。"""
    import pandas as pd
    from app.data import fundamentals as F
    from app.data import provider
    from app.data.calendar import TradingCalendar
    cal = TradingCalendar([d for d in trading_days(800, date(2023, 1, 2)) if d != date(2025, 4, 4)])   # 清明节
    monkeypatch.setattr(F, "get_calendar", lambda: (cal, None))
    monkeypatch.setattr(F.cache, "get_frame", lambda *a, **k: None)
    monkeypatch.setattr(F.cache, "put_frame", lambda *a, **k: None)
    sina = pd.DataFrame({"日期": ["2024-09-30", "2024-12-31", "2025-03-31"], "净资产收益率(%)": ["25.6", "37.0", "10.4"],
                         "资产负债率(%)": ["13.6", "19.0", "14.1"]})
    notices = {"年报": [("贵州茅台2024年年度报告", "2025-04-03"), ("贵州茅台2024年年度报告摘要", "2025-04-03"),
                        ("关于2024年年度报告的更正公告", "2025-06-10")],
               "三季报": [("2024年第三季度报告", "2024-10-26")], "一季报": [], "半年报": []}

    def fake_call(fn, **kw):
        if "category" in kw:
            rows = notices[kw["category"]]
            return pd.DataFrame({"公告标题": [r[0] for r in rows], "公告时间": [r[1] for r in rows]})
        return sina
    monkeypatch.setattr(provider.GUARDS["sina"], "call", fake_call)
    monkeypatch.setattr(provider.GUARDS["cninfo"], "call", fake_call)
    pit, _ = F.pit_series("600519")
    row = {str(r["period"]): r for r in pit.to_dicts()}
    assert row["2024-12-31"]["disclosed"] == date(2025, 4, 3)            # 首次公告日，不被更正公告覆盖
    assert row["2024-12-31"]["available_from"] == date(2025, 4, 7)       # 跳过清明与周末
    assert row["2025-03-31"]["date_source"].startswith("法定截止日")      # 查不到公告 → 4/30 兜底
    j = F.asof_join(pit, [date(2025, 4, 3), date(2025, 4, 7), date(2025, 5, 6)])
    assert j["roe"].to_list() == [25.6, 37.0, 10.4]
    for r in j.to_dicts():                                               # 性质：任何一天都只用已公开的数据
        assert r["available_from"] <= r["date"]


def test_backtest_strategies_do_not_use_fundamentals():
    """政策：免费数据无法提供可靠的历史时点财务数据 → 回测策略不得使用任何基本面字段。"""
    import inspect
    from app.data import fundamentals as F
    from app.quant import factors
    src = inspect.getsource(bt)
    for f in factors.FUNDAMENTAL_FIELDS + list(F.PIT_FIELDS.values()):
        assert f'"{f}"' not in src, f
    from fastapi.testclient import TestClient
    from app.main import app
    assert "不参与历史回测" in TestClient(app).get("/api/backtest/strategies").json()["policy"]


# =============================== 数据质量 ===============================
def test_clean_bars_and_quality_report():
    from app.data.calendar import TradingCalendar
    from app.data.provider import clean_bars, quality_report
    days = trading_days(10, date(2024, 1, 2))
    df = pl.DataFrame({"date": days + [days[3]], "open": [10.0] * 11, "high": [10.5] * 11, "low": [9.5] * 11, "close": [10.0] * 11})
    df = df.with_columns(pl.when(pl.col("date") == days[5]).then(-1.0).otherwise(pl.col("close")).alias("close"))
    out, issues = clean_bars(df)
    assert len(out) == 9 and any("重复" in i for i in issues) and any("剔除" in i for i in issues)
    out = out.with_columns(pl.when(pl.col("date") == days[7]).then(9.0).otherwise(pl.col("low")).alias("high"))   # 最高价=9 < 开盘 10
    cal = TradingCalendar(days + trading_days(3, days[-1] + timedelta(days=1)))
    rep = quality_report(out, cal, "600000", datetime(2024, 1, 22, 20, 0, tzinfo=CN_TZ))
    assert rep["missing_days"] == 1 and rep["ohlc_inconsistent"] >= 1 and rep["stale_trading_days"] == 3 and not rep["ok"]


def test_concurrent_db_writes_are_consistent():
    """8 个线程同时写 K 线缓存与自选表：无异常、无重复、计数正确。"""
    from app.data import cache
    from app.db import get_db
    days = trading_days(50, date(2024, 1, 2))
    errs = []

    def w(k):
        try:
            for i in range(10):
                df = pl.DataFrame({"date": days, **{c: [float(k + i)] * 50 for c in ("open", "high", "low", "close")},
                                   "volume": [1.0] * 50, "amount": [1.0] * 50, "turnover": [1.0] * 50})
                cache.upsert_kline(f"c{k:05d}", "none", df, replace_all=(i % 2 == 0))
                get_db().execute("INSERT OR REPLACE INTO watchlist (symbol, name, note) VALUES (?, ?, ?)", [f"w{k}_{i}", "t", ""])
        except Exception as e:  # noqa: BLE001
            errs.append(repr(e))
    ts = [threading.Thread(target=w, args=(k,)) for k in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not errs, errs[:3]
    n = get_db().execute("SELECT count(*), count(DISTINCT symbol || CAST(date AS VARCHAR)) FROM kline WHERE symbol LIKE 'c0000%'")[0]
    assert n[0] == n[1] == 8 * 50
    assert get_db().execute("SELECT count(*) FROM watchlist WHERE symbol LIKE 'w%\\_%' ESCAPE '\\'")[0][0] == 80


# =============================== 通知（全部为模拟传输，不发送任何真实消息） ===============================
@pytest.fixture
def fake_http(monkeypatch):
    import httpx
    from app.services import notify
    sent = []
    state = {"reply": {"code": 0}}

    def handler(req: httpx.Request):
        sent.append((str(req.url), req.content.decode("utf-8")))
        return httpx.Response(200, json=state["reply"])
    real = httpx.Client
    monkeypatch.setattr(notify.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))

    class FakeSMTP:
        def __init__(self, host, port, timeout):
            sent.append((f"smtp://{host}:{port}", ""))

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def login(self, u, p):
            pass

        def sendmail(self, frm, to, msg):
            sent.append(("smtp-data", msg))
    monkeypatch.setattr(notify.smtplib, "SMTP_SSL", FakeSMTP)
    return sent, state


def test_notify_payloads_for_every_channel(fake_http):
    import json as _json
    from app.services import notify
    sent, state = fake_http
    cfgs = {"feishu": {"webhook": "https://open.feishu.cn/hook/x"}, "dingtalk": {"webhook": "https://oapi.dingtalk.com/robot/send?access_token=x"},
            "wecom": {"webhook": "https://qyapi.weixin.qq.com/x"}, "bark": {"key": "k", "server": ""}, "pushplus": {"token": "t"},
            "serverchan": {"sendkey": "s"}, "email": {"host": "smtp.qq.com", "port": 465, "user": "a@qq.com", "password": "p", "to": "b@qq.com"}}
    for kind, cfg in cfgs.items():
        notify.send_one(kind, cfg, "600519 触发", "价格 ≥ 1500")
    assert len(sent) == 8          # 6 个 HTTP + SMTP 连接 + SMTP 正文
    assert _json.loads(sent[0][1])["content"]["text"].startswith("【A-Share Quant AI")
    assert "行情" in _json.loads(sent[1][1])["text"]["content"]          # 钉钉关键词安全设置需要“行情”
    assert sent[3][0] == "https://api.day.app/k"
    # 渠道返回业务错误码 → 抛错（不会被当作送达）
    state["reply"] = {"errcode": 310000, "errmsg": "keywords not in content"}
    with pytest.raises(RuntimeError):
        notify.send_one("dingtalk", cfgs["dingtalk"], "t", "b")


def test_broadcast_isolates_failing_channel(fake_http, monkeypatch):
    from app.services import notify
    sent, state = fake_http
    monkeypatch.setattr(notify, "list_channels", lambda masked=False: [
        {"kind": "feishu", "kind_name": "飞书", "enabled": True, "config": {"webhook": "https://x"}},
        {"kind": "bogus", "kind_name": "坏渠道", "enabled": True, "config": {}},
        {"kind": "wecom", "kind_name": "企业微信", "enabled": False, "config": {"webhook": "https://y"}},
        {"kind": "bark", "kind_name": "Bark", "enabled": True, "config": {"key": "k"}}])
    res = notify.broadcast("t", "b")
    assert res[0] == "站内" and "飞书✓" in res and "Bark✓" in res and any(r.startswith("坏渠道✗") for r in res)
    assert not any("y" == u.split("/")[-1] for u, _ in sent)           # 已停用的渠道不发送


def test_channel_secrets_are_masked():
    from app.services.notify import mask
    m = mask({"webhook": "https://open.feishu.cn/open-apis/bot/v2/hook/abcdef123456", "server": "https://api.day.app"})
    assert "abcdef12" not in m["webhook"] and m["server"] == "https://api.day.app"


def test_screener_main_board_only():
    """只看主板：剔除创业板、科创板、北交所（均有 24 个月交易经验门槛），保留沪深主板全部代码段。"""
    import polars as pl
    from app.quant import factors
    codes = ["600000", "601318", "603986", "605499", "000001", "001389", "002379", "003816",
             "300750", "301269", "302132", "688981", "689009", "830799", "430047", "920001"]
    n = len(codes)
    spot = pl.DataFrame({"symbol": codes, "name": [f"股票{i}" for i in range(n)], "price": [10.0] * n,
                         "volume": [1e6] * n, "pe_ttm": [20.0] * n})
    kept = factors.prepare(spot, main_board_only=True)["symbol"].to_list()
    assert kept == codes[:8]
    assert factors.prepare(spot)["symbol"].to_list() == codes       # 默认不过滤


def _seed_stock_list():
    import polars as pl
    from app.data import cache
    cache.put_frame("stock_list", pl.DataFrame({
        "symbol": ["600519", "000001", "601899", "000858", "600887", "688981", "300750", "900901"],
        "name": ["贵州茅台", "平安银行", "紫金矿业", "五粮液", "伊利股份", "中芯国际", "宁德时代", "云赛B股"]}), "测试")


def test_resolve_stocks_codes_names_and_ambiguity():
    """批量导入解析：各种代码写法、精确名称、唯一包含匹配；不存在/非 A 股/有歧义的不猜测。"""
    from app.data import provider
    _seed_stock_list()
    ok, bad = provider.resolve_stocks("600519, sh000001；紫金矿业、茅台\n601899.SH 宁德时代(300750) 123456 900901 中国 不存在的股")
    assert [r["symbol"] for r in ok] == ["600519", "000001", "601899", "300750"]   # 重复的 茅台/601899 被去重
    reasons = {u["token"]: u for u in bad}
    assert reasons["123456"]["reason"].startswith("代码不存在")
    assert reasons["900901"]["reason"].startswith("代码不存在")                      # B 股不收
    assert len(reasons["中国"]["candidates"]) == 0 and reasons["中国"]["reason"] == "找不到这个名称"
    assert "不存在的股" in reasons
    ok2, bad2 = provider.resolve_stocks("伊利 五粮")                                  # 唯一包含匹配
    assert [r["symbol"] for r in ok2] == ["600887", "000858"] and not bad2
    import pytest
    with pytest.raises(ValueError):
        provider.resolve_stocks(" ".join(["600519"] * 201))


def test_resolve_stocks_ambiguous_lists_candidates():
    import polars as pl
    from app.data import cache, provider
    cache.put_frame("stock_list", pl.DataFrame({"symbol": ["601398", "601939", "601988"],
                                                "name": ["工商银行", "建设银行", "中国银行"]}), "测试")
    ok, bad = provider.resolve_stocks("银行")
    assert ok == [] and len(bad[0]["candidates"]) == 3 and "请写全称或代码" in bad[0]["reason"]
    ok, bad = provider.resolve_stocks("中国银行")                                     # 精确匹配优先
    assert [r["symbol"] for r in ok] == ["601988"] and not bad


def test_watchlist_batch_endpoint_keeps_existing():
    """批量加自选：新股票加入；已有的保留原备注；返回未识别项；空输入 400。"""
    from fastapi.testclient import TestClient
    from app.main import app
    from app.db import get_db
    _seed_stock_list()
    db = get_db()
    db.execute("DELETE FROM watchlist")
    db.execute("INSERT INTO watchlist (symbol, name, note, added_at) VALUES ('600519','贵州茅台','我的备注', now())")
    c = TestClient(app)
    r = c.post("/api/watchlist/batch", json={"text": "600519 紫金矿业 123456", "symbols": ["000001"]})
    assert r.status_code == 200, r.text
    j = r.json()
    assert {a["symbol"] for a in j["added"]} == {"601899", "000001"}
    assert [a["symbol"] for a in j["existing"]] == ["600519"]
    assert [u["token"] for u in j["unresolved"]] == ["123456"]
    rows = {x["symbol"]: x for x in db.query_dicts("SELECT * FROM watchlist")}
    assert set(rows) == {"600519", "601899", "000001"} and rows["600519"]["note"] == "我的备注"
    assert c.post("/api/watchlist/batch", json={"text": "  "}).status_code == 400
    db.execute("DELETE FROM watchlist")


def test_plain_summary_facts_and_no_advice():
    """大白话总结：数字与手算一致，缺数据时直说，不出现买卖建议或预测措辞。"""
    from app.quant import plain
    up = [10 * 1.005 ** i for i in range(300)]
    assert plain.trend(up)["answer"] == "最近一直在涨" and f"{1.005 ** 20 - 1:.0%}" in plain.trend(up)["detail"]
    assert plain.trend(up[::-1])["answer"] == "最近一直在跌"
    assert plain.trend(up[:30])["level"] == "none"
    # 100 → 60：最高点买入 1 万元最惨剩 6000 元
    b = plain.bumpiness([100.0] * 130 + [60.0] * 60 + [80.0] * 61)
    assert "6,000 元" in b["detail"] and "40%" in b["detail"]
    mk = [float(i) for i in range(1, 1001)]
    assert plain.valuation(900, mk)["answer"] == "比多数公司贵"
    assert plain.valuation(100, mk)["answer"] == "比多数公司便宜"
    assert "亏损" in plain.valuation(-5, mk)["answer"] and plain.valuation(None, mk)["level"] == "none"
    assert plain.business(None)["level"] == "none"
    assert plain.business({"roe": -3.0, "profit_yoy": -50.0})["answer"] == "在亏损"
    m = plain.business({"roe": 24.5, "profit_yoy": -0.4})                  # 赚钱能力强、利润持平，不能说成“不突出”或“少了 0%”
    assert m["answer"] == "赚钱能力不错" and "差不多" in m["detail"] and "0%" not in m["detail"]
    assert "很难持续" in plain.business({"roe": 12.0, "profit_yoy": 3014.0})["detail"]

    def act(sig, n=50):
        return {"active": [{"name": "MACD 金叉", "kind": "buy", "history": {"by_horizon": {"10": {"signal": {"n": n, "significant": sig}}}}}]}
    assert "不灵" in plain.signal_value(act(False))["answer"]
    assert "别太当真" in plain.signal_value(act(True))["answer"]
    assert "验证不了" in plain.signal_value(act(False, 0))["answer"]
    texts = "".join(str(x) for x in (plain.trend(up), b, plain.valuation(100, mk), plain.business({"roe": 12.0, "profit_yoy": 5.0}),
                                     plain.signal_value(act(True))))
    for bad in ("建议买", "建议卖", "可以买", "推荐", "会涨", "会跌"):
        assert bad not in texts


def _bars_from(o, c, v):
    import polars as pl
    from datetime import date, timedelta
    return pl.DataFrame({"date": [date(2020, 1, 1) + timedelta(days=i) for i in range(len(c))], "open": o, "close": c, "volume": v})


def test_hot_odds_match_hand_count_and_skip_unbuyable():
    """历史次数：每次大涨 6% 后必跌的构造序列，数出来应全部为跌；次日开盘涨停的样本剔除。"""
    from app.quant import plain
    c, o = [100.0], [100.0]
    for i in range(1, 601):
        r = 0.06 if i % 10 == 0 else -0.02 if i % 10 in (1, 2, 3) else 0.001
        o.append(c[-1])
        c.append(c[-1] * (1 + r))
    r = plain.after_similar_days(_bars_from(o, c, [1e6] * 601))            # 最后一天正好大涨
    # 触发日 10,20,…,590 共 59 次（第 600 天还没有之后 5 天）
    assert r["n"] == 59 and r["up"] == 0 and r["verdict"] == "worse" and r["like"] == "一天大涨 5% 以上"
    o2 = list(o)
    for i in range(11, 601, 10):
        o2[i] = c[i - 1] * 1.10                                             # 次日开盘即涨停
    assert plain.after_similar_days(_bars_from(o2, c, [1e6] * 601))["n"] == 0
    assert plain.after_similar_days(_bars_from(o[:100], c[:100], [1e6] * 100))["verdict"] == "none"


def test_hot_odds_random_walk_rarely_better():
    """阴性对照：随机游走上几乎不应报告“比平常好”。"""
    import numpy as np
    from app.quant import plain
    better = 0
    for seed in range(60):
        r = np.random.default_rng(seed).normal(0, 0.03, 2000)
        r[-1] = 0.06
        c = 10 * np.cumprod(1 + r)
        o = np.concatenate([[10.0], c[:-1]])
        better += plain.after_similar_days(_bars_from(o.tolist(), c.tolist(), [1e6] * 2000))["verdict"] == "better"
    assert better <= 6


def test_explain_hot_facts():
    from app.quant import plain
    e = plain.explain_hot({"name": "某某", "pct_chg": 10.0, "amount": 3e9, "turnover_rate": 20, "chg_20d": 45, "pe_ttm": -3}, {"连板数": 3, "所属行业": "半导体"})
    assert "连续 3 天涨停" in e["why"] and "30 亿元" in e["why"] and "亏损" in e["care"] and "45%" in e["care"]


def test_explain_hot_limit_up_and_penny_stock():
    from app.quant import plain
    e = plain.explain_hot({"name": "甲", "price": 0.88, "pct_chg": 10.0}, tag="涨停")
    assert "涨停" in e["why"] and "买不进去" in e["care"] and "强制退市" in e["care"]


def test_js_sources_are_serialized_and_do_not_crash():
    """回归：多个线程同时首次使用 AKShare 的 V8 引擎会让整个进程崩溃。经 SourceGuard 调用必须安全（子进程里真实运行引擎）。"""
    import subprocess
    import sys
    from pathlib import Path
    code = (
        "import threading\nfrom app.data import provider as P\n"
        "def js():\n    from py_mini_racer import MiniRacer\n    m = MiniRacer(); return m.eval('1+1')\n"
        "for k in ('sina', 'ths', 'cninfo'): P.GUARDS[k].min_interval = 0\n"
        "out = []\n"
        "def job(k):\n    for _ in range(5): out.append(P.GUARDS[k].call(js))\n"
        "ts = [threading.Thread(target=job, args=(k,)) for k in ('sina', 'ths', 'cninfo') * 2]\n"
        "[t.start() for t in ts]; [t.join() for t in ts]\nassert out == [2] * 30\n")
    import os
    env = {**os.environ, "ASQ_DB_PATH": os.environ["ASQ_DB_PATH"] + ".js"}
    r = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).resolve().parents[1], env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-500:]


def test_models_hidden_when_libomp_missing(monkeypatch):
    """别人的 Mac 没装 libomp 时，应隐藏 LightGBM/XGBoost，而不是让预测页报错。"""
    import builtins
    from app.quant import ml
    real = builtins.__import__

    class FakeXGBoostError(ValueError):
        pass

    def fake(name, *a, **k):
        if name.split(".")[0] == "lightgbm":
            raise OSError("Library not loaded: @rpath/libomp.dylib")
        if name.split(".")[0] == "xgboost":
            raise FakeXGBoostError("XGBoost Library could not be loaded")
        return real(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", fake)
    assert set(ml.available_models()) == {"logistic", "random_forest", "gbdt"}


def test_expired_calendar_does_not_block_page(monkeypatch):
    """交易日历过期但还够用时，先用旧的、后台更新；下载慢也不能让页面等。"""
    import threading
    import time as clock
    from datetime import timedelta
    from app.data import cache, provider
    today = cache.now_cn().date()
    days = [today + timedelta(days=i) for i in range(-30, 200) if (today + timedelta(days=i)).weekday() < 5]
    old = pl.DataFrame({"trade_date": days})
    release, done = threading.Event(), threading.Event()
    monkeypatch.setattr(provider, "_cal", None)
    monkeypatch.setattr(provider.cache, "get_frame_any_age", lambda key: (old, "新浪财经", cache.now_cn() - timedelta(days=30)))

    def slow():
        release.wait(5)
        done.set()
        return old
    monkeypatch.setattr(provider, "_fetch_calendar", slow)
    t = clock.monotonic()
    cal, meta = provider.get_calendar()
    assert clock.monotonic() - t < 1 and meta.cache == "stale" and days[-1] in cal.days
    release.set()
    assert done.wait(5)
    for _ in range(50):
        if provider._cal_meta.cache == "miss":
            break
        clock.sleep(0.02)
    assert provider._cal_meta.cache == "miss"
