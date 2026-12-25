"""机器学习防泄漏、因子、风险、数据层工具函数、模拟交易与 API。"""
from datetime import date, datetime

import numpy as np
import polars as pl
import pytest

from app.data import provider
from app.quant import factors, market, ml, risk
from conftest import synthetic_bars, trading_days


# ----------------------------- 机器学习 -----------------------------
def test_ml_features_causal():
    b = synthetic_bars(900, seed=3)
    full = ml.build_features(b, None, 5)
    part = ml.build_features(b.head(600), None, 5)
    for f in ml.FEATURES:
        assert np.allclose(part[f].to_numpy().astype(float), full[f].head(600).to_numpy().astype(float), equal_nan=True), f


def test_ml_random_walk_has_no_fake_edge():
    """在纯随机游走上，诚实的验证流程不应宣称“有预测力”。"""
    b = synthetic_bars(1500, seed=7, drift=0.0)
    r = ml.predict(b, None, horizon=5, model="logistic", folds=4, min_train=600, n_ensemble=8)
    assert r["oos"]["auc_ci95"][0] < 0.5 < r["oos"]["auc_ci95"][1] or not r["has_edge"]
    assert 0 <= r["prediction"]["p05"] <= r["prediction"]["prob_up"] <= r["prediction"]["p95"] <= 1


def test_ml_purge_gap():
    b = synthetic_bars(1500, seed=2)
    r = ml.predict(b, None, horizon=10, model="logistic", folds=3, min_train=600, n_ensemble=5)
    for f in r["folds"]:
        gap = (date.fromisoformat(f["test_start"]) - date.fromisoformat(f["train_end"])).days
        assert gap >= 10   # 训练集末尾与测试起点之间至少隔开 horizon+embargo 个交易日


# ----------------------------- 因子 / 风险 / 情绪 -----------------------------
def spot_frame(n=300, seed=0):
    rng = np.random.default_rng(seed)
    return pl.DataFrame({
        "symbol": [f"{600000 + i}" for i in range(n)], "name": [("ST股" if i % 50 == 0 else "股票") + str(i) for i in range(n)],
        "price": rng.uniform(3, 100, n), "pct_chg": rng.normal(0, 2, n), "change": rng.normal(0, 1, n),
        "volume": rng.uniform(1e5, 1e7, n), "amount": rng.uniform(1e7, 1e10, n), "turnover_rate": rng.uniform(0.1, 10, n),
        "volume_ratio": rng.uniform(0.3, 3, n), "pe_ttm": rng.normal(30, 40, n), "pb": rng.uniform(0.5, 8, n),
        "total_mv": rng.uniform(2e9, 5e11, n), "float_mv": rng.uniform(1e9, 4e11, n), "chg_5d": rng.normal(0, 5, n),
        "chg_20d": rng.normal(0, 10, n), "chg_60d": rng.normal(0, 20, n), "chg_ytd": rng.normal(0, 30, n),
        "main_net_inflow": rng.normal(0, 1e7, n), "amplitude": rng.uniform(1, 8, n),
    })


def test_factor_pipeline():
    df = factors.prepare(spot_frame())
    assert not df["name"].str.contains("ST").any()
    f = factors.apply_filters(df, [{"field": "pe_ttm", "op": "between", "value": [0, 30]}])
    assert f["pe_ttm"].min() >= 0 and f["pe_ttm"].max() <= 30
    s = factors.score(f, {"ep": 1.0, "pb": 1.0})
    assert s["score"].is_sorted(descending=True)
    # 低 PB 应当排名更靠前（方向 −1）
    top, bottom = s.head(20)["pb"].mean(), s.tail(20)["pb"].mean()
    assert top < bottom


def test_portfolio_risk_math():
    rng = np.random.default_rng(0)
    n = 250
    a, b = rng.normal(0, 0.02, n), rng.normal(0, 0.01, n)
    rets = pl.DataFrame({"date": trading_days(n), "A": a, "B": b})
    out = risk.portfolio_risk(rets, {"A": 0.5, "B": 0.5})
    assert sum(x["rc_pct"] for x in out["risk_contribution"]) == pytest.approx(1.0)
    assert out["cvar95_1d"] >= out["var95_1d"]
    rc = {x["symbol"]: x["rc_pct"] for x in out["risk_contribution"]}
    assert rc["A"] > rc["B"]   # 波动大的贡献更多风险


def test_sentiment_score_range():
    s = market.sentiment(spot_frame(), zt=50, dt=5, zb=10, max_lianban=4)
    assert 0 <= s["score"] <= 100 and s["level"]
    hot = market.sentiment(spot_frame().with_columns(pl.lit(5.0).alias("pct_chg")), 200, 0, 0, 7)
    assert hot["score"] > s["score"]


# ----------------------------- 数据层工具 -----------------------------
def test_symbol_normalization():
    assert provider.normalize_symbol("sh600519") == "600519"
    assert provider.full_symbol("600519") == "sh600519"
    assert provider.full_symbol("000001") == "sz000001"
    assert provider.full_symbol("920000") == "bj920000"
    assert provider.full_symbol("430047") == "bj430047"
    with pytest.raises(ValueError):
        provider.normalize_symbol("12345")


def test_factor_validation():
    step = pl.Series([1.0] * 100 + [1.1] * 100 + [1.2] * 100)
    assert provider.factor_is_valid(step)
    rng = np.random.default_rng(0)                    # 腾讯加减法复权的特征：因子每天都有 0.1%~0.3% 的变化
    drifting = pl.Series(6.9 * np.exp(np.cumsum(rng.normal(0, 0.002, 300))))
    assert not provider.factor_is_valid(drifting)


def test_resample_weekly():
    b = synthetic_bars(30)
    w = provider.resample(b, "weekly")
    assert w["volume"].sum() == pytest.approx(b["volume"].sum())
    assert w["high"].max() == b["high"].max()
    assert w["close"][-1] == b["close"][-1]


def test_parse_tencent_quote():
    line = 'v_sh600519="1~贵州茅台~600519~1542.00~1525.52~1538.68~49685~26386~23299~1541.99~1~1541.96~2~1541.90~1~1541.80~1~1541.66~1~1542.00~15~1542.03~1~1542.52~1~1542.64~5~1542.65~3~~20261211161459~16.48~1.08~1550.00~1510.60~1542.00/49685/7631113358~49685~763111~0.40~23.46~~1550.00~1510.60~2.58~19276.26~19276.26~7.11~1678.07~1372.97~1.23~-19";'
    q = provider._parse_tx_quote(line)
    assert q["name"] == "贵州茅台" and q["price"] == 1542.0 and q["limit_up"] == 1678.07 and q["limit_down"] == 1372.97
    assert q["volume"] == 4968500 and q["date"] == "2026-12-11"


# ----------------------------- 模拟交易（报价打桩，不联网） -----------------------------
@pytest.fixture
def fake_market(monkeypatch):
    from app.data.calendar import TradingCalendar
    from app.services import paper
    state = {"price": 10.0, "limit_up": 11.0, "limit_down": 9.0, "now": datetime(2026, 12, 14, 10, 0, tzinfo=provider.CN_TZ)}
    cal = TradingCalendar(trading_days(400, date(2026, 1, 1)))

    def quotes(symbols, index=False):
        qt = state.get("quote_time") or state["now"]
        return {s: {"symbol": s, "name": "测试股", "price": state["price"], "limit_up": state["limit_up"], "limit_down": state["limit_down"],
                    "suspended": state.get("suspended", False), "time": qt.isoformat(), "date": qt.date().isoformat()}
                for s in symbols}, provider.Meta("测试", "t")
    monkeypatch.setattr(provider, "get_quotes", quotes)
    monkeypatch.setattr(provider, "get_calendar", lambda: (cal, None))
    monkeypatch.setattr(paper, "now_cn", lambda: state["now"])
    paper.reset_account(100_000)
    return state


def test_paper_t_plus_one_and_limits(fake_market):
    from app.services import paper
    o = paper.place_order("600000", "buy", 1000)
    assert o["status"] == "filled"
    s = paper.place_order("600000", "sell", 1000)
    assert s["status"] == "rejected" and "T+1" in s["reason"]     # 当日买入不能卖
    fake_market["now"] = datetime(2026, 12, 15, 10, 0, tzinfo=provider.CN_TZ)
    fake_market["price"] = 9.0                                    # 跌停
    s2 = paper.place_order("600000", "sell", 1000)
    assert s2["status"] == "pending" and "跌停" in s2["reason"]
    fake_market["price"] = 9.5
    assert paper.match_pending() == 1
    summ = paper.summary()
    assert summ["holdings"] == [] and summ["realized_pnl"] < 0 and summ["total_fees"] > 10


def test_paper_buy_validation(fake_market):
    from app.services import paper
    with pytest.raises(ValueError):
        paper.place_order("600000", "buy", 150)                   # 非整手
    fake_market["price"] = 11.0
    o = paper.place_order("600000", "buy", 100)
    assert o["status"] == "pending" and "涨停" in o["reason"]
    fake_market["price"] = 10.0
    big = paper.place_order("600000", "buy", 100000)
    assert big["status"] == "rejected" and "资金不足" in big["reason"]


# ----------------------------- API（离线接口） -----------------------------
def test_api_offline_endpoints():
    from fastapi.testclient import TestClient
    from app.main import app
    c = TestClient(app)
    assert len(c.get("/api/backtest/strategies").json()["data"]) >= 6
    assert "presets" in c.get("/api/screener/meta").json()
    lessons = c.get("/api/learn").json()["data"]
    assert len(lessons) >= 15
    for l in lessons:
        d = c.get("/api/learn/" + l["id"]).json()
        assert d["formulas"] and d["code"], l["id"]     # 每节课都有公式和源码
    assert c.get("/api/alerts/meta").json()["channels"]


def test_api_unknown_path_is_404_and_no_path_escape():
    from fastapi.testclient import TestClient
    from app.main import app
    c = TestClient(app)
    assert c.get("/api/does-not-exist").status_code == 404          # 不能回退成网页
    r = c.get("/..%2F..%2Fbackend%2Fapp%2Fconfig.py")
    assert "PROJECT_ROOT" not in r.text                              # 不能读到前端目录以外的文件
    assert c.get("/").status_code == 200


def test_api_clear_alert_events():
    from fastapi.testclient import TestClient
    from app.db import get_db
    from app.main import app
    c = TestClient(app)
    get_db().execute("INSERT INTO alert_event (rule_id, symbol, message, delivered) VALUES (1, '600000', 't', '站内')")
    assert c.post("/api/alerts/events/clear").json()["ok"]
    assert c.get("/api/alerts").json()["events"] == []
