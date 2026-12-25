"""联网集成测试：用真实免费数据源验证端到端流程。默认跳过。
运行：ASQ_NETWORK_TESTS=1 python -m pytest tests/test_network.py -v
"""
import os
import time
from datetime import date

import polars as pl
import pytest

pytestmark = pytest.mark.skipif(os.environ.get("ASQ_NETWORK_TESTS") != "1", reason="设置 ASQ_NETWORK_TESTS=1 运行联网测试")


def test_real_kline_quote_and_adjust():
    from app.data import provider
    q, meta = provider.get_quotes(["600519", "000001"])
    assert q["600519"]["name"] and q["600519"]["price"] > 0 and meta.source == "腾讯财经"
    bars, m = provider.get_daily_bars("000001")
    assert len(bars) > 1000 and provider.factor_is_valid(bars["adj_factor"], bars["hfq_close"])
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


def test_real_sina_pair_matches_akshare():
    """一次取齐两种日线的自写函数，逐行和 AKShare 的结果核对。600508 价格低、分红多，最容易看出复权误差。"""
    import akshare as ak
    import requests
    from app.data import provider
    code = "600508"
    raw, hfq = provider.GUARDS["sina"].call(provider._sina_pair, code, _js=False)
    for ours, adjust, tol in ((raw, "", 1e-9), (hfq, "hfq", 0.006)):      # 后复权价我们多留几位小数，AKShare 四舍五入到分
        for left in (2, 1, 0):                                             # AKShare 用的股本接口常常超时或断开，只对这两种情况重试
            try:
                with provider._JS_LOCK:
                    ref = provider._norm_sina(ak.stock_zh_a_hist_sina(symbol=provider.full_symbol(code), adjust=adjust))
                break
            except (requests.Timeout, requests.ConnectionError):
                if not left:
                    raise
                time.sleep(5)
        assert ours["date"].to_list() == ref["date"].to_list() and len(ours) > 1000
        for c in ("open", "high", "low", "close"):
            assert (ours[c] - ref[c]).abs().max() <= tol, (adjust, c)
        for c in ("volume", "amount"):
            assert ours[c].to_list() == ref[c].to_list(), (adjust, c)


def test_real_batch_snapshot():
    """按名单批量取报价：字段齐全；涨跌停价和自己算的一致；成交量单位正确（成交额 ÷ 成交量 ≈ 股价）。"""
    from app.data import cache, provider
    from app.quant import rules
    codes = ["600519", "000001", "300750", "688981", "600508", "601398", "002594", "920819"]
    cache.put_frame("stock_list", pl.DataFrame({"symbol": codes, "name": codes}), "测试")
    df = provider._spot_batch()
    assert set(df["symbol"]) == set(codes) and set(provider.SPOT_SCHEMA) <= set(df.columns)
    day = df["quote_date"][0]
    cal, _ = provider.get_calendar()
    assert cal.is_trading_day(date.fromisoformat(day))
    quotes, _ = provider.get_quotes(codes)
    for r in df.filter((pl.col("volume") > 0) & (pl.col("limit_up") > 0)).to_dicts():
        prev = quotes[r["symbol"]]["prev_close"]
        pct = rules.limit_pct(r["symbol"], date.fromisoformat(day), name=r["name"])
        assert (r["limit_up"], r["limit_down"]) == rules.limit_prices(prev, pct, r["symbol"]), r["name"]
        assert r["amount"] / (r["volume"] * r["price"]) == pytest.approx(1, abs=0.15), r["name"]


def test_real_hot_list_is_not_the_placeholder():
    from app.data import provider
    assert provider.baidu_hot(date(2020, 1, 1), 12) == []          # 那时还没有这个榜，百度会返回一份假的
    rows, meta = provider.get_hot_list(wait=True)
    assert len(rows) >= 5 and meta.source
    assert all(len(r["symbol"]) == 6 and r["name"] for r in rows)


def test_real_calendar_reaches_next_year():
    from app.data import cache, provider
    cal, meta = provider.get_calendar()
    year = cache.now_cn().year
    end = date(year, 12, 31)
    assert meta.source == "新浪财经" and cal.days[-1].year == year + 1
    assert cal.next_trading_day(end) > end
    assert 235 <= sum(d.year == year for d in cal.days) <= 250
