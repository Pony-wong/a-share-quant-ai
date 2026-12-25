"""首页接口：文案说对日子、数字加得起来、热搜假榜不入库、成绩单和手算一致、某个数据源挂掉时页面照常打开。

全部离线：不联网、不起后台线程，时间也是写死的，任何一天运行结果都一样。
"""
import itertools
import sys
import time
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import polars as pl
import pytest
from fastapi.testclient import TestClient

from app.api import home
from app.config import CN_TZ
from app.data import cache, provider
from app.data.calendar import OFFICIAL_CLOSURES, TradingCalendar, days_from_closures
from app.db import get_db
from app.services import hot, settings

CAL = TradingCalendar([date(2026, 11, 2) + timedelta(days=i) for i in range(60) if (date(2026, 11, 2) + timedelta(days=i)).weekday() < 5]
                      + days_from_closures(2027, OFFICIAL_CLOSURES[2027]))
KEYS = ("spot", "hot:list", "indices", "hot:nodata", "hot:placeholder", "index:sh000300")


def d(day: int) -> date:
    return date(2026, 12, day)


def at(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=CN_TZ)


def _clean():
    db = get_db()
    db.execute(f"DELETE FROM blob_cache WHERE key IN ({','.join('?' * len(KEYS))}) OR key LIKE 'pool:%'", list(KEYS))
    for sql in ("DELETE FROM hot_daily", "DELETE FROM app_setting", "DELETE FROM kline WHERE symbol LIKE '99%' OR symbol = '301999'",
                "DELETE FROM fetch_log WHERE key LIKE 'daily:99%' OR key LIKE 'daily:301999%' OR key LIKE 'daily:6011%' OR key LIKE 'daily:6012%' OR key = 'hot:daily'", "DELETE FROM watchlist WHERE symbol = '600002'"):
        db.execute(sql)


@pytest.fixture
def web(monkeypatch):
    """离线环境：固定日历、固定时间、后台更新只记录不执行。"""
    _clean()
    started = []
    monkeypatch.setattr(provider, "get_calendar", lambda: (CAL, provider.Meta("测试日历", "", extra={"official_years": [2027], "approx_years": []})))
    monkeypatch.setattr(provider, "refresh_in_background", lambda key, fn: started.append(key) or True)
    monkeypatch.setattr(hot, "_last_run", {"at": None, "progress": 0})
    monkeypatch.setattr(hot, "PAUSE_S", 0)

    class Web:
        client = TestClient(__import__("app.main", fromlist=["app"]).app)
        background = started

        @staticmethod
        def now(text: str):
            for m in (home, hot, cache):
                monkeypatch.setattr(m, "now_cn", lambda: at(text))

        def home(self) -> dict:
            r = self.client.get("/api/home")
            assert r.status_code == 200, r.text
            return r.json()["data"]
    w = Web()
    w.now("2026-12-25T16:00")
    yield w
    _clean()


def snapshot(up=100, down=300, flat=20, halted=5, day="2026-12-25", extra: list[dict] = ()) -> pl.DataFrame:
    """合成的全市场快照：涨的都是 +1%，跌的都是 −2%。"""
    rows = []
    for i, pct in enumerate([1.0] * up + [-2.0] * down + [0.0] * flat + [None] * halted):
        rows.append({"symbol": f"{600000 + i}", "name": f"测试{i}", "price": round(10 * (1 + (pct or 0) / 100), 2), "pct_chg": pct or 0.0,
                     "change": (pct or 0) / 10, "volume": 0.0 if pct is None else 1e6, "amount": 0.0 if pct is None else 1e7,
                     "limit_up": 11.0, "limit_down": 9.0})
    over = {r["symbol"]: r for r in extra}
    rows = [{**r, **over.pop(r["symbol"], {})} for r in rows] + list(over.values())
    df = pl.DataFrame(rows, infer_schema_length=None)
    return provider._to_spot_schema(df).with_columns(pl.lit(day).alias("quote_date"))


def put_spot(df: pl.DataFrame, when: str):
    cache.put_frame("spot", df, "测试行情", at=at(when))


def put_hot(symbols: list[tuple[str, str]], when: str):
    df = pl.DataFrame([{"rank": str(i), "symbol": s, "name": n, "pct_chg": "", "heat": 1} for i, (s, n) in enumerate(symbols, 1)], schema=provider.HOT_SCHEMA)
    cache.put_frame("hot:list", df, "测试热搜", at=at(when))


def put_indices(when: str):
    cache.put_frame("indices", pl.DataFrame({"symbol": ["sh000001"], "name": ["上证指数"], "price": [3000.0], "pct_chg": [0.5]}), "测试行情", at=at(when))


# ---------------------------------------------------------------------------
# 数字
# ---------------------------------------------------------------------------
def test_out_of_ten_always_adds_up_to_ten():
    for counts in itertools.product((0, 1, 7, 45, 450, 735, 4787), repeat=3):
        got = home.out_of_ten(*counts)
        if not sum(counts):
            assert got == [0, 0, 0]
            continue
        assert sum(got) == 10 and min(got) >= 0, (counts, got)
        assert all(abs(g - c * 10 / sum(counts)) < 1 for g, c in zip(got, counts)), (counts, got)
    assert home.out_of_ten(45, 45, 10) in ([5, 4, 1], [4, 5, 1])       # 各自四舍五入会得到 5 + 5 + 1 = 11
    assert home.out_of_ten(735, 4787, 55) == [1, 9, 0]                 # 2026-12-25 收盘的真实数字


def test_market_numbers_match_the_snapshot(web):
    put_spot(snapshot(extra=[{"symbol": "600000", "price": 11.0, "pct_chg": 10.0}, {"symbol": "600100", "price": 9.0, "pct_chg": -10.0}]), "2026-12-25T15:40")
    m = web.home()["market"]
    assert (m["up"], m["down"], m["flat"], m["suspended"], m["total"]) == (100, 300, 20, 5, 425)
    assert (m["up10"], m["down10"], m["tone"]) == (2, 7, "down")       # 2.38 / 7.14 / 0.48 → 余下的 1 只给小数部分最大的“平”
    assert (m["limit_up"], m["limit_down"], m["median_pct"]) == (1, 1, -2.0)
    assert m["amount"] == pytest.approx(420 * 1e7)
    assert "大约 2 只涨、7 只跌" in m["text"] and "跌了 2.0%" in m["text"] and "涨停 1 只、跌停 1 只" in m["text"]


def test_limit_counts_are_unknown_when_the_source_has_no_limit_prices(web):
    put_spot(snapshot().with_columns(pl.lit(None, pl.Float64).alias("limit_up"), pl.lit(None, pl.Float64).alias("limit_down")), "2026-12-25T15:40")
    m = web.home()["market"]
    assert m["limit_up"] is None and m["limit_down"] is None and "涨停" not in m["text"]


# ---------------------------------------------------------------------------
# 说法：盘前、盘中、收盘、周末、长假
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("now, fetched, state, title, says, next_label", [
    ("2026-12-25T10:30", "2026-12-25T10:29", "交易中", "今天到现在，跌的比涨的多", "这是今天 10:29 的行情，价格还在变。", None),
    ("2026-12-25T12:10", "2026-12-25T11:40", "午间休市", "今天到现在，跌的比涨的多", "下午 1 点继续交易", "今天 13:00 继续交易"),
    ("2026-12-25T15:02", "2026-12-25T14:50", "已收盘", "今天跌的比涨的多", "这是今天 14:50 的行情，收盘价还没最后确定", "下周一 9:30 开盘"),
    ("2026-12-25T16:00", "2026-12-25T15:40", "已收盘", "今天跌的比涨的多", "这是今天收盘时的行情。", "下周一 9:30 开盘"),
    ("2026-12-26T11:00", "2026-12-25T15:40", "休市", "昨天跌的比涨的多", "这是 12 月 25 日（周五）收盘时的行情，今天休市。", "下周一 9:30 开盘"),
    ("2026-12-27T20:00", "2026-12-25T15:40", "休市", "周五跌的比涨的多", "这是 12 月 25 日（周五）收盘时的行情，今天休市。", "明天 9:30 开盘"),
    ("2026-12-28T08:00", "2026-12-25T15:40", "盘前", "上周五跌的比涨的多", "这是 12 月 25 日（周五）收盘时的行情，今天还没开盘。", "今天 9:30 开盘"),
])
def test_wording_matches_the_moment(web, now, fetched, state, title, says, next_label):
    web.now(now)
    put_spot(snapshot(), fetched)
    put_hot([("600000", "测试0")], fetched)
    put_indices(fetched)
    h = web.home()
    s, m = h["session"], h["market"]
    assert (s["state"], s["next_label"]) == (state, next_label)
    assert s["date"] == "2026-12-25" and s["label"] == "12 月 25 日 周五"
    assert m["title"] == title and says in m["text"]
    if now[:10] != "2026-12-25":
        assert "今天" not in m["title"]                                # 周末和盘前显示的是上一个交易日，不能说成今天
    assert s["settled"] is (fetched >= "2026-12-25T15:05") and h["errors"] == []


def test_old_snapshot_says_when_it_is_from(web):
    web.now("2026-12-28T10:00")
    put_spot(snapshot(), "2026-12-25T14:50")
    h = web.home()
    assert h["refreshing"] is True and "spot" in web.background
    assert "这是 12 月 25 日（周五）14:50 的行情，正在更新成最新的。" in h["market"]["text"]
    assert h["session"]["date"] == "2026-12-25" and h["session"]["settled"] is False and "今天" not in h["market"]["title"]


def test_next_open_skips_holidays():
    assert home.next_open(CAL, at("2026-12-31T16:00")) == (at("2027-01-04T09:30"), "下周一 9:30 开盘")
    assert home.next_open(CAL, at("2027-02-04T16:00")) == (at("2027-02-15T09:30"), "2 月 15 日 周一 9:30 开盘")     # 春节
    assert home.next_open(CAL, at("2026-12-22T16:00")) == (at("2026-12-23T09:30"), "明天 9:30 开盘")
    assert home.past_day(date(2027, 2, 4), date(2027, 2, 14)) == "上周四" and home.past_day(date(2027, 2, 4), date(2027, 2, 15)) == "2 月 4 日"


def test_titles_cover_every_direction():
    def title(up, down, flat=0, live=False):
        return home.market_card(snapshot(up, down, flat, 0), d(25), at("2026-12-25T16:00"), live, "")["title"]
    assert title(90, 10) == "今天大部分股票都涨了" and title(60, 40) == "今天涨的比跌的多"
    assert title(10, 90) == "今天大部分股票都跌了" and title(10, 90, live=True) == "今天到现在，大部分股票在跌"
    assert title(50, 50) == "今天涨的和跌的差不多"
    before_open = snapshot().with_columns(pl.lit(0.0).alias("volume"))
    assert home.market_card(before_open, d(25), at("2026-12-25T09:20"), False, "") is None      # 开盘前全是 0，不能当成“都停牌”


# ---------------------------------------------------------------------------
# 热搜解读
# ---------------------------------------------------------------------------
def test_hot_rows_are_joined_with_real_quotes(web):
    put_spot(snapshot(extra=[
        {"symbol": "600000", "name": "测  试Ａ", "price": 11.0, "pct_chg": 10.0},
        {"symbol": "600001", "price": 9.0, "pct_chg": -10.0},
        {"symbol": "688001", "name": "测试科创", "price": 20.0, "pct_chg": 1.0, "volume": 1e6, "amount": 1e7, "limit_up": 24.0, "limit_down": 16.0},
        {"symbol": "688002", "name": "N测试", "price": 50.0, "pct_chg": 150.0, "volume": 1e6, "amount": 1e7, "limit_up": -1.0, "limit_down": -1.0},
    ]), "2026-12-25T15:40")
    cache.put_frame("pool:zt:2026-12-25", pl.DataFrame({"代码": ["600000"], "连板数": [3], "所属行业": ["测试行业"]}), "东方财富", at=at("2026-12-25T15:40"))
    get_db().execute("INSERT INTO watchlist (symbol, name) VALUES ('600002', '测试2')")
    put_hot([("", "测 试A"), ("600001", "测试1"), ("688001", "测试科创"), ("688002", "N测试"), ("600420", "测试420"), ("600002", "测试2"),
             ("600001", "测试1"), ("123456", "不存在")], "2026-12-25T15:50")
    h = web.home()
    rows = {r["symbol"]: r for r in h["hot"]["rows"]}
    assert [r["rank"] for r in h["hot"]["rows"]] == [1, 2, 3, 4, 5, 6] and h["hot"]["source"] == "测试热搜"     # 去掉重复的和查不到行情的
    assert rows["600000"]["name"] == "测试A" and rows["600000"]["tag"] == "涨停" and "连续 3 天涨停" in rows["600000"]["why"]
    assert [rows[s]["tag"] for s in ("600001", "688002", "600420", "600002")] == ["跌停", "新股", "停牌", None]
    assert rows["688001"]["lot_cost"] == 4000 and rows["600000"]["lot_cost"] == 1100                 # 科创板一手 200 股
    assert rows["600000"]["can_buy"] is True and rows["688001"]["can_buy"] is False and rows["688001"]["buy_note"]
    assert rows["600002"]["followed"] is True and rows["600000"]["followed"] is False
    settings.update({"boards": ["主板", "科创板"]})
    assert {r["symbol"]: r["can_buy"] for r in web.home()["hot"]["rows"]}["688001"] is True


# ---------------------------------------------------------------------------
# 数据源出问题、第一次打开
# ---------------------------------------------------------------------------
def test_first_visit_never_waits(web, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("首页不应该直接联网")
    for fn in ("_fetch_spot", "_fetch_hot", "_tx_quotes"):
        monkeypatch.setattr(provider, fn, boom)
    h = web.home()
    assert h["market"] is None and h["indices"] == [] and h["hot"]["rows"] == []
    assert h["refreshing"] is True and set(web.background) == {"spot", "hot:list", "indices"}
    assert "还没有全市场行情，正在下载，通常十几秒就好" in h["errors"]              # 第一次打开要说清楚在等什么，不能说成“取不到”
    assert h["session"]["date"] == "2026-12-25" and h["session"]["settled"] is True


def test_one_broken_source_does_not_break_the_page(web, monkeypatch):
    put_spot(snapshot(), "2026-12-25T15:40")
    put_hot([("600000", "测试0")], "2026-12-25T15:50")
    put_indices("2026-12-25T15:40")

    def down(*a, **k):
        raise provider.DataUnavailable("对方服务器没有响应")
    with monkeypatch.context() as m:
        m.setattr(provider, "get_hot_list", down)
        h = web.home()
        assert h["market"]["up"] == 100 and h["indices"][0]["price"] == 3000.0 and h["hot"]["rows"] == []
        assert h["errors"] == ["热搜榜暂时拿不到：对方服务器没有响应"]
    with monkeypatch.context() as m:
        m.setattr(provider, "get_index_quotes", lambda **k: 1 / 0)              # 程序错误也只影响这一块，细节写日志、不给用户看
        h = web.home()
        assert h["indices"] == [] and len(h["hot"]["rows"]) == 1 and h["errors"] == ["大盘指数暂时显示不了，稍后再试"]
    with monkeypatch.context() as m:
        m.setattr(provider, "get_spot", down)
        h = web.home()
        assert h["market"] is None and h["hot"]["rows"] == [] and len(h["indices"]) == 1 and len(h["errors"]) == 1
    with monkeypatch.context() as m:                                             # 旧行情更新失败：照常显示，但说明是什么时候的
        m.setattr(provider, "refresh_in_background", lambda key, fn: False)
        web.now("2026-12-28T10:00")
        h = web.home()
        assert h["market"]["up"] == 100 and h["refreshing"] is False and "最新的暂时拿不到" in h["market"]["text"]
        assert "全市场行情暂时更新不了，显示的是 12 月 25 日 15:40 的数据" in h["errors"]


def test_home_is_fast_when_cached(web):
    put_spot(snapshot(1500, 3500, 500, 85), "2026-12-25T15:40")                  # 和真实全市场一样多
    put_hot([(f"{600000 + i}", f"测试{i}") for i in range(30)], "2026-12-25T15:50")
    cost = []
    for _ in range(5):
        t = time.perf_counter()
        assert len(web.home()["hot"]["rows"]) == 10
        cost.append(time.perf_counter() - t)
    assert min(cost) < 0.3, cost


# ---------------------------------------------------------------------------
# 热搜成绩单
# ---------------------------------------------------------------------------
FAKE = [{"symbol": f"99000{i}", "name": f"假榜{i}", "exchange": "SH", "pct_chg": "1", "heat": 100 + i} for i in range(10)]


def test_placeholder_lists_are_never_recorded(web, monkeypatch):
    web.now("2026-12-25T19:00")
    asked, bars = [], []

    def raw(day, hour, n=30):
        if day.year == 2020:                                                     # 对照样本：不可能有数据的日期
            return FAKE
        asked.append((day, hour))
        if day == d(23):
            raise provider.DataUnavailable("连接被断开")
        return FAKE if day in (d(10), d(14)) else [{**r, "symbol": f"601{day.day * 10 + i}", "name": f"真榜{i}", "heat": 7} for i, r in enumerate(FAKE)]

    def get_bars(code):
        bars.append(code)
        if code.endswith("3"):                                                   # 每天的第 4 名都下载失败
            raise provider.DataUnavailable("这只取不到")
        cache.log_fetch(f"daily:{code}:hfq", "新浪财经", 1)
        return None, provider.Meta("测试", "")
    monkeypatch.setattr(provider, "_baidu_hot_raw", raw)
    monkeypatch.setattr(provider, "get_daily_bars", get_bars)
    monkeypatch.setattr(provider, "get_index_daily", lambda s: (None, None))
    first = hot.daily_update()
    saved = {r[0]: r[1] for r in get_db().execute("SELECT date, count(*) FROM hot_daily GROUP BY date")}
    assert set(saved.values()) == {10} and len(saved) == 9                   # 12 天里 2 天是假榜、1 天断线
    assert d(10) not in saved and d(14) not in saved and d(23) not in saved
    assert not get_db().execute("SELECT 1 FROM hot_daily WHERE name LIKE '假榜%'")
    assert first["no_data"] == ["2026-12-10", "2026-12-14"] and {h for _, h in asked} == {15}
    assert len(bars) == hot.MAX_BARS_PER_RUN == 40 and first["prepared"] == 36                      # 40 只里失败 4 只，其余照常
    assert first["left"] == 80 - 36 and len(first["failed"]) == 5                                    # 8 天有结果可算（24 日的还没到卖出日）；另有 23 日的榜单

    asked.clear(), bars.clear()
    second = hot.daily_update()
    assert [x for x, _ in asked] == [d(23)]                                  # 已有的和确认没有的日期都不再请求
    assert len(bars) == len(set(bars)) == 40 and second["prepared"] == 32     # 上次失败的 4 只重试 + 新的 36 只（又有 4 只失败），已准备好的不重复下载
    assert first["ok"] is True and "5 项没成功" in first["message"]


def test_todays_list_waits_until_it_is_final(web):
    web.now("2026-12-25T15:40")
    assert d(25) not in hot._missing_days(CAL, at("2026-12-25T15:40")) and d(24) in hot._missing_days(CAL, at("2026-12-25T15:40"))
    assert d(25) in hot._missing_days(CAL, at("2026-12-25T16:00"))
    assert max(hot._missing_days(CAL, at("2026-12-27T12:00"))) == d(25)


def put_list(day: int, symbols: list[tuple[str, str]]):
    for i, (s, n) in enumerate(symbols, 1):
        get_db().execute("INSERT INTO hot_daily VALUES (?, ?, ?, ?, '测试')", [d(day), i, s, n])


def put_bars(symbol: str, rows: list[tuple[int, float, float]], factor=lambda day: 1.0, fetched="2026-12-25T18:30", source="新浪财经"):
    """rows：(12 月几日, 不复权开盘, 不复权收盘)"""
    base = {"volume": 1e6, "amount": 1e7, "turnover": 1.0}
    for adjust, k in (("none", lambda day: 1.0), ("hfq", factor)):
        cache.upsert_kline(symbol, adjust, pl.DataFrame([
            {"date": d(x), "open": o * k(x), "close": c * k(x), "high": max(o, c) * k(x), "low": min(o, c) * k(x), **base} for x, o, c in rows]))
    get_db().execute("INSERT OR REPLACE INTO fetch_log VALUES (?, ?, ?, 1)", [f"daily:{symbol}:hfq", source, at(fetched)])


def test_scorecard_matches_hand_calculation(web):
    web.now("2026-12-25T19:00")
    A, B, C, E, F, G, H = (("990001", "甲"), ("990002", "乙"), ("990003", "丙"), ("301999", "丁"), ("990005", "戊"), ("990006", "己"), ("990007", "庚"))
    put_list(21, [A, B, C, E, F, G])
    put_list(22, [A, H])
    put_list(24, [A, B, F])
    put_bars(A[0], [(21, 9.90, 10.00), (22, 10.20, 10.50), (23, 10.80, 10.71), (24, 10.70, 10.26), (25, 10.30, 10.50)])
    put_bars(B[0], [(21, 20.0, 20.00), (22, 20.00, 20.00), (23, 10.00, 10.10), (24, 10.10, 10.00), (25, 10.00, 9.80)],
             factor=lambda day: 2.0 if day >= 23 else 1.0)                        # 23 日 10 送 10，价格除以 2，实际没有跌
    put_bars(C[0], [(21, 5.00, 5.00), (22, 5.50, 5.50), (23, 5.60, 5.80), (24, 5.8, 5.8), (25, 5.8, 5.8)])     # 22 日开盘就涨停，买不进
    put_bars(E[0], [(21, 10.00, 10.00), (22, 11.00, 11.00), (23, 10.50, 9.90), (24, 9.9, 9.9), (25, 9.9, 9.9)])  # 创业板涨 10% 不是涨停
    put_bars(F[0], [(21, 8.00, 8.00), (23, 8.00, 8.00), (24, 8.0, 8.0)])          # 22 日、25 日停牌
    put_bars(H[0], [(21, 10.0, 10.0), (22, 10.0, 10.0), (23, 10.00, 10.00), (24, 9.50, 9.00), (25, 9.0, 9.0)])  # 24 日收盘跌停
    bench = pl.DataFrame({"date": [d(22), d(23), d(24)], "open": [100.0, 100.0, 100.0], "close": [100.0, 101.0, 98.0]})
    cache.put_frame("index:sh000300", bench, "测试")

    data = web.client.get("/api/hot/report").json()["data"]
    f = data["follow"]
    # 手算：21 日榜 → 22 日开盘买、23 日收盘卖：甲 10.71/10.20 = +5%；乙 (10.10×2)/20.00 = +1%；丁 9.90/11.00 = −10%
    #       22 日榜 → 23 日开盘买、24 日收盘卖：甲 10.26/10.80 = −5%；庚 9.00/10.00 = −10%
    assert (f["days"], f["n"], f["win"], f["lose"]) == (2, 5, 2, 3)
    assert f["avg"] == pytest.approx((0.05 + 0.01 - 0.10 - 0.05 - 0.10) / 5)
    assert [(x["date"], x["n"], x["win"]) for x in f["by_day"]] == [("2026-12-21", 3, 2), ("2026-12-22", 2, 0)]
    assert [x["avg"] for x in f["by_day"]] == pytest.approx([(0.05 + 0.01 - 0.10) / 3, -0.075])
    assert f["skipped"] == {"limit_up": 1, "halted": 1, "no_bars": 1} and f["limit_down_exit"] == 1
    for words in ("1 次开盘就涨停买不进", "1 次停牌没有交易", "1 次历史价格还没拿到", "没有扣佣金和印花税", "1 次卖出那天收盘跌停"):
        assert words in f["rule"]
    assert f["bench_avg"] == pytest.approx((3 * 0.01 + 2 * -0.02) / 5)           # 每一次都和同一段时间的沪深300 比
    assert f["enough"] is False and "样本太少" in f["text"] and "5 次里有 2 次赚、3 次没赚到，平均亏 3.8%" in f["text"]

    # 24 日上榜 → 25 日：没有当天收盘快照时用日线算
    a, b = (10.50 / 10.26 - 1) * 100, (9.80 / 10.00 - 1) * 100
    t = data["latest"]
    assert (t["list_date"], t["result_date"], t["n"], t["up"], t["down"], t["flat"]) == ("2026-12-24", "2026-12-25", 2, 1, 1, 0)
    assert [r["pct_chg"] for r in t["rows"]] == [round(a, 2), round(b, 2), None]
    assert t["avg"] == pytest.approx((round(a, 2) + round(b, 2)) / 2 / 100)


def test_rounding_of_adjusted_prices_is_not_mistaken_for_a_dividend():
    """后复权价只保留两位小数。2026-12-18 金科股份 0.46 元买、0.41 元卖，用后复权价直接相除会得到 −10.82%，真实是 −10.87%。"""
    a, b = {"c": 0.41, "hc": round(0.41 * 5.137, 2)}, {"c": 0.45, "hc": round(0.45 * 5.137, 2)}
    assert (b["hc"] / b["c"]) / (a["hc"] / a["c"]) != 1 and hot._factor_jump(a, b) == 1.0
    assert hot._factor_jump({"c": 20.0, "hc": 100.0}, {"c": 19.6, "hc": 99.8}) == pytest.approx(99.8 / 19.6 / 5)      # 真分红（约 1.8%）要算进去


def test_latest_uses_the_closing_snapshot_when_it_is_the_same_day(web):
    put_list(24, [("600000", "测试0"), ("600100", "测试100"), ("600420", "测试420")])
    put_spot(snapshot(), "2026-12-25T15:40")
    t = web.client.get("/api/hot/report").json()["data"]["latest"]
    assert [r["pct_chg"] for r in t["rows"]] == [1.0, -2.0, None] and (t["n"], t["avg"]) == (2, -0.005)       # 600420 停牌
    put_spot(snapshot(), "2026-12-25T14:50")                                     # 盘中的价格还会变，不能拿来算结果
    assert web.client.get("/api/hot/report").json()["data"]["latest"] is None


def test_scorecard_waits_for_prices_and_admits_enough_samples(web):
    web.now("2026-12-25T19:00")
    days = CAL.recent(14, d(25))
    names = [(f"99010{i}", f"票{i}") for i in range(5)]
    for x in days[:12]:
        for i, (s, n) in enumerate(names, 1):
            get_db().execute("INSERT INTO hot_daily VALUES (?, ?, ?, ?, '测试')", [x, i, s, n])
    r = web.client.get("/api/hot/report").json()
    assert r["data"]["follow"] is None and r["meta"]["extra"]["refreshing"] is True and "hot:daily" in web.background     # 价格没下载好，不拿一小部分充数
    for s, _ in names:
        put_bars(s, [(x.day, 10.0, 10.1) for x in days])
    f = web.client.get("/api/hot/report").json()["data"]["follow"]
    assert (f["days"], f["n"], f["win"], f["enough"]) == (12, 60, 60, True) and f["avg"] == pytest.approx(0.01)
    assert "样本太少" not in f["text"] and "不代表以后" in f["text"]


def test_evening_before_the_source_has_todays_bar(web, monkeypatch):
    """收盘后几个小时内数据源可能还没有当天的日线：不能当成停牌，也不要一只只白跑。"""
    names = [(f"99020{i}", f"票{i}") for i in range(8)]
    put_list(22, names[:2])
    put_list(23, names)                                                          # 24 日买、25 日卖，正好差今天的日线
    for s, _ in names[:7]:
        put_bars(s, [(x, 10.0, 10.0) for x in (21, 22, 23, 24)], fetched="2026-12-24T19:00")     # 第 8 只从来没下载过
    asked = []

    def get_bars(code):
        asked.append(code)
        cache.log_fetch(f"daily:{code}:hfq", "新浪财经", 0)
        return None, provider.Meta("新浪财经", "")
    monkeypatch.setattr(provider, "get_daily_bars", get_bars)
    monkeypatch.setattr(provider, "get_index_daily", lambda s: (None, None))
    monkeypatch.setattr(provider, "baidu_hot", lambda day, hour: [])
    web.now("2026-12-25T16:30")
    r = hot.daily_update()
    assert asked == [names[0][0], names[1][0], names[2][0], names[7][0]] and r["prepared"] == 0 and r["left"] == 8       # 试了 3 只就停，但缺历史的照常下载
    assert "数据源还没更新最新一天的" in r["message"] and hot.needs_update() is False                                      # 半小时内不再自动去试
    f = hot.report()["follow"]
    assert [x["date"] for x in f["by_day"]] == ["2026-12-22"] and f["skipped"] == {"limit_up": 0, "halted": 0, "no_bars": 0}
    web.now("2026-12-25T19:00")                                                  # 傍晚以后再下载，仍没有当天的数据才算停牌
    for s, _ in names[1:]:
        put_bars(s, [(x, 10.0, 10.0) for x in (21, 22, 23, 24, 25)], fetched="2026-12-25T18:30")
    put_bars(names[0][0], [(x, 10.0, 10.0) for x in (21, 22, 23, 24)], fetched="2026-12-25T18:30")
    assert hot.report()["follow"]["skipped"]["halted"] == 1 and not hot._bars_needed(CAL, at("2026-12-25T19:00"))


def test_prices_from_unreliable_adjustment_are_not_used(web):
    web.now("2026-12-25T19:00")
    put_list(22, [("990301", "甲"), ("990302", "乙"), ("990303", "丙"), ("990304", "丁"), ("990305", "戊")])
    for i in range(1, 6):
        put_bars(f"99030{i}", [(x, 10.0, 10.0) for x in (21, 22, 23, 24)], source="腾讯财经" if i == 5 else "新浪财经")
    f = hot.report()["follow"]
    assert f["n"] == 4 and f["skipped"]["no_bars"] == 1 and list(hot._bars_needed(CAL, at("2026-12-25T19:00"))) == ["990305"]      # 换回可靠来源后再算


def test_report_without_any_history(web):
    r = web.client.get("/api/hot/report")
    assert r.status_code == 200 and r.json()["data"] == {"latest": None, "follow": None}


# ---------------------------------------------------------------------------
# 用户偏好、系统状态、输错代码
# ---------------------------------------------------------------------------
def test_settings_roundtrip_and_validation(web):
    c = web.client
    assert c.get("/api/settings").json()["data"] == {"budget": None, "boards": ["主板"], "onboarded": False}
    r = c.put("/api/settings", json={"budget": 5000, "boards": ["创业板", "主板", "主板"]})
    assert r.status_code == 200 and r.json()["data"] == {"budget": 5000.0, "boards": ["主板", "创业板"], "onboarded": False}
    assert c.put("/api/settings", json={"onboarded": True}).json()["data"] == {"budget": 5000.0, "boards": ["主板", "创业板"], "onboarded": True}
    for bad in ({"budget": 0}, {"budget": -1}, {"budget": 1e9 + 1}, {"budget": 10 ** 400}, {"budget": "5000"}, {"budget": True}, {"boards": []},
                {"boards": ["美股"]}, {"boards": "主板"}, {"boards": None}, {"onboarded": 1}, {"onboarded": None}, {"nickname": "x"}, {}, [], None):
        r = c.put("/api/settings", json=bad)
        assert r.status_code == 400 and r.json()["detail"], bad
    assert c.put("/api/settings", json={"budget": 8000, "boards": ["美股"]}).status_code == 400
    assert c.get("/api/settings").json()["data"]["budget"] == 5000.0             # 有一项不合法就整个不改
    assert c.put("/api/settings", json={"budget": None}).json()["data"]["budget"] is None
    assert c.put("/api/settings", json={"budget": 1}, headers={"origin": "http://evil.example.com"}).status_code == 403
    get_db().execute("INSERT OR REPLACE INTO app_setting VALUES ('boards', '[\"美股\"]', now())")
    assert settings.get()["boards"] == ["主板"]                                  # 存坏了的值用默认值，页面不会打不开


def test_bad_symbol_is_a_user_error(web, monkeypatch):
    monkeypatch.setattr(settings, "get", lambda: provider.normalize_symbol("茅台"))
    r = web.client.get("/api/settings")
    assert r.status_code == 400 and "6 位数字" in r.json()["detail"]


def test_system_page_shows_status_even_if_one_part_fails(web, monkeypatch):
    import app.services as pkg
    job = {"name": "hot", "label": "热搜成绩单", "ok": False, "started_at": "2026-12-25T16:10:00", "finished_at": "2026-12-25T16:12:00", "message": "接口没响应"}
    monkeypatch.setattr(pkg, "joblog", SimpleNamespace(latest=lambda: [job]), raising=False)
    monkeypatch.setattr(pkg, "backup", SimpleNamespace(status=lambda: {"last": None, "count": 0, "dir_label": "", "size": 0}), raising=False)
    r = web.client.get("/api/system").json()["data"]
    assert r["jobs"] == [job] and r["backup"]["count"] == 0 and r["errors"] == []
    assert r["calendar"] == {"until": "2027-12-31", "official_years": [2027], "approx_years": [], "note": ""}
    assert any(s["source"] == "腾讯财经" and s["available"] for s in r["sources"])

    monkeypatch.setattr(pkg, "joblog", SimpleNamespace(latest=lambda: 1 / 0), raising=False)     # 一块出错、另一块连文件都没有
    monkeypatch.delattr(pkg, "backup", raising=False)
    monkeypatch.setitem(sys.modules, "app.services.backup", None)
    r = web.client.get("/api/system")
    assert r.status_code == 200
    r = r.json()["data"]
    assert r["jobs"] == [] and r["backup"] is None and len(r["errors"]) == 2 and r["sources"] and r["calendar"]["until"] == "2027-12-31"


def test_glossary_endpoint(web):
    pytest.importorskip("app.education.glossary")
    g = web.client.get("/api/glossary").json()["data"]
    assert g["count"] == sum(len(x["terms"]) for x in g["groups"]) > 0
