"""可靠性回归测试：每一条都对应一个真实出现过的问题，写明旧代码错在哪里。全部离线，可在 Windows / macOS / Linux 上运行。

涨跌停价、成交量单位、除权参考价用的是 2026-12-25 收盘后从交易所行情里抄下来的真实数字；其余为合成数据，只用来检验算法。
"""
from __future__ import annotations

import io
import json
import os
import threading
import time as clock
import zipfile
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import duckdb
import numpy as np
import pandas as pd
import polars as pl
import pytest

from app import db as dbmod
from app.config import CN_TZ
from app.data import cache, provider
from app.data.calendar import TradingCalendar, extend_days
from app.quant import rules
from app.services import backup, joblog, monitor, paper, predlog

FRIDAY = date(2026, 12, 25)


def at(y, m, d, hh=0, mm=0, ss=0) -> datetime:
    return datetime(y, m, d, hh, mm, ss, tzinfo=CN_TZ)


def calendar() -> TradingCalendar:
    """2026 年 11–12 月没有节假日，用工作日；2027 年由平台自己按官方公告补。"""
    days = [date(2026, 11, 2) + timedelta(days=i) for i in range(60)]
    return TradingCalendar(extend_days([d for d in days if d.weekday() < 5], date(2027, 12, 31))[0])


def wait_until(ok, seconds: float = 5.0) -> bool:
    end = clock.monotonic() + seconds
    while clock.monotonic() < end:
        if ok():
            return True
        clock.sleep(0.01)
    return ok()


@pytest.fixture
def env(monkeypatch, tmp_path):
    """每个测试用一个全新的数据库、备份文件夹和可以拨动的时钟，绝不碰用户的数据。"""
    old = dbmod._db
    db = dbmod.Database(tmp_path / "t.duckdb")
    dbmod.set_db(db)
    monkeypatch.setattr(backup, "BACKUP_DIR", tmp_path / "backup")
    monkeypatch.setattr(backup, "DB_PATH", tmp_path / "t.duckdb")
    state = SimpleNamespace(now=at(2026, 12, 25, 10, 0), db=db, cal=calendar(), quotes={}, tmp=tmp_path)
    for mod in (cache, joblog, monitor, paper, predlog, backup):
        monkeypatch.setattr(mod, "now_cn", lambda: state.now)
    monkeypatch.setattr(provider, "get_calendar", lambda: (state.cal, None))
    monkeypatch.setattr(provider, "get_quotes", lambda symbols, index=False: (
        {s: state.quotes[s] for s in symbols if s in state.quotes}, provider.Meta("测试", "t")))
    monkeypatch.setattr(provider, "_bg_failed", {})
    monkeypatch.setattr(provider, "_bg_running", set())
    monkeypatch.setattr(monitor, "_unpredictable", set())
    monkeypatch.setattr(joblog, "LABELS", dict(joblog.LABELS))
    yield state
    wait_until(lambda: not provider._bg_running)
    dbmod.set_db(old)
    type(db).close(db)


def quote(state, symbol="600000", price=10.0, up=11.0, down=9.0, when=None, **kw) -> None:
    t = when or state.now
    state.quotes[symbol] = {"symbol": symbol, "name": "测试股", "price": price, "prev_close": 10.0, "limit_up": up, "limit_down": down,
                            "suspended": False, "time": t.isoformat(), "date": t.date().isoformat(), **kw}


# =============================== 涨跌停价 ===============================
@pytest.mark.parametrize("code,name,prev,up,down", [
    ("000623", "吉林敖东", 17.15, 18.87, 15.44), ("603005", "晶方科技", 20.15, 22.17, 18.14), ("600508", "上海能源", 7.85, 8.64, 7.07),
    ("002856", "*ST美芝", 16.95, 18.65, 15.26), ("600182", "S佳通", 10.1, 10.61, 9.6),
    ("920000", "安徽凤凰", 9.23, 11.99, 6.47), ("920005", "鼎佳精密", 21.26, 27.63, 14.89), ("920014", "特瑞斯", 7.23, 9.39, 5.07),
    ("920018", "宏远股份", 14.05, 18.26, 9.84),
    ("600519", "贵州茅台", 1526.75, 1679.43, 1374.08), ("300750", "宁德时代", 206.41, 247.69, 165.13), ("688981", "中芯国际", 113.5, 136.2, 90.8),
])
def test_limit_prices_match_exchange(code, name, prev, up, down):
    """旧代码用浮点数相乘再取整，且北交所也四舍五入：前 9 只都差 1 分钱（S佳通还用错了 10%）。"""
    assert rules.limit_prices(prev, rules.limit_pct(code, FRIDAY, name=name), code) == (up, down)


def test_st_main_board_limit_changes_on_effective_date():
    assert rules.limit_pct("002856", date(2026, 7, 5), name="*ST美芝") == 0.05
    assert rules.limit_pct("002856", date(2026, 7, 6), name="*ST美芝") == 0.10


def test_new_stock_names_have_no_limit():
    assert rules.is_new_no_limit("C优邦科技") and rules.is_new_no_limit("N羲禾")
    assert not rules.is_new_no_limit("贵州茅台") and not rules.is_new_no_limit("*ST美芝")


# =============================== 实时报价 ===============================
_LINE = ('v_sh600519="1~贵州茅台~600519~1542.00~1525.52~1538.68~49685~26386~23299~1541.99~1~1541.96~2~1541.90~1~1541.80~1~1541.66~1~1542.00~15~'
         '1542.03~1~1542.52~1~1542.64~5~1542.65~3~~20261211161459~16.48~1.08~1550.00~1510.60~1542.00/49685/7631113358~49685~763111~0.40~23.46~~'
         '1550.00~1510.60~2.58~19276.26~19276.26~7.11~1678.07~1372.97~1.23~-19";')


def tx_line(**fields) -> str:
    """按腾讯报价的字段序号改写一行：tx_line(f2="688981", f36="34668432")。"""
    head, body = _LINE.split('"')[0], _LINE.split('"')[1].split("~")
    for k, v in fields.items():
        body[int(k[1:])] = v
    return head + '"' + "~".join(body) + '";'


def test_star_board_volume_is_in_shares():
    """旧代码把科创板的成交量（单位是股）也乘了 100。真实样本：中芯国际 34668432 股、39.6078 亿元、收盘 115.50。"""
    q = provider._parse_tx_quote(tx_line(f2="688981", f3="115.50", f36="34668432", f37="396078"))
    assert q["volume"] == 34668432
    assert q["amount"] / (q["volume"] * q["price"]) == pytest.approx(1, abs=0.03)
    assert provider._parse_tx_quote(tx_line(f36="20681"))["volume"] == 2068100      # 主板的单位是手


def test_before_open_is_not_suspended():
    """开盘前所有股票的成交量和开盘价都是 0，旧代码会说全市场都停牌。"""
    zero = {"f5": "0.00", "f36": "0"}
    assert not provider._parse_tx_quote(tx_line(f30="20261225092000", **zero))["suspended"]
    assert provider._parse_tx_quote(tx_line(f30="20261225100000", **zero))["suspended"]
    assert not provider._parse_tx_quote(tx_line(f30="20261225100000"))["suspended"]


def test_suspended_stock_keeps_order_waiting(env):
    quote(env, suspended=True)
    paper.reset_account(100_000)
    o = paper.place_order("600000", "buy", 100)
    assert o["status"] == "pending" and "停牌" in o["reason"]


# =============================== 交易日历 ===============================
def test_calendar_covers_next_year():
    cal = calendar()
    assert cal.next_trading_day(date(2026, 12, 31)) == date(2027, 1, 4)
    assert cal.next_trading_day(date(2027, 2, 4)) == date(2027, 2, 15)              # 春节
    assert not cal.is_trading_day(date(2027, 10, 1)) and cal.is_trading_day(date(2027, 10, 8))


def test_next_trading_day_never_goes_back():
    """旧代码在日历用完时返回日历的最后一天，也就是过去的日期。"""
    cal = TradingCalendar([date(2026, 12, 30), date(2026, 12, 31)])
    assert cal.next_trading_day(date(2026, 12, 31)) == date(2027, 1, 1)
    assert cal.next_trading_day(date(2027, 3, 5)) == date(2027, 3, 8)


def test_calendar_is_rechecked_while_running(env, monkeypatch):
    """旧代码只在启动时读一次日历，服务连续开几个月就会一直用旧的。"""
    monkeypatch.undo()                                   # 这里要测真正的 get_calendar
    now = {"t": at(2026, 12, 25, 10, 0)}
    monkeypatch.setattr(cache, "now_cn", lambda: now["t"])
    for k in ("_cal", "_cal_meta", "_cal_checked"):
        monkeypatch.setattr(provider, k, None)
    known = [d for d in calendar().days if d.year == 2026]
    cache.put_frame("calendar", pl.DataFrame({"trade_date": known}), "测试")
    assert provider.get_calendar()[1].extra["source_until"] == "2026-12-31"
    cache.put_frame("calendar", pl.DataFrame({"trade_date": [*known, date(2027, 1, 4)]}), "测试")
    now["t"] += timedelta(hours=1)
    assert provider.get_calendar()[1].extra["source_until"] == "2026-12-31"          # 12 小时内不重复读
    now["t"] += timedelta(hours=12)
    assert provider.get_calendar()[1].extra["source_until"] == "2027-01-04"


# =============================== 行情有效期 ===============================
@pytest.mark.parametrize("fetched,now,ok", [
    (at(2026, 12, 25, 10, 0), at(2026, 12, 25, 10, 2), True),            # 盘中，3 分钟内
    (at(2026, 12, 25, 10, 0), at(2026, 12, 25, 10, 4), False),
    (at(2026, 12, 25, 14, 59, 50), at(2026, 12, 25, 15, 6), False),      # 收盘前抓的，不能当收盘行情
    (at(2026, 12, 25, 15, 6), at(2026, 12, 25, 15, 20), True),
    (at(2026, 12, 25, 15, 6), at(2026, 12, 25, 20, 0), False),           # 盘后交易 15:30 才结束，成交量还会变
    (at(2026, 12, 25, 15, 36), at(2026, 12, 25, 23, 0), True),
    (at(2026, 12, 25, 11, 29), at(2026, 12, 25, 12, 0), False),          # 午休
    (at(2026, 12, 25, 11, 32), at(2026, 12, 25, 12, 50), True),
    (at(2026, 12, 25, 15, 36), at(2026, 12, 27, 12, 0), True),           # 周末用周五收盘的
    (at(2026, 12, 25, 14, 0), at(2026, 12, 27, 12, 0), False),
    (at(2026, 12, 25, 15, 36), at(2026, 12, 28, 9, 0), True),            # 周一开盘前
    (at(2026, 12, 25, 15, 36), at(2026, 12, 28, 9, 31), False),          # 周一开盘后
])
def test_quote_validity_window(fetched, now, ok):
    assert calendar().is_current(fetched, now, timedelta(minutes=3)) is ok


def test_snapshot_started_before_close_is_not_final(env):
    """14:59 开始、15:06 才抓完的快照混着收盘前的价格。旧代码记的是抓完的时间，会一直当成收盘行情。"""
    env.now = at(2026, 12, 25, 14, 59)

    def slow():
        env.now = at(2026, 12, 25, 15, 6)
        return pl.DataFrame({"x": [1]}), "测试"
    provider._serve("t:slow", "spot", slow, provider._market_fresh(timedelta(minutes=3)), wait=True)
    assert cache.get_frame_any_age("t:slow")[2] == at(2026, 12, 25, 14, 59)
    _, meta = provider._serve("t:slow", "spot", lambda: (pl.DataFrame({"x": [2]}), "测试"), provider._market_fresh(timedelta(minutes=3)), wait=True)
    assert meta.cache == "miss"                         # 重新抓了一次


def test_intraday_limit_pool_is_not_kept_forever(env, monkeypatch):
    """旧代码认为过去日期的涨停池不会变，于是把盘中抓的半成品永久保存。"""
    calls = []

    def pool(date):
        calls.append(date)
        return pd.DataFrame({"代码": [f"60000{len(calls)}"]})
    monkeypatch.setattr(provider, "_ak", lambda: SimpleNamespace(stock_zt_pool_em=pool))
    monkeypatch.setitem(provider.GUARDS, "em_pool", provider.SourceGuard("测试", 0))
    env.now = at(2026, 12, 25, 10, 0)
    provider._pool("zt", FRIDAY, wait=True)
    env.now = at(2026, 12, 28, 10, 0)
    df, _ = provider._pool("zt", FRIDAY, wait=True)
    assert len(calls) == 2 and df["代码"][0] == "600002"
    provider._pool("zt", FRIDAY, wait=True)              # 收盘后抓的才是终值，不再重复抓
    assert len(calls) == 2


# =============================== 先给旧数据、后台更新 ===============================
def test_serve_returns_old_data_and_fetches_once(env):
    """旧代码让页面等抓取完成（全市场要十几秒到一分钟），同时打开几个页面还会各抓一遍。"""
    cache.put_frame("t:serve", pl.DataFrame({"x": [1]}), "测试", at=at(2026, 12, 24, 10, 0))
    go, calls = threading.Event(), []

    def fetch():
        calls.append(1)
        go.wait(5)
        return pl.DataFrame({"x": [2]}), "测试"
    got = []

    def ask():
        got.append(provider._serve("t:serve", "spot", fetch, lambda t: t >= env.now))
    t0 = clock.monotonic()
    threads = [threading.Thread(target=ask) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(5)
    took = clock.monotonic() - t0
    go.set()
    assert took < 3 and len(got) == 8                    # 抓取要等 go 信号；页面没有等它
    assert all(df["x"][0] == 1 and m.cache == "stale" and m.extra["refreshing"] for df, m in got)
    assert wait_until(lambda: not provider._bg_running)
    assert len(calls) == 1
    df, m = provider._serve("t:serve", "spot", fetch, lambda t: t >= env.now)
    assert df["x"][0] == 2 and m.cache == "hit"


def test_failed_refresh_waits_a_minute_before_retry(env, monkeypatch):
    cache.put_frame("t:fail", pl.DataFrame({"x": [1]}), "测试", at=at(2026, 12, 24, 10, 0))
    calls = []

    def fetch():
        calls.append(1)
        raise provider.DataUnavailable("测试：连不上")

    def ask():
        r = provider._serve("t:fail", "spot", fetch, lambda t: False)
        assert wait_until(lambda: not provider._bg_running)
        return r
    ask()
    df, m = ask()
    assert len(calls) == 1 and df["x"][0] == 1 and m.extra["refreshing"] is False
    monkeypatch.setitem(provider._bg_failed, "t:fail", clock.monotonic() - provider.BG_RETRY_S - 1)
    ask()
    assert len(calls) == 2


# =============================== 热搜榜、复权、除权日 ===============================
def test_fake_hot_list_is_rejected(env, monkeypatch):
    """百度在没有数据的日期会返回一份固定的榜单，看起来和真的一样；旧代码直接拿来显示。"""
    def row(sym, heat, ex="SH"):
        return {"symbol": sym, "name": "测试", "exchange": ex, "pct_chg": "1.00", "heat": heat}
    fake = [row(f"60000{i}", 100 + i) for i in range(6)]
    real = [row(f"60000{i}", 9000 + i) for i in range(5)] + [row("00700", 9999, "HK")]
    monkeypatch.setattr(provider, "_baidu_hot_raw", lambda day, hour, n=30: real if day == FRIDAY else fake)
    assert provider.baidu_hot(date(2026, 12, 20), 12) == []
    got = provider.baidu_hot(FRIDAY, 15)
    assert [r["symbol"] for r in got] == [f"60000{i}" for i in range(5)] and got[0]["rank"] == "1"      # 港股去掉，重新编号


def test_factor_rounding_noise_is_not_an_error():
    """后复权价四舍五入到分，2 元的股票复权因子每天都会抖一点；旧代码因此判为无效，退回不复权价。"""
    raw = np.round(2 + 0.3 * np.sin(np.arange(500) / 9), 2)
    hfq = np.round(raw * 1.7345, 2)
    f = pl.Series(hfq / raw)
    assert not provider.factor_is_valid(f)                                # 不扣除舍入误差就会误判
    assert provider.factor_is_valid(f, pl.Series(hfq))
    added = np.round(raw + 3.0, 2)                                        # 加减法复权：必须仍然判为无效
    assert not provider.factor_is_valid(pl.Series(added / raw), pl.Series(added))


@pytest.mark.parametrize("adjust,k", [("qfq", 1.0), ("hfq", 2.0)])
def test_ex_dividend_day_has_no_fake_drop(env, adjust, k):
    """真实例子：601800 前一天收 6.40，除权参考价 6.31，当天其实只跌 0.32%。旧代码画出来是跌 1.7%。"""
    days = env.cal.recent(5, date(2026, 12, 24))
    n = len(days)
    out = pl.DataFrame({"date": days, **{c: [6.40 * k] * n for c in ("open", "high", "low", "close")},
                        "volume": [1e6] * n, "amount": [6.4e6] * n, "turnover": [1.0] * n, "partial": [False] * n})
    base = pl.DataFrame({"date": days, "close": [6.40] * n, "adj_factor": [2.0] * n})
    quote(env, "601800", 6.29, prev_close=6.31, open=6.30, high=6.33, low=6.27, volume=1e6, amount=6.3e6)
    got, note = provider._append_live_bar("601800", out, base, adjust)
    assert got.height == n + 1 and got["partial"][-1] and "除权除息日" in note
    assert got["close"][-1] / got["close"][-2] - 1 == pytest.approx(6.29 / 6.31 - 1, abs=2e-4)


# =============================== 模拟交易：试算 ===============================
def _same_as_trade(p: dict) -> None:
    t = dbmod.get_db().query_dicts("SELECT * FROM paper_trade ORDER BY id DESC LIMIT 1")[0]
    assert (p["price"], p["amount"], p["shares"]) == (t["price"], t["amount"], t["shares"])
    assert p["fees"]["commission"] == t["commission"] and p["fees"]["stamp_tax"] == t["stamp_tax"] and p["fees"]["transfer_fee"] == t["transfer_fee"]
    assert p["cash_after"] == pytest.approx(paper.ensure_account()["cash"], abs=0.006)


@pytest.mark.parametrize("code,shares,price", [("600000", 1000, 10.0), ("688981", 201, 115.5), ("920000", 101, 9.23), ("000001", 100, 3.33)])
@pytest.mark.parametrize("kind", ["market", "limit"])
def test_preview_equals_real_fill(env, code, shares, price, kind):
    paper.reset_account(1_000_000)
    quote(env, code, price, up=price * 1.1, down=price * 0.9)
    p = paper.preview(code, "buy", shares, kind, price * 1.02 if kind == "limit" else None)
    assert p["ok"] and p["problem"] is None and p["when"] == "现在成交" and not p["estimated"]
    assert dbmod.get_db().execute("SELECT count(*) FROM paper_order")[0][0] == 0       # 只算，不下单
    assert paper.place_order(code, "buy", shares, kind, price * 1.02 if kind == "limit" else None)["status"] == "filled"
    _same_as_trade(p)
    assert p["fees"]["stamp_tax"] == 0 and p["fees"]["commission"] >= 5

    env.now = at(2026, 12, 28, 10, 0)
    quote(env, code, price * 1.05, up=price * 1.2, down=price * 0.9)
    s = paper.preview(code, "sell", shares)
    assert s["ok"] and s["fees"]["stamp_tax"] > 0 and s["total"] == pytest.approx(s["amount"] - s["fees"]["total"], abs=0.006)
    assert paper.place_order(code, "sell", shares)["status"] == "filled"
    _same_as_trade(s)


def test_preview_says_why_not(env):
    paper.reset_account(5000)                            # 几千元也能练习
    quote(env)
    assert "可用资金不足" in paper.preview("600000", "buy", 500)["problem"]            # 5000 元本身够，加上手续费就不够
    assert "100 股的整数倍" in paper.preview("600000", "buy", 150)["problem"]
    assert "没有这只股票" in paper.preview("600000", "sell", 100)["problem"]
    paper.place_order("600000", "buy", 100)
    p = paper.preview("600000", "sell", 100)
    assert not p["ok"] and "T+1" in p["problem"]
    quote(env, price=11.0)                               # 涨停：可以提交，但暂时买不进
    p = paper.preview("600000", "buy", 100)
    assert p["ok"] and "涨停" in p["problem"] and p["when"] == "涨停打开后成交"
    with pytest.raises(ValueError):
        paper.reset_account(0)


def test_new_stock_without_limits_can_trade(env):
    """新股头几天没有涨跌停，数据源给的涨停价是 -1；旧代码会当成“早就涨停了”，永远买不进，还会乱发涨停提醒。"""
    paper.reset_account(100_000)
    quote(env, "301639", 50.0, up=-1.0, down=-1.0)
    assert paper.preview("301639", "buy", 100)["problem"] is None
    assert paper.place_order("301639", "buy", 100)["status"] == "filled"
    for kind in ("limit_up", "limit_down"):
        assert monitor._check_rule({"symbol": "301639", "kind": kind, "op": ">=", "value": 0}, env.quotes["301639"]) is None


def test_doomed_order_is_rejected_when_market_is_closed(env):
    """旧代码晚上什么单都收，第二天开盘才告诉用户钱不够。"""
    paper.reset_account(1000)
    env.now = at(2026, 12, 25, 20, 0)
    quote(env, when=at(2026, 12, 25, 15, 0))
    assert paper.place_order("600000", "buy", 1000)["status"] == "rejected"
    paper.reset_account(100_000)
    o = paper.place_order("600000", "buy", 1000)
    assert o["status"] == "pending" and "12 月 28 日（周一）" in o["reason"] and o["status_label"] == "等着成交"
    p = paper.preview("600000", "buy", 1000)
    assert p["estimated"] and p["when"] == "下个交易日开盘后成交"


def test_close_is_backfilled_with_each_days_own_price(env, monkeypatch):
    """电脑睡了几天：旧代码只会把醒来时的净值记到当天，中间几天永远空着。"""
    days = [date(2026, 12, 21), date(2026, 12, 22), date(2026, 12, 23), date(2026, 12, 24)]
    close = [10.0, 11.0, 12.0, 13.0]
    env.now = at(2026, 12, 21, 10, 0)
    paper.reset_account(100_000)
    quote(env)
    paper.place_order("600000", "buy", 1000)
    cash1 = paper.ensure_account()["cash"]
    env.now = at(2026, 12, 23, 10, 0)
    quote(env, price=12.0, up=13.0)
    paper.place_order("600000", "sell", 400)
    cash2 = paper.ensure_account()["cash"]
    env.now = at(2026, 12, 25, 10, 0)                    # 周五盘中才醒：周五还没收盘，不能记
    quote(env, price=99.0, up=100.0)
    bars = pl.DataFrame({"date": days, "close": close})
    monkeypatch.setattr(provider, "get_kline", lambda *a, **k: (bars, None))
    assert paper.close_due()
    r = paper.daily_close()
    assert r["days"] == [str(d) for d in days] and not r["errors"]
    got = [x[0] for x in dbmod.get_db().execute("SELECT equity FROM paper_equity ORDER BY date")]
    assert got == pytest.approx([cash1 + 1000 * 10, cash1 + 1000 * 11, cash2 + 600 * 12, cash2 + 600 * 13])
    assert not paper.close_due()


def test_close_waits_for_missing_price(env, monkeypatch):
    env.now = at(2026, 12, 24, 10, 0)
    paper.reset_account(100_000)
    quote(env)
    paper.place_order("600000", "buy", 100)
    env.now = at(2026, 12, 24, 15, 10)
    env.quotes.clear()
    monkeypatch.setattr(provider, "get_kline", lambda *a, **k: (pl.DataFrame({"date": [date(2026, 12, 23)], "close": [9.0]}), None))
    r = paper.daily_close()
    assert r["days"] == [] and "还没更新" in r["errors"][0] and paper.close_due()      # 不拿前一天的价格凑数，下次再补


# =============================== 预测记录 ===============================
def _pred(as_of="2026-12-24", prob=0.6, model="gbdt") -> dict:
    return {"as_of": as_of, "horizon": 5, "model": model, "has_edge": False, "verdict": "测试",
            "prediction": {"prob_up": prob, "p05": -0.05, "p95": 0.05, "ensemble_size": 1}, "oos": {"auc": 0.5}}


def test_same_prediction_is_recorded_once(env):
    """旧代码每打开一次页面就多记一条，同一个预测会被重复计分。"""
    env.now = at(2026, 12, 24, 18, 0)
    a = predlog.record("600000", _pred())
    b = predlog.record("600000", _pred(prob=0.7))
    assert not a["duplicate"] and b["duplicate"] and b["id"] == a["id"] and b["prob_up"] == 0.6
    assert not predlog.record("600000", _pred(model="logistic"))["duplicate"]
    env.now = at(2026, 12, 25, 10, 0)                    # 开盘后再做的不计分，和开盘前那条不是一回事
    late = predlog.record("600000", _pred())
    assert not late["duplicate"] and not late["eligible"]
    assert predlog.recorded(date(2026, 12, 24), 5, "gbdt") == {"600000"}
    assert predlog.verify_chain()["intact"] and predlog.stats()["logged"] == 3


def test_old_duplicates_count_once(env):
    """旧版本留下的重复记录不能删（会破坏哈希链），统计时只算第一次。"""
    env.now = at(2026, 12, 24, 18, 0)
    predlog.record("600000", _pred())
    second = predlog.record("600001", _pred())
    env.db.execute("UPDATE prediction_log SET symbol='600000' WHERE id=?", [second["id"]])
    s = predlog.stats()
    assert s["logged"] == 2 and s["eligible"] == 1 and s["duplicates"] == 1


# =============================== 备份与恢复 ===============================
def _fill_db(env) -> None:
    env.now = at(2026, 12, 24, 10, 0)
    paper.reset_account(100_000)
    quote(env)
    paper.place_order("600000", "buy", 1000)
    db = env.db
    db.execute("INSERT INTO watchlist (symbol, name, added_at) VALUES ('600000', '测试股', ?), ('000001', '“引号”,逗号', ?)", [env.now, env.now])
    db.execute("INSERT INTO app_setting VALUES ('k', ?, ?)", [json.dumps({"中文": [1, None, 1.5]}, ensure_ascii=False), env.now])
    db.execute("INSERT INTO hot_daily VALUES (?, 1, '600000', '测试股', '测试')", [date(2026, 12, 24)])
    env.now = at(2026, 12, 24, 18, 0)
    predlog.record("600000", _pred())


def _dump(db) -> dict:
    return {t: sorted(map(repr, db.execute(f"SELECT * FROM {t}"))) for t in backup.TABLES}


def test_backup_round_trip(env):
    _fill_db(env)
    before = _dump(env.db)
    r = backup.run()
    path = backup.BACKUP_DIR / r["file"]
    assert r["rows"]["watchlist"] == 2 and path.is_file() and backup.status()["count"] == 1
    if os.name != "nt":                                  # 里面有通知渠道的密钥，只能自己读
        assert path.stat().st_mode & 0o777 == 0o600 and backup.BACKUP_DIR.stat().st_mode & 0o777 == 0o700
    new = dbmod.Database(env.tmp / "new.duckdb")         # 换新电脑：恢复到一个空的数据库
    try:
        backup.restore(path, new)
        assert _dump(new) == before
        dbmod.set_db(new)
        assert predlog.verify_chain()["intact"]
        used = {i for (i,) in new.execute("SELECT id FROM paper_lot UNION SELECT id FROM paper_order UNION SELECT id FROM paper_trade")}
        fresh = new.execute("INSERT INTO alert_rule (symbol) VALUES ('600000') RETURNING id")[0][0]
        assert fresh > max(used)                         # 新编号不能和恢复进来的撞上
    finally:
        dbmod.set_db(env.db)
        new.close()


def test_restore_is_reversible_and_keeps_newer_predictions(env):
    _fill_db(env)
    first = backup.BACKUP_DIR / backup.run()["file"]
    env.now = at(2026, 12, 25, 18, 0)
    env.db.execute("DELETE FROM watchlist")
    predlog.record("600000", _pred("2026-12-25"))
    r = backup.restore(first, env.db)
    assert env.db.execute("SELECT count(*) FROM watchlist")[0][0] == 2
    assert "prediction_log" in r["kept"] and env.db.execute("SELECT count(*) FROM prediction_log")[0][0] == 2
    backup.restore(backup.BACKUP_DIR / r["safety_backup"], env.db)      # 反悔
    assert env.db.execute("SELECT count(*) FROM watchlist")[0][0] == 0


def test_damaged_backup_changes_nothing(env):
    _fill_db(env)
    good = (backup.BACKUP_DIR / backup.run()["file"]).read_bytes()
    before = _dump(env.db)
    def flip(i):
        b = bytearray(good)
        b[i] ^= 0xFF
        return bytes(b)
    other = io.BytesIO()
    with zipfile.ZipFile(other, "w") as z:
        z.writestr("别的文件.txt", "hello")
    for raw in (flip(len(good) // 2), good[: len(good) // 2], other.getvalue(), b"", "不是压缩包".encode()):
        p = env.tmp / "bad.zip"
        p.write_bytes(raw)
        with pytest.raises(ValueError):
            backup.restore(p, env.db)
    for i in range(0, len(good), max(1, len(good) // 400)):             # 坏在哪个字节，解压库报的错都不一样（Linux 上曾漏掉 zlib.error）
        p.write_bytes(flip(i))
        try:
            backup.read_backup(p)                                       # 改到不影响内容的字节（如文件时间）时，能正常读出也对
        except ValueError as e:
            assert "已经损坏" in str(e) or "没有数据" in str(e) or "更新版本" in str(e)
    with pytest.raises(ValueError):
        backup.restore(env.tmp / "没有这个文件.zip", env.db)
    assert _dump(env.db) == before
    assert not list(backup.BACKUP_DIR.glob("before-restore-*"))         # 校验在最前面，什么都还没做


def test_restore_failure_rolls_back(env, monkeypatch):
    _fill_db(env)
    path = backup.BACKUP_DIR / backup.run()["file"]
    before, real = _dump(env.db), backup._insert

    def broken(tx, table, tbl, where=""):
        if table == "paper_trade":
            raise RuntimeError("测试：写到一半出错")
        return real(tx, table, tbl, where)
    monkeypatch.setattr(backup, "_insert", broken)
    with pytest.raises(RuntimeError):
        backup.restore(path, env.db)
    assert _dump(env.db) == before


def test_backup_rotation_only_touches_own_files(env):
    env.db.execute("INSERT INTO watchlist (symbol, name) VALUES ('600000', '测试股')")
    backup.BACKUP_DIR.mkdir()
    mine = backup.BACKUP_DIR / "我自己放的.zip"
    mine.write_bytes(b"x")
    for i in range(backup.KEEP + 3):
        env.now = at(2026, 12, 1, 16, 20) + timedelta(days=i)
        backup.run()
    assert backup.status()["count"] == backup.KEEP and mine.exists()
    assert backup.status()["last"].startswith("2026-12-17")
    assert not backup.is_due(env.now + timedelta(hours=23)) and backup.is_due(env.now + timedelta(hours=25))


def test_empty_database_makes_no_backup(env):
    assert backup.run()["skipped"] and backup.status()["count"] == 0 and backup.is_due()


def test_backup_reads_single_threaded(env, monkeypatch):
    """pyarrow 多线程读过 parquet 后，进程退出时偶尔会卡死，恢复命令就一直停在那里（实测约八分之一的概率）。"""
    _fill_db(env)
    seen, real = [], backup.pq.read_table
    monkeypatch.setattr(backup.pq, "read_table", lambda src, **kw: (seen.append(kw), real(src, **kw))[1])
    backup.read_backup(backup.BACKUP_DIR / backup.run()["file"])
    assert seen and all(kw == {"use_threads": False, "pre_buffer": False} for kw in seen)


@pytest.mark.parametrize("message,busy", [
    ("IO Error: Could not set lock on file \"quant.duckdb\": Conflicting lock is held in python (PID 4321)", True),
    ("IO Error: Cannot open file \"quant.duckdb\": 另一个程序正在使用此文件。\nFile is already open in \nC:\\python.exe (PID 4321)", True),
    ("IO Error: The file \"quant.duckdb\" exists, but it is not a valid DuckDB database file!", False),
])
def test_restore_command_refuses_while_running(env, monkeypatch, capsys, message, busy):
    _fill_db(env)
    backup.run()

    def locked(path):
        raise duckdb.IOException(message)
    monkeypatch.setattr(backup, "Database", locked)
    assert backup.main(["restore", "1", "--yes"]) == (backup.BUSY if busy else 1)
    text = capsys.readouterr().out
    assert ("进程号 4321" in text and "平台正在运行" in text) if busy else "损坏" in text


def test_restore_command_cancel_and_success(env, monkeypatch, capsys):
    _fill_db(env)
    backup.run()
    env.db.execute("DELETE FROM watchlist")
    count = "SELECT count(*) FROM watchlist"
    monkeypatch.setattr(env.db, "close", lambda: None)    # 命令结束时会关闭数据库，这里借用测试的连接，先不关
    monkeypatch.setattr(backup, "Database", lambda path: env.db)

    def no_input(prompt):
        raise EOFError
    for answer in (lambda prompt: "n", lambda prompt: "", no_input):
        monkeypatch.setattr("builtins.input", answer)
        assert backup.main(["restore", "1"]) == 1 and env.db.execute(count)[0][0] == 0
    assert backup.main(["restore", "9", "--yes"]) == 1
    monkeypatch.setattr("builtins.input", lambda prompt: "y")
    env.now = at(2026, 12, 25, 18, 0)
    assert backup.main(["restore", "1"]) == 0 and env.db.execute(count)[0][0] == 2
    assert backup.main(["list"]) == 0
    text = capsys.readouterr().out
    assert "没有恢复，数据没有动过" in text and "恢复好了" in text and "恢复之前自动另存的" in text


# =============================== 任务记录 ===============================
def _job(name: str) -> dict:
    return next(j for j in joblog.latest() if j["name"] == name)


def test_job_result_is_always_recorded(env):
    """旧代码里任务失败只写日志文件，用户不知道收盘行情有没有抓成。"""
    assert _job("backup")["ok"] is None and _job("backup")["message"] == "还没有运行过"
    joblog.run("backup", "备份", lambda: "做好了")
    assert _job("backup")["ok"] is True and _job("backup")["message"] == "做好了" and joblog.last_ok("backup") == env.now

    def boom():
        raise RuntimeError("测试：磁盘满了")
    assert joblog.run("backup", "备份", boom) == {"ok": False, "message": "测试：磁盘满了"}      # 异常不外抛
    assert _job("backup")["ok"] is False and "磁盘满了" in _job("backup")["message"]
    joblog.run("backup", "备份", lambda: {"skipped": "没有数据"})
    assert _job("backup")["ok"] is True and "没有数据" in _job("backup")["message"]
    joblog.run("backup", "备份", lambda: {"ok": False, "message": "只成了一半"})
    assert _job("backup")["ok"] is False


def test_interrupted_job_is_marked(env):
    joblog._start("universe")
    assert _job("universe")["message"] == "正在运行"
    assert joblog.mark_interrupted() == 1
    assert _job("universe")["ok"] is False and "没有做完" in _job("universe")["message"]


def test_job_log_keeps_rare_jobs(env, monkeypatch):
    monkeypatch.setattr(joblog, "KEEP_TOTAL", 10)
    joblog.run("purge", "清理", lambda: "一天一次")
    for i in range(30):
        env.now += timedelta(minutes=10)
        joblog.run("warm", "准备", lambda: "十分钟一次")
    n = dict(env.db.execute("SELECT name, count(*) FROM job_run GROUP BY name"))
    assert n == {"warm": 10, "purge": 1}


def test_job_runs_even_if_log_cannot_be_written(env, monkeypatch):
    def broken():
        raise duckdb.IOException("测试：写不进去")
    monkeypatch.setattr(joblog, "get_db", broken)
    assert joblog.run("warm", "准备", lambda: "照常运行") == "照常运行"


# =============================== 后台任务 ===============================
def _job_of(fn, minutes=10, **kw) -> monitor.Job:
    return monitor.Job("t", monitor.IntervalTrigger(minutes=minutes, timezone=CN_TZ), fn, **kw)


def test_job_missed_during_sleep_runs_once_after_wake(env):
    """电脑合盖 3 小时。旧代码用默认设置，迟到超过 1 秒的任务直接作废，那天就没有收盘行情。"""
    env.now = datetime.now(CN_TZ) - timedelta(hours=3)
    ran = []
    sch = monitor.build_scheduler([_job_of(lambda: ran.append(1), first_s=0)])      # 该运行的时间是 3 小时前
    sch.start()
    try:
        assert wait_until(lambda: ran)
        clock.sleep(0.3)
        assert len(ran) == 1                             # 错过 18 次，只补一次
        assert sch.get_job("t").next_run_time > datetime.now(CN_TZ)
    finally:
        sch.shutdown(wait=True)


def test_every_job_tolerates_sleep_and_uses_beijing_time(env):
    sch = monitor.build_scheduler()
    sch.start(paused=True)
    try:
        jobs = {j.id: j for j in sch.get_jobs()}
        assert set(jobs) == set(joblog.LABELS)
        for j in jobs.values():
            assert j.misfire_grace_time is None and j.coalesce and j.max_instances == 1
            assert j.next_run_time.utcoffset() == timedelta(hours=8)
        assert jobs["monitor"].executor == "alerts"      # 提醒不能被耗时的下载堵住
    finally:
        sch.shutdown(wait=False)


def test_missed_daily_job_is_caught_up_on_start(env):
    job = next(j for j in monitor._jobs() if j.id == "universe")         # 工作日 15:42
    now = at(2026, 12, 26, 10, 0)                                        # 周六早上开机
    assert monitor._missed(job, now)
    env.now = at(2026, 12, 24, 15, 42)
    joblog.run("universe", "", lambda: "周四跑过")
    assert monitor._missed(job, now)                                     # 周五的没跑
    env.now = at(2026, 12, 25, 18, 0)
    joblog.run("universe", "", lambda: "周五晚了一点跑的")
    assert not monitor._missed(job, now)


def test_job_with_nothing_to_do_leaves_no_record(env):
    monitor._runner(_job_of(lambda: "不该运行", when=lambda: False))()
    assert env.db.execute("SELECT count(*) FROM job_run")[0][0] == 0

    def broken():
        raise RuntimeError("测试：检查出错")
    monitor._runner(_job_of(lambda: "照常运行", when=broken))()
    assert env.db.execute("SELECT ok FROM job_run") == [(True,)]


def test_outcomes_are_retried_until_daily_bars_are_final(env):
    """当天日线傍晚才更新：15:55 跑过一次不算核对完，18:00 以后成功跑过才算。"""
    cal = env.cal
    entry = cal.recent(5, FRIDAY)[0]                                     # 到周五收盘正好满 5 个交易日
    env.now = datetime.combine(cal.prev_trading_day(entry), datetime.min.time(), tzinfo=CN_TZ) + timedelta(hours=18)
    assert predlog.record("600000", _pred(str(cal.prev_trading_day(entry))))["entry_date"] == entry

    def due(h, m, day=25):
        return monitor._outcomes_due(at(2026, 12, day, h, m), cal)

    def ran(h, m):
        env.now = at(2026, 12, 25, h, m)
        joblog.run("predictions", "", lambda: "成功")
    assert not due(14, 55)                                               # 还没收盘，没到期
    assert due(15, 55)
    ran(15, 55)
    assert due(16, 55) and due(17, 55)
    ran(17, 55)
    assert due(18, 55)
    ran(18, 55)
    assert not due(19, 55) and not due(8, 55, day=26)


def test_alert_says_when_bar_is_not_closed(env, monkeypatch):
    """盘中用没走完的 K 线算出来的信号，收盘后可能就不成立了，提醒里必须写明。"""
    n = 60
    close = [10 + 0.1 * i for i in range(n)]
    bars = pl.DataFrame({"date": env.cal.days[:n], **{c: close for c in ("open", "high", "low", "close")}, "volume": [1e6] * n,
                         "amount": [1e7] * n, "turnover": [1.0] * n, "partial": [False] * (n - 1) + [True]})
    monkeypatch.setattr(provider, "get_kline", lambda *a, **k: (bars, None))
    quote(env)
    rule = {"symbol": "600000", "kind": "rsi14", "op": ">=", "value": 50}
    assert monitor.INTRADAY in monitor._check_rule(rule, env.quotes["600000"])
    bars = bars.with_columns(pl.lit(False).alias("partial"))
    assert monitor.INTRADAY not in monitor._check_rule(rule, env.quotes["600000"])


def test_manual_and_scheduled_checks_do_not_overlap(env, monkeypatch):
    """旧代码里定时检查和页面上的“立即检查”会同时跑，同一条提醒发两遍。"""
    env.db.execute("INSERT INTO alert_rule (symbol, name, kind, op, value, enabled, cooldown_minutes) VALUES ('600000', '测试', 'price', '>=', 9, true, 60)")
    quote(env)
    sent = []

    def broadcast(title, text):
        clock.sleep(0.1)
        sent.append(title)
        return []
    monkeypatch.setattr(monitor.notify, "broadcast", broadcast)
    threads = [threading.Thread(target=monitor.run_once, kwargs={"force": True}) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert len(sent) == 1


def test_schedule_times_are_after_data_is_ready(env):
    """收盘价 15:05 才稳定，热搜榜 15 点那一档 16:00 才定，备份每天一次。"""
    def next_after(job_id, t):
        return next(j for j in monitor._jobs() if j.id == job_id).trigger.get_next_fire_time(None, t)
    assert next_after("close_snapshot", at(2026, 12, 25, 15, 0)) == at(2026, 12, 25, 15, 6)
    assert next_after("hot_daily", at(2026, 12, 25, 15, 0)) >= at(2026, 12, 25, 16, 0)
    assert next_after("backup", at(2026, 12, 26, 0, 0)) == at(2026, 12, 26, 16, 20)


def test_backup_from_newer_version_says_so(env):
    """更新版本做的备份要提示先更新平台，不能说成“文件损坏”。"""
    _fill_db(env)
    src, p = backup.BACKUP_DIR / backup.run()["file"], env.tmp / "new.zip"
    with zipfile.ZipFile(src) as a, zipfile.ZipFile(p, "w") as b:
        for n in a.namelist():
            raw = a.read(n)
            b.writestr(n, json.dumps({**json.loads(raw), "format": backup.FORMAT + 1}) if n == "manifest.json" else raw)
    with pytest.raises(ValueError, match="请先更新平台"):
        backup.restore(p, env.db)
