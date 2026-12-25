"""联网集成测试：用真实免费数据源验证端到端流程。默认跳过。
运行：ASQ_NETWORK_TESTS=1 python -m pytest tests/test_network.py -v
"""
import os

import pytest

pytestmark = pytest.mark.skipif(os.environ.get("ASQ_NETWORK_TESTS") != "1", reason="设置 ASQ_NETWORK_TESTS=1 运行联网测试")


def test_real_kline_quote_and_adjust():
    from app.data import provider
    q, meta = provider.get_quotes(["600519", "000001"])
    assert q["600519"]["name"] and q["600519"]["price"] > 0 and meta.source == "腾讯财经"
    bars, m = provider.get_daily_bars("000001")
    assert len(bars) > 1000 and provider.factor_is_valid(bars["adj_factor"])
    # 前复权最后一根收盘价应等于不复权收盘价
    k, _ = provider.get_kline("000001", "daily", "qfq", live=False)
    assert abs(k["close"][-1] - bars["close"][-1]) < 0.02


def test_real_backtest_and_signals():
    from app.data import provider
    from app.quant import backtest as bt, signals
    bars, _ = provider.get_daily_bars("000001")
    bench, _ = provider.get_index_daily("sh000300")
    r = bt.backtest_single(bars, "000001", "breakout", bench=bench)
    assert r["metrics"]["benchmark_return"] is not None
    k, _ = provider.get_kline("000001", "daily", "qfq", live=False)
    assert signals.analyze(k)["decision"] in ("偏多条件触发", "偏空条件触发", "无明显方向")


def test_real_notices_and_financials():
    from app.data import provider
    n, meta = provider.get_notices("600519", 365)
    assert len(n) > 0 and meta.source == "巨潮资讯"
    f, _ = provider.get_financials("600519")
    assert f["periods"] and any(r["indicator"] == "营业总收入" for r in f["rows"])
