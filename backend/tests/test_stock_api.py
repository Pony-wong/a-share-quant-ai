"""个股大白话、选股、我的股票：离线测试（报价全部打桩，不联网）。

涨跌停、停牌、新股的样本取自 2026-12-25 收盘的真实报价（腾讯财经；两只科创板的成交量按修正后的单位“股”记）；
价格走势用合成序列，只用来验证计算。
"""
import re
from datetime import date, datetime, timedelta

import polars as pl
import pytest

from app.api import finder, routes
from app.data import cache, fundamentals, provider
from app.data.calendar import TradingCalendar
from app.db import get_db
from app.quant import factors, plain, rules
from conftest import synthetic_bars, trading_days

DAY = date(2026, 12, 25)
NOW = datetime(2026, 12, 25, 16, 0, tzinfo=provider.CN_TZ)

# 真实样本：代码 → (名称, 现价, 昨收, 涨跌额, 涨跌幅, 成交量, 成交额, 换手率, 市盈率, 涨停价, 跌停价)
REAL = {
    "000623": ("吉林敖东", 17.18, 17.15, 0.03, 0.17, 4857500, 83780000, 0.41, 6.87, 18.87, 15.44),
    "920000": ("安徽凤凰", 8.99, 9.23, -0.24, -2.6, 307400, 2793200, 0.53, 15.03, 11.99, 6.47),
    "600182": ("S佳通", 9.94, 10.1, -0.16, -1.58, 895800, 8970000, 0.53, 21.36, 10.61, 9.6),
    "000158": ("常山北明", 16.59, 18.43, -1.84, -9.98, 292864000, 5048050000, 18.41, 778.62, 20.27, 16.59),
    "000656": ("金科股份", 0.41, 0.41, 0.0, 0.0, 0, 0, 0.0, 0.11, 0.45, 0.37),
    "688815": ("N羲禾", 263.5, 88.7, 174.8, 197.07, 19353991, 5501060000, 75.69, 72.51, -1.0, -1.0),
    "301639": ("C优邦科技", 58.05, 64.0, -5.95, -9.3, 12064500, 747110000, 53.02, 52.22, -1.0, -1.0),
    "603005": ("晶方科技", 19.46, 20.15, -0.69, -3.42, 17046400, 337160000, 2.62, 42.4, 22.17, 18.14),
    "688981": ("中芯国际", 115.5, 113.5, 2.0, 1.76, 34668432, 3960780000, 1.73, 115.85, 136.2, 90.8),
    "000002": ("万  科Ａ", 2.53, 2.72, -0.19, -6.99, 376970100, 969680000, 3.88, -0.36, 2.99, 2.45),
    "600519": ("贵州茅台", 1531.49, 1526.75, 4.74, 0.31, 2068100, 3166580000, 0.17, 23.3, 1679.43, 1374.08),
}
KEYS = ("name", "price", "prev_close", "change", "pct_chg", "volume", "amount", "turnover_rate", "pe_ttm", "limit_up", "limit_down")


def quote(code: str, **over) -> dict:
    q = {"symbol": code, **dict(zip(KEYS, REAL[code])), "time": "2026-12-25T15:00:03+08:00", "date": "2026-12-25"}
    return {**q, "suspended": q["volume"] == 0, "open": q["price"], "high": q["price"], "low": q["price"], **over}


def snapshot_row(code: str, **over) -> dict:
    """全市场快照的一行：没有昨收和停牌两列，要靠涨跌额和成交量判断。"""
    return {k: v for k, v in quote(code).items() if k not in ("prev_close", "suspended", "time", "date")} | over


# ----------------------------- 标签、颜色、权限 -----------------------------
@pytest.mark.parametrize("code,tag", [("000158", "跌停"), ("000656", "停牌"), ("688815", "新股"), ("301639", "新股"),
                                      ("000623", None), ("920000", None), ("600182", None), ("603005", None)])
def test_tag_from_real_quotes(code, tag):
    assert plain.tag_of(quote(code)) == tag
    assert plain.tag_of(snapshot_row(code)) == tag
    # 行情源没带涨跌停价时用昨收推算，结论必须一样
    assert plain.tag_of(snapshot_row(code, limit_up=None, limit_down=None)) == tag


@pytest.mark.parametrize("code", ["000623", "920000", "600182", "603005", "688981"])
def test_tag_at_exchange_limit_price(code):
    """价格正好等于交易所公布的涨停/跌停价才算；差一分不算。各板块幅度不同（10%、30%、5%、20%）。"""
    up, dn = REAL[code][9], REAL[code][10]
    prev = REAL[code][2]
    for given in (True, False):
        lim = {} if given else {"limit_up": None, "limit_down": None}
        at = lambda px: plain.tag_of(snapshot_row(code, price=px, change=round(px - prev, 2), **lim))   # noqa: B023,E731
        assert at(up) == "涨停" and at(dn) == "跌停"
        assert at(round(up - 0.01, 2)) is None and at(round(dn + 0.01, 2)) is None


def test_tag_unknown_when_nothing_to_judge():
    assert plain.tag_of({"name": "某某", "price": 11.0, "pct_chg": 10.0}) is None      # 没有代码和昨收：不猜


def test_tone():
    assert [plain.tone_of(x) for x in (0.31, -3.42, 0, -0.0, 0.004, None, float("nan"))] == ["up", "down", "flat", "flat", "flat", "flat", "flat"]


def test_buyable_by_board_and_status():
    ok, note = plain.buyable("603005", "晶方科技", ["主板"])
    assert ok and "主板" in note
    for code, money in (("300750", "10 万"), ("688981", "50 万"), ("920000", "50 万")):
        ok, note = plain.buyable(code, "甲", ["主板"])
        assert not ok and money in note and "两年" in note and "以券商为准" in note
    assert plain.buyable("300750", "宁德时代", ["主板", "创业板"])[0]
    ok, note = plain.buyable("600180", "*ST瑞茂", ["主板"])
    assert ok and "风险揭示书" in note and "以券商为准" in note
    for name in ("退市海医", "海医退"):
        ok, note = plain.buyable("600896", name, ["主板"])
        assert not ok and "摘牌" in note
    assert not plain.buyable("300044", "*ST赛为", ["主板"])[0]                          # ST 也要先有板块权限
    assert not plain.buyable("900901", "云赛B股", ["主板"])[0]


# ----------------------------- 一手的账：对照手算 -----------------------------
def test_cost_card_matches_hand_calculation():
    # 19.46 × 100 = 1946.00；买：佣金不足 5 元按 5 元，过户费 0.02 → 5.02；卖：5 + 印花税 0.97 + 过户费 0.02 = 5.99
    # 卖 19.57：1957 − (5 + 0.98 + 0.02) = 1951.00 < 1951.02；卖 19.58：1958 − 6.00 = 1952.00 ≥ 1951.02 → 回本价 19.58
    c = plain.cost_card(19.46, "603005", "晶方科技", DAY, 5000)
    assert (c["lot"], c["amount"], c["buy_fee"], c["sell_fee"], c["breakeven_price"]) == (100, 1946.0, 5.02, 5.99, 19.58)
    assert c["breakeven_pct"] == pytest.approx(19.58 / 19.46 - 1)
    # 跌停价 = 19.46 × 0.9 = 17.514 → 17.51，一手少 195 元；5000 元：两手 3892 + 5.04，三手 5838 不够
    assert (c["day_limit_pct"], c["day_max_loss"], c["affordable_lots"]) == (0.10, 195.0, 2)
    assert "19.58" in c["text"] and "2 手" in c["text"]


def test_cost_card_boards_and_special_cases():
    star = plain.cost_card(115.5, "688981", "中芯国际", DAY)                            # 科创板 200 股起、20%
    assert (star["lot"], star["amount"], star["day_limit_pct"], star["day_max_loss"]) == (200, 23100.0, 0.20, 4620.0)
    assert (star["buy_fee"], star["sell_fee"]) == (6.01, 17.56)                         # 5.775→5.78（或 5.77）+0.23；加印花税 11.55
    assert star["budget"] is None and star["affordable_lots"] is None
    bse = plain.cost_card(8.99, "920000", "安徽凤凰", DAY)                              # 北交所 30%，跌停价向上取整 6.293 → 6.30
    assert (bse["lot"], bse["day_limit_pct"], bse["day_max_loss"]) == (100, 0.30, 269.0)
    assert plain.cost_card(9.94, "600182", "S佳通", DAY)["day_limit_pct"] == 0.05        # 未股改
    assert plain.cost_card(0.56, "600180", "*ST瑞茂", DAY)["day_limit_pct"] == 0.10      # 主板 ST 现在也是 10%（2026-07-06 起施行）
    assert plain.cost_card(0.56, "600180", "*ST瑞茂", date(2025, 7, 4))["day_limit_pct"] == 0.05
    new = plain.cost_card(263.5, "688815", "N羲禾", DAY)
    assert new["day_limit_pct"] is None and new["day_max_loss"] is None and "没有涨跌停" in new["text"]
    # 41 元一手：买卖各至少 5 元佣金，要涨到 0.52 元（+27%）才回本：0.51×100−5.03=45.97 < 46.00；0.52×100−5.03=46.97
    cheap = plain.cost_card(0.41, "000656", "金科股份", DAY, 40)
    assert cheap["breakeven_price"] == 0.52 and cheap["affordable_lots"] == 0 and "不够买一手" in cheap["text"]
    assert plain.cost_card(None, "603005", "晶方科技", DAY) is None and plain.cost_card(0, "603005", "晶方科技", DAY) is None


def test_breakeven_is_the_first_price_that_gets_the_money_back():
    """随便挑一批价格，回本价必须满足：在这个价卖出净收回 ≥ 总花费，低一分就不够。"""
    for code in ("600000", "300750", "688981", "920000"):
        lot = rules.lot_size(code)
        for px in (0.23, 1.0, 2.53, 4.99, 9.94, 19.46, 58.05, 206.4, 1531.49):
            c = plain.cost_card(px, code, "甲", DAY)
            spent = round(c["amount"] + c["buy_fee"], 2)

            def back(p):
                a = round(p * lot, 2)
                return round(a - rules.trade_fees(a, "sell", DAY, code=code, shares=lot).total, 2)
            assert back(c["breakeven_price"]) >= spent > back(round(c["breakeven_price"] - 0.01, 2)), (code, px)


def test_affordable_lots_include_fees():
    # 一手 1000 元 + 5.01 元手续费：1005 元买不起，1005.01 元刚好
    assert plain.cost_card(10.0, "600000", "甲", DAY, 1005.0)["affordable_lots"] == 0
    assert plain.cost_card(10.0, "600000", "甲", DAY, 1005.01)["affordable_lots"] == 1


# ----------------------------- 热搜解读的说法 -----------------------------
def test_explain_hot_wording_for_each_state():
    e = plain.explain_hot(snapshot_row("000158"))
    assert "当天跌停（跌 10.0%）" in e["why"] and "大跌" not in e["why"] and "50 亿元" in e["why"]
    assert "很难卖出去" in e["care"] and "18%" in e["care"]
    e = plain.explain_hot(snapshot_row("000656"))
    assert "停牌" in e["why"] and "不能买也不能卖" in e["care"]
    e = plain.explain_hot(snapshot_row("688815", chg_20d=197.0))
    assert "刚上市" in e["why"] and "比发行价高 197.1%" in e["why"] and "没有涨跌停限制" in e["care"] and "接在高位" not in e["care"]
    assert "上市没几天，当天跌了 9.3%" in plain.explain_hot(snapshot_row("301639"))["why"]
    assert "当天跌了 3.4%" in plain.explain_hot(snapshot_row("603005"))["why"]               # 3%–5% 不叫“大跌”
    assert "当天大跌 7.0%" in plain.explain_hot(snapshot_row("000002"))["why"]
    assert "变化不大" in plain.explain_hot(snapshot_row("000623"))["why"]
    assert "连续 3 天涨停" in plain.explain_hot(snapshot_row("000623", price=18.87, change=1.72, pct_chg=10.03), {"连板数": 3})["why"]


def test_explain_hot_ignores_pool_of_another_day():
    """涨停池是昨天的、今天已经没有涨停：不能说成“连续涨停”。"""
    assert "涨停" not in plain.explain_hot(snapshot_row("603005"), {"连板数": 2, "所属行业": "半导体"})["why"]


def test_texts_give_no_advice():
    out = "".join(str(plain.explain_hot(snapshot_row(c))) + str(plain.cost_card(REAL[c][1], c, REAL[c][0], DAY, 5000)) + plain.buyable(c, REAL[c][0], ["主板"])[1]
                  for c in REAL) + str(finder.STYLES)
    for bad in ("建议买", "建议卖", "可以买", "推荐", "会涨", "会跌", "稳赚", "必涨"):
        assert bad not in out


def test_trend_notices_a_fall_after_a_spike():
    """真实例子（000158）：两周从 25.4 跌到 16.59、当天跌停，但和一个月前比还是涨的，不能说“最近一直在涨”。"""
    base = [12.0 + i * 0.01 for i in range(60)]
    r = plain.trend([*base, 15.0, 18.0, 21.0, 25.4, 23.0, 20.0, 18.43, 16.59])
    assert r["answer"] == "涨上去后又跌下来不少" and "最高收盘价低 35%" in r["detail"]
    down = [30.0 - i * 0.1 for i in range(60)]
    r = plain.trend([*down, 20.0, 18.0, 16.0, 17.5, 19.0])
    assert r["answer"] == "跌下去后又涨回来一些" and "最低收盘价高 19%" in r["detail"]


@pytest.mark.parametrize("ago60,ago20,now,answer", [
    (120.3, 134.3, 115.5, "最近一个月在跌"),                              # 688981：近 1 个月 −14%、近 3 个月 −4%，以前说成“没有明显方向”
    (12.58, 10.14, 9.94, "之前跌了不少，最近一个月没怎么动"),              # 600182：−2%、−21%
    (100, 98, 107, "最近一直在涨"), (100, 97, 103, "最近一个月在涨"), (100, 101, 102, "最近没有明显方向"),
    (100, 80, 85, "之前跌得多，最近一个月有所回升"), (80, 100, 92, "之前涨得多，最近一个月有所回落")])
def test_trend_words_match_the_numbers(ago60, ago20, now, answer):
    line = lambda a, b, n: [a + (b - a) * i / n for i in range(n)]            # noqa: E731
    assert plain.trend([*line(ago60, ago20, 40), *line(ago20, now, 20), now])["answer"] == answer


def test_slow_slide_is_a_warning():
    """每天跌得不多、一年跌掉一半多（300750 的真实情形）：要当成风险提醒，不能写“波动中等”。"""
    r = plain.bumpiness([458.0 * (201.0 / 458.0) ** (i / 250) for i in range(251)])
    assert r["level"] == "warn" and "一半以上" in r["answer"] and "跌 56%" in r["detail"]
    assert plain.bumpiness([100.0 * 0.65 ** (i / 250) for i in range(251)])["level"] == "neutral"      # 跌 35%：不能算优点
    assert plain.bumpiness([100.0 + i % 2 for i in range(251)])["level"] == "good"


def test_report_words_follow_the_calendar():
    """跨年之后不能把去年的财报说成“今年”。"""
    assert plain.report_words("2026-09-30", DAY) == ("今年前 9 个月", "去年同期")
    assert plain.report_words("2026-09-30", date(2027, 1, 5)) == ("去年前 9 个月", "前一年同期")
    assert plain.report_words("2026-12-31", date(2027, 4, 1))[0] == "去年全年" and plain.report_words(None)[0] == "最近一期财报里"
    f = {"roe": 4.4, "profit_yoy": -26.0, "report_period": "2026-09-30"}
    assert "今年前 9 个月" in plain.business(f, DAY)["detail"] and "比去年同期少了 26%" in plain.business(f, DAY)["detail"]
    assert "去年前 9 个月" in plain.business(f, date(2027, 1, 5))["detail"] and "前一年同期" in plain.business(f, date(2027, 1, 5))["detail"]
    assert plain.business(None)["answer"] == "还没有下载财报" and plain.business({})["answer"] == "查不到这家公司的财报"


def test_status_notes_say_the_must_know_first():
    assert "退市" in plain.status_notes("*ST瑞茂", 0.56, "600180")[0] and "20 个交易日" in plain.status_notes("*ST瑞茂", 0.56, "600180")[1]
    assert plain.status_notes("金科股份", 0.41, "000656") == ["股价只有 0.41 元，连续 20 个交易日低于 1 元会被强制退市"]
    assert "没有涨跌停限制" in plain.status_notes("C优邦科技", 58.05, "301639")[0] and plain.status_notes("晶方科技", 19.46, "603005") == []


def test_headline_reads_as_one_sentence():
    """放进一句话时每条只留前半句：不能出现“市盈率低得不正常，不能当成便宜、波动很大”这种读不顺的话。"""
    c = [10.0 * (1.03 if i % 2 else 0.97) for i in range(260)]
    b = pl.DataFrame({"date": trading_days(260), "close": c})
    h = lambda pe, fund: plain.summarize(b, {}, pe, None, fund)["headline"]                # noqa: E731
    assert h(0.11, {"roe": 0.4}) == "要小心的地方：市盈率低得不正常、波动很大。"
    assert h(-5.0, {"roe": 12.0, "profit_yoy": 5.0}) == "还不错的地方：赚钱能力不错；要小心的地方：最近一年合计亏损、波动很大。"
    assert h(-5.0, {"roe": -3.0, "profit_yoy": -50.0}) == "要小心的地方：公司在亏损、波动很大。"          # 同一件事不说两遍
    assert h(20.0, {"roe": 8.0, "profit_yoy": -26.0}) == "要小心的地方：赚钱但利润在明显下滑、波动很大。"


def test_abnormally_low_pe_is_not_called_cheap():
    r = plain.valuation(0.11, [float(i) for i in range(1, 1001)])                         # 000656 真实值：债务重组带来的一次性利润
    assert "不正常" in r["answer"] and r["level"] == "warn" and "0 年" not in r["detail"]


# ----------------------------- 历史涨跌幅、近一年位置 -----------------------------
def test_day_limits_guess_past_st_from_price_moves():
    days = trading_days(400, date(2023, 1, 3))
    c = [10.0]
    for i in range(1, 400):
        c.append(c[-1] * (1.08 if i == 100 else 1.001))                                    # 第 100 天涨 8%：当时肯定不是 5% 限制
    b = pl.DataFrame({"date": days, "close": c})
    lim = plain.day_limits(b, "600180", "*ST瑞茂")
    assert lim[100] == lim[60] == lim[160] == 0.10 and lim[10] == lim[300] == 0.05
    assert set(plain.day_limits(b, "600182", "S佳通")) == {0.05} and set(plain.day_limits(b, "600000", "浦发银行")) == {0.10}


def test_year_range():
    days = trading_days(300, date(2025, 10, 1))
    c = [float(i) for i in range(300, 0, -1)]                                               # 一路下跌：最高在 250 天前，最低是最后一天
    y = plain.year_range(c, days)
    assert (y["low"], y["high"], y["pos"], y["n"]) == (1.0, 250.0, 0.0, 250) and y["low_date"] == str(days[-1]) and y["high_date"] == str(days[50])
    assert plain.year_range(c, days, price=125.5)["pos"] == pytest.approx(0.5) and plain.year_range(c, days, price=999)["pos"] == 1.0
    assert plain.year_range(c[:10], days[:10]) is None and plain.year_range([], []) is None
    assert plain.year_range([5.0] * 60, days[:60])["pos"] == 0.5


def test_similar_days_out_of_ten():
    """构造序列：每次大涨 6% 之后必跌 → 10 次里 0 次涨；样本太少时不给次数。"""
    c, o = [100.0], [100.0]
    for i in range(1, 601):
        o.append(c[-1])
        c.append(c[-1] * (1 + (0.06 if i % 10 == 0 else -0.02 if i % 10 in (1, 2, 3) else 0.001)))
    b = pl.DataFrame({"date": trading_days(601), "open": o, "close": c, "volume": [1e6] * 601})
    r = plain.after_similar_days(b)
    assert r["up10"] == 0 and r["base10"] == int(r["base_rate"] * 10 + 0.5) and f"约有 {r['base10']} 次" in r["text"]
    assert plain.after_similar_days(b.head(300).with_columns(pl.col("close")))["up10"] is None or plain.after_similar_days(b.head(300))["n"] >= 20
    assert plain.after_similar_days(b.head(100))["base10"] is None


# ----------------------------- 因子 -----------------------------
def spot(rows: list[dict]) -> pl.DataFrame:
    return provider._to_spot_schema(pl.DataFrame(rows, infer_schema_length=None)).with_columns(pl.lit("2026-12-25").alias("quote_date"))


def company(code, name, price, **kw) -> dict:
    base = {"symbol": code, "name": name, "price": price, "change": 0.0, "pct_chg": 0.0, "volume": 1e6, "amount": 1e8, "turnover_rate": 1.0, "pe_ttm": 10.0, "pb": 1.0,
            "total_mv": 2e10, "float_mv": 2e10, "chg_20d": 0.0, "chg_60d": 0.0, "dividend_yield": 4.0, "high_52w": price * 1.3, "low_52w": price,
            "limit_up": round(price * 1.1, 2), "limit_down": round(price * 0.9, 2)}
    return {**base, **kw}


def test_factor_missing_column_is_skipped_and_reported():
    """整列没有数据的因子：不参与打分（以前会给每只股票扣同样的分），并说明没有算它。"""
    df = factors.prepare(spot([company(f"60{i:04d}", f"股{i}", 10.0, pe_ttm=5.0 + i) for i in range(30)]))
    assert df["main_net_inflow"].null_count() == 30
    a = factors.score(df, {"ep": 1.0})
    b = factors.score(df, {"ep": 1.0, "main_net_inflow": 1.0})
    assert a["symbol"].to_list() == b["symbol"].to_list() and a["score"].to_list() == pytest.approx(b["score"].to_list())
    ids, note = factors.missing_note(df, {"ep": 1.0, "main_net_inflow": 1.0}, [{"field": "pb", "op": ">", "value": 0}])
    assert ids == ["main_net_inflow"] and "主力净流入" in note and "没有算它" in note
    assert factors.missing_note(df, {"ep": 1.0}) == ([], None)
    # 只有个别股票缺数据时，仍按偏差处理、排在后面
    part = df.with_columns(pl.when(pl.col("symbol") == "600000").then(None).otherwise(pl.col("ep")).alias("ep"))
    assert factors.score(part, {"ep": 1.0})["symbol"][-1] in ("600000", "600029") and factors.score(part, {"ep": 1.0})["score"].null_count() == 0


def test_factor_constant_column_gives_no_nan():
    df = factors.prepare(spot([company(f"60{i:04d}", f"股{i}", 10.0) for i in range(5)]))
    assert factors.score(df, {"pb": 1.0, "ep": 1.0})["score"].to_list() == [0.0] * 5


def test_derived_columns_and_lot_cost():
    df = factors.prepare(spot([company("600000", "甲", 10.0, dividend_yield=5.0, pe_ttm=12.0), company("688001", "乙", 10.0), company("600001", "丙", 10.0, pe_ttm=-8.0)]))
    r = {x["symbol"]: x for x in df.to_dicts()}
    assert r["600000"]["payout_ratio"] == pytest.approx(60) and r["600000"]["range_52w"] == pytest.approx(30)
    assert (r["600000"]["lot_cost"], r["688001"]["lot_cost"]) == (1000.0, 2000.0) and r["600001"]["payout_ratio"] is None
    assert factors.prepare(spot([company("600000", "甲", 10.0), company("688001", "乙", 10.0)]), max_lot_cost=1500)["symbol"].to_list() == ["600000"]
    assert factors.prepare(spot([company("600000", "甲", 10.0), company("300001", "乙", 10.0)]), boards=["创业板"])["symbol"].to_list() == ["300001"]


def test_presets_only_use_known_factors():
    for p in factors.PRESETS.values():
        factors.check_filters(p["filters"])
        assert set(p["weights"]) <= set(factors.FACTOR_DEFS)
    for bad in ({"field": "不存在", "op": ">", "value": 1}, {"field": "pb", "op": "~", "value": 1}, {"field": "pb", "op": "between", "value": 3},
                {"field": "pb", "op": ">", "value": "abc"}, {"op": ">", "value": 1}):
        with pytest.raises(ValueError):
            factors.check_filters([bad])


# ----------------------------- 接口（报价、日线打桩） -----------------------------
@pytest.fixture
def api(monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import app
    from app.services import settings
    db = get_db()
    tables = ("watchlist", "positions", "alert_rule", "app_setting", "blob_cache", "kline", "fetch_log")

    def wipe():
        for t in tables:
            db.execute(f"DELETE FROM {t}")
    wipe()
    net = {"quotes": {c: quote(c) for c in REAL}, "down": False, "kline_calls": [], "bg": []}

    def quotes(symbols, index=False):
        if net["down"]:
            raise provider.DataUnavailable("实时报价获取失败：断网")
        return {s: net["quotes"][s] for s in symbols if s in net["quotes"]}, provider.Meta("腾讯财经", NOW.isoformat())

    def kline(symbol, period="daily", adjust="qfq", live=True):
        net["kline_calls"].append((symbol, adjust, live))
        b = net.get("bars")
        if b is None:
            raise provider.DataUnavailable("不应该下载")
        return b.with_columns(pl.lit(False).alias("partial")), provider.Meta("新浪财经", NOW.isoformat())
    days = [d for d in trading_days(2000, date(2020, 1, 2)) if d <= date(2027, 12, 31)]
    monkeypatch.setattr(provider, "get_calendar", lambda: (TradingCalendar(days), provider.Meta("测试", "")))
    monkeypatch.setattr(provider, "get_quotes", quotes)
    monkeypatch.setattr(provider, "get_kline", kline)
    monkeypatch.setattr(provider, "get_notices", lambda code, days=7: ([], None))
    monkeypatch.setattr(provider, "refresh_in_background", lambda key, fn: net["bg"].append((key, fn)) or True)
    monkeypatch.setattr(routes, "NOTICE_WAIT_S", 0.05)          # 后台任务在测试里不会真的跑，不用干等
    for m in (routes, finder, cache):
        monkeypatch.setattr(m, "now_cn", lambda: NOW)
    cache.put_frame("stock_list", pl.DataFrame({"symbol": list(REAL), "name": [REAL[c][0] for c in REAL]}), "测试")
    c = TestClient(app)
    c.net, c.db, c.settings = net, db, settings
    yield c
    wipe()


def put_spot(rows, at=NOW):
    cache.put_frame("spot", spot(rows), "腾讯财经", at=at)


def test_bad_codes_return_400_with_plain_reason(api):
    api.net["quotes"].pop("688815")
    for path in ("/api/stock/{}/plain", "/api/stock/{}/odds", "/api/kline/{}", "/api/stock/{}/signals"):
        for code, word in (("12345", "6 位数字"), ("999999", "不是沪深北"), ("510300", "不是沪深北"), ("605998", "没有代码是 605998")):
            r = api.get(path.format(code))
            assert r.status_code == 400 and word in r.json()["detail"], (path, code, r.text)
    assert api.net["kline_calls"] == []                                                   # 错误的代码不会去下载
    for path, body in (("/api/watchlist", {}), ("/api/positions", {"shares": 100, "cost": 10}), ("/api/alerts", {"kind": "price", "value": 1})):
        r = api.post(path, json={"symbol": "605998", **body})
        assert r.status_code == 400 and "605998" in r.json()["detail"], path
        r = api.post(path, json={"symbol": "茅台", **body})
        assert r.status_code == 400
    assert api.delete("/api/watchlist/abc").status_code == 400
    for t in ("watchlist", "positions", "alert_rule"):
        assert api.db.execute(f"SELECT count(*) FROM {t}")[0][0] == 0                      # 不存在的股票没有被存进去


def test_unknown_code_when_offline_is_503_not_400(api):
    """名单里没有、行情源又连不上：是“暂时查不了”，不能说成“没有这只股票”。"""
    api.net["down"] = True
    r = api.post("/api/watchlist", json={"symbol": "605998"})
    assert r.status_code == 503 and api.db.execute("SELECT count(*) FROM watchlist")[0][0] == 0
    assert api.post("/api/watchlist", json={"symbol": "603005"}).status_code == 200         # 名单里有的，断网也能加


def test_delisted_code_is_refused_without_download(api):
    """早已退市的代码在行情源里还查得到名字和最后价格（真实样本 600087）：要直接说已经退市，不能去下载日线、更不能存进自选。"""
    api.net["quotes"]["600087"] = quote("000656", symbol="600087", name="退市长油", price=0.83, prev_close=0.83, limit_up=-1.0, limit_down=-1.0, suspended=True)
    for r in (api.get("/api/stock/600087/plain"), api.get("/api/stock/600087/odds"), api.post("/api/watchlist", json={"symbol": "600087"})):
        assert r.status_code == 400 and "600087 退市长油 已经退市" in r.json()["detail"]
    assert api.net["kline_calls"] == [] and api.db.execute("SELECT count(*) FROM watchlist")[0][0] == 0


def test_first_trading_day_never_asks_for_bars(api):
    """上市第一天没有日线：每个数据源都会报错并进入冷却，所以根本不去下载。"""
    o = api.get("/api/stock/688815/odds")
    assert o.status_code == 200 and o.json()["data"]["date"] is None and o.json()["data"]["n"] == 0 and "上市时间太短" in o.json()["data"]["text"]
    for p in ("/api/kline/688815", "/api/stock/688815/signals", "/api/stock/688815/rule-stats", "/api/stock/688815/quality"):
        r = api.get(p)
        assert r.status_code == 400 and "上市第一天" in r.json()["detail"], p
    api.post("/api/watchlist", json={"symbol": "688815"})
    w = api.get("/api/mine").json()
    assert w["data"]["watch"][0]["spark"] == [] and w["data"]["watch"][0]["tag"] == "新股" and not w["meta"]["extra"]["refreshing"]
    assert w["data"]["watch"][0]["headline"] == "刚上市的几天没有涨跌停限制，价格可能大起大落。"
    assert api.net["kline_calls"] == [] and api.net["bg"] == [k for k in api.net["bg"] if k[0].startswith("notice")]
    api.net["bars"] = bars_until(DAY, n=1, end_price=263.5)
    api.net["quotes"]["688815"] = quote("688815", name="C羲禾", date="2026-12-28")                 # 第二天：名单里还是 N，实时名称已经变成 C
    assert api.get("/api/stock/688815/odds").status_code == 200 and len(api.net["kline_calls"]) == 1


def test_new_listing_missing_from_list_is_found_by_quote(api):
    api.net["quotes"]["605997"] = quote("603005", symbol="605997", name="N新股")
    assert api.post("/api/watchlist", json={"symbol": "sh605997"}).json() == {"ok": True, "symbol": "605997", "name": "N新股", "existed": False}


def test_adding_twice_keeps_note_and_time(api):
    api.post("/api/watchlist", json={"symbol": "603005", "note": "封测"})
    api.db.execute("UPDATE watchlist SET added_at = TIMESTAMPTZ '2026-12-01 10:00:00+08'")
    before = api.db.query_dicts("SELECT * FROM watchlist")[0]
    r = api.post("/api/watchlist", json={"symbol": "603005"}).json()
    assert r["existed"] and api.db.query_dicts("SELECT * FROM watchlist")[0] == before
    api.post("/api/watchlist", json={"symbol": "603005", "note": "新备注"})
    after = api.db.query_dicts("SELECT * FROM watchlist")[0]
    assert after["note"] == "新备注" and after["added_at"] == before["added_at"]


def test_position_date_cannot_be_in_the_future(api):
    r = api.post("/api/positions", json={"symbol": "603005", "shares": 100, "cost": 20, "buy_date": "2026-12-28"})
    assert r.status_code == 400 and "不能晚于今天" in r.json()["detail"]


def bars_until(last: date, n: int = 300, end_price: float = 20.15) -> pl.DataFrame:
    days = [d for d in trading_days(2000, date(2020, 1, 2)) if d <= last][-n:]
    b = synthetic_bars(n, seed=3)
    k = end_price / b["close"][-1]
    return b.with_columns(pl.Series("date", days), *[(pl.col(c) * k).round(2).alias(c) for c in ("open", "high", "low", "close")])


def test_plain_has_every_agreed_field(api):
    api.net["bars"] = bars_until(DAY, end_price=19.46)
    api.settings.update({"budget": 5000})
    api.post("/api/watchlist", json={"symbol": "603005"})
    d = api.get("/api/stock/603005/plain").json()["data"]
    assert d["name"] == "晶方科技" and d["price"] == 19.46 and d["tone"] == "down" and d["tag"] is None and d["suspended"] is False
    assert d["board"] == "主板" and d["can_buy"] is True and d["followed"] is True and d["state_label"] == "今天的收盘价"
    assert d["cost"]["breakeven_price"] == 19.58 and d["cost"]["affordable_lots"] == 2 and d["cost"]["budget"] == 5000
    assert d["year"]["n"] == 250 and 0 <= d["year"]["pos"] <= 1 and d["year"]["low"] <= 19.46 <= d["year"]["high"]
    assert d["headline"] and len(d["items"]) == 5 and len(d["line"]["close"]) == 250 and d["date"] == "2026-12-25"
    assert api.net["kline_calls"] == [("603005", "qfq", "closed")]


def test_plain_limit_down_suspended_and_first_day(api):
    api.net["bars"] = bars_until(DAY, end_price=16.59)
    d = api.get("/api/stock/000158/plain").json()["data"]
    assert d["tag"] == "跌停" and d["tone"] == "down" and d["followed"] is False
    d = api.get("/api/stock/000656/plain").json()["data"]
    assert d["tag"] == "停牌" and d["suspended"] is True and "停牌" in d["state_label"]
    n = len(api.net["kline_calls"])
    d = api.get("/api/stock/688815/plain").json()["data"]                                  # 上市第一天：没有历史日线，也不去下载
    assert len(api.net["kline_calls"]) == n and d["tag"] == "新股" and d["year"] is None and d["date"] is None and d["line"]["close"] == []
    assert d["cost"]["lot"] == 200 and d["cost"]["day_max_loss"] is None and d["can_buy"] is False and "50 万" in d["buy_note"]
    assert "没有涨跌停限制" in d["headline"] and "数据还很少" in d["headline"] and "比较普通" not in d["headline"]
    assert all("上市第一天" in i["detail"] for i in d["items"] if i["key"] in ("trend", "risk", "signal"))


def test_plain_before_open_is_not_called_suspended(api, monkeypatch):
    """开盘前行情源会把成交量清零：不能把所有股票都说成停牌。"""
    morning = datetime(2026, 12, 28, 9, 0, tzinfo=provider.CN_TZ)
    monkeypatch.setattr(routes, "now_cn", lambda: morning)
    put_spot([snapshot_row("603005"), snapshot_row("000656")])
    api.net["bars"] = bars_until(DAY, end_price=19.46)
    for c in ("603005", "000656"):
        api.net["quotes"][c] = quote(c, volume=0, open=0, suspended=True, change=0.0, pct_chg=0.0, date="2026-12-28", prev_close=REAL[c][1])
    d = api.get("/api/stock/603005/plain").json()["data"]
    assert d["suspended"] is False and d["tag"] is None and "还没开盘" in d["state_label"]
    assert api.get("/api/stock/000656/plain").json()["data"]["suspended"] is True


def test_plain_ex_dividend_day_uses_same_price_basis(api, monkeypatch):
    """10 转 10 的除权日盘中：昨收由 20 变成参考价 10，近一年高低价要一起换算，现价不能被当成“一年最低”。"""
    monkeypatch.setattr(routes, "now_cn", lambda: datetime(2026, 12, 25, 10, 30, tzinfo=provider.CN_TZ))
    api.net["bars"] = bars_until(date(2026, 12, 24), end_price=20.0)
    api.net["quotes"]["603005"] = quote("603005", price=10.2, prev_close=10.0, change=0.2, pct_chg=2.0, limit_up=11.0, limit_down=9.0)
    d = api.get("/api/stock/603005/plain").json()["data"]
    closes = api.net["bars"]["close"].tail(250)
    assert d["year"]["high"] == pytest.approx(closes.max() / 2, abs=0.01) and d["year"]["low"] == pytest.approx(closes.min() / 2, abs=0.01)
    assert d["state_label"] == "交易中，价格还在变"


def test_plain_without_quote_falls_back_to_last_close(api):
    api.net["bars"] = bars_until(DAY, end_price=19.46)
    api.net["down"] = True
    d = api.get("/api/stock/603005/plain").json()["data"]
    assert d["name"] == "晶方科技" and d["price"] == pytest.approx(19.46) and d["tag"] is None and "暂时取不到" in d["state_label"]


def test_odds_says_which_day_it_used(api, monkeypatch):
    api.net["bars"] = bars_until(DAY, n=600)
    d = api.get("/api/stock/603005/odds").json()["data"]
    assert d["basis"] == "closed" and d["date"] == "2026-12-25" and 0 <= d["base10"] <= 10 and "up10" in d and d["notices"] == []
    assert api.net["kline_calls"][-1] == ("603005", "hfq", "closed")
    api.net["bars"] = bars_until(date(2026, 12, 24), n=600)
    monkeypatch.setattr(routes, "now_cn", lambda: datetime(2026, 12, 25, 10, 30, tzinfo=provider.CN_TZ))
    d = api.get("/api/stock/603005/odds").json()["data"]
    assert d["basis"] == "previous" and d["date"] == "2026-12-24"


def test_slow_notices_do_not_hold_the_card(api, monkeypatch):
    """公告很慢：到时间就先返回空列表，并标记还在取；后台照样把它取完。"""
    import threading
    import time
    done = threading.Event()

    def slow(code, days=7):
        time.sleep(0.6)
        done.set()
        return [{"title": "公告"}], None
    monkeypatch.setattr(provider, "get_notices", slow)
    monkeypatch.setattr(provider, "refresh_in_background", lambda key, fn: threading.Thread(target=fn, daemon=True).start() or True)
    t = time.monotonic()
    rows, waiting = routes._notices_later("603005", limit_s=0.1)()
    assert rows == [] and waiting and time.monotonic() - t < 0.4 and done.wait(2)
    assert routes._notices_later("603005", limit_s=2)() == ([{"title": "公告"}], False)


def test_market_pages_never_wait_for_first_download(api, monkeypatch):
    """什么缓存都没有：立刻返回空内容和“正在更新”，下载放到后台。"""
    boom = lambda *a, **k: pytest.fail("页面请求里不应该直接下载")                          # noqa: E731
    for f in ("get_spot", "get_hot_list", "get_limit_pools", "get_industry_summary", "get_industry_rank"):
        monkeypatch.setattr(provider, f, boom)
    o = api.get("/api/market/overview").json()
    assert o["refreshing"] and o["errors"] and o["top"] == {}
    assert api.get("/api/market/rotation").json()["refreshing"]
    assert api.get("/api/market/hot").json()["meta"]["extra"]["refreshing"]
    assert api.get("/api/hot/plain").json()["meta"]["extra"]["refreshing"]
    assert {k for k, _ in api.net["bg"]} >= {"spot", "hot:list", "industry:summary", "pool:zt:2026-12-25"}


def test_sentiment_history_uses_cache_and_fills_gaps_in_background(api):
    pool = lambda n, lb=1: pl.DataFrame({"代码": [f"{600000 + i}" for i in range(n)], "连板数": [lb] * n})   # noqa: E731
    for d, n in ((date(2026, 12, 24), 40), (date(2026, 12, 25), 29)):
        for k in ("zt", "dt", "zb"):
            cache.put_frame(f"pool:{k}:{d}", pool(n, 3), "东方财富", at=datetime(d.year, d.month, d.day, 16, tzinfo=provider.CN_TZ))
    for k in ("zt", "dt", "zb"):
        cache.put_frame(f"pool:{k}:2026-12-23", pool(5), "东方财富", at=datetime(2026, 12, 23, 11, tzinfo=provider.CN_TZ))      # 只在盘中抓过，不是最终结果
        cache.put_frame(f"pool:{k}:2026-12-22", pl.DataFrame(), "东方财富", at=datetime(2026, 12, 25, 11, tzinfo=provider.CN_TZ))  # 数据源没有这一天
    r = api.get("/api/market/sentiment-history?days=4").json()
    assert [(x["date"], x["limit_up"], x["max_lianban"]) for x in r["data"]] == [("2026-12-24", 40, 3), ("2026-12-25", 29, 3)]
    assert r["meta"]["extra"] == {"refreshing": True, "missing": ["2026-12-23"]}
    assert [k for k, _ in api.net["bg"]] == ["pool:history"]


# ----------------------------- 选股 -----------------------------
FUND = {"report_period": "2026-09-30", "notice_date": "2026-10-28", "roe": 12.0, "roa": 6.0, "revenue_yoy": 10.0, "profit_yoy": 20.0, "debt_ratio": 40.0,
        "ocf_ps": 1.0, "ocf_to_eps": 1.2, "gross_margin": 30.0}


def put_fund(codes, **over):
    cache.put_frame("fund_snapshot", pl.DataFrame([{"symbol": c, **FUND, **over.get(c, {})} for c in codes], infer_schema_length=None), "东方财富")


def test_finder_styles(api):
    s = api.get("/api/finder/styles").json()["data"]
    assert [x["id"] for x in s] == ["quality", "value", "dividend", "steady"] and all(x["plain"] and x["weakness"] and x["icon"] and x["name"] for x in s)
    assert api.post("/api/finder", json={"style": "别的"}).status_code == 400


def test_finder_respects_budget_and_boards(api):
    put_spot([company("600001", "便宜", 9.0), company("600002", "刚好差手续费", 10.0), company("600003", "贵", 50.0), company("300001", "创业", 5.0), company("688001", "科创", 5.0),
              company("600004", "ST风险", 5.0), company("600005", "停牌", 5.0, volume=0.0), company("600006", "N新股", 5.0, limit_up=-1.0, limit_down=-1.0)])
    pick = lambda **b: {r["symbol"] for r in api.post("/api/finder", json={"style": "dividend", **b}).json()["data"]["rows"]}         # noqa: E731
    assert pick(budget=None) == {"600001", "600002", "600003"}                              # 默认只有主板；ST、停牌、刚上市的不列
    assert pick(budget=1000) == {"600001"}                                                  # 10 元的一手 1000 元，加手续费就超了
    api.settings.update({"budget": 1000, "boards": ["主板", "创业板", "科创板"]})
    assert pick() == {"600001", "300001"}                                                   # 不传预算用设置里的；科创板一手 200 股 = 1000 元，加手续费也超
    assert pick(budget=None) == {"600001", "600002", "600003", "300001", "688001"}
    d = api.post("/api/finder", json={"style": "dividend"}).json()["data"]
    assert d["budget"] == 1000 and d["boards"] == ["主板", "创业板", "科创板"] and d["total"] == 2 and "1,000 元" in d["note"]
    d = api.post("/api/finder", json={"style": "dividend", "budget": 300}).json()["data"]
    assert d["rows"] == [] and "预算" in d["warning"]


def test_finder_quality_needs_reports_and_starts_download(api):
    put_spot([company("600001", "甲", 9.0)])
    r = api.post("/api/finder", json={"style": "quality"}).json()
    assert r["data"]["rows"] == [] and "财报" in r["data"]["warning"] and r["meta"]["extra"]["refreshing"]
    assert "fund_snapshot" in [k for k, _ in api.net["bg"]]
    put_fund(["600001"])
    r = api.post("/api/finder", json={"style": "quality"}).json()["data"]
    assert [x["symbol"] for x in r["rows"]] == ["600001"] and r["warning"] is None
    assert any("前 9 个月" in t and "12 元" in t for t in r["rows"][0]["reasons"]) and any("20%" in t for t in r["rows"][0]["reasons"])


def test_finder_old_snapshot_says_what_is_missing(api):
    """升级前的旧快照没有股息率：说清楚缺什么，不能只显示“没有符合条件的”。"""
    put_spot([company("600001", "甲", 9.0, dividend_yield=None, high_52w=None, low_52w=None)], at=NOW - timedelta(hours=3))
    r = api.post("/api/finder", json={"style": "dividend"}).json()
    assert r["data"]["rows"] == [] and "股息率" in r["data"]["warning"] and "后台更新" in r["data"]["warning"] and r["meta"]["extra"]["refreshing"]


def test_reasons_and_cautions_come_from_real_numbers():
    ctx = {"pe": [float(i) for i in range(1, 1001)], "mv": [1e9 * i for i in range(1, 1001)], "range": 100.0}
    r = {**company("600001", "甲", 9.0, dividend_yield=14.7, pe_ttm=16.0, pb=0.34, chg_60d=-35.0), "payout_ratio": 235.0, "range_52w": 20.0, **FUND, "profit_yoy": -18.0}
    got = "".join(finder.cautions_for("dividend", r, ctx, n=9))
    for word in ("股息率 15% 高得不正常", "赚 100 元却分掉约 235 元", "少了 18%", "近 3 个月跌了 35%", "不到净资产的 4 成"):
        assert word in got, word
    why = "".join(finder.reasons_for("dividend", r, ctx, n=9))
    assert "1,470 元" in why and "分掉约 235" not in why and "比 98% 的盈利公司便宜" in why
    assert "最高价只比最低价高 20%" in "".join(finder.reasons_for("steady", r, ctx))
    # 没有数值就不说，不编造
    assert finder.reasons_for("quality", {"symbol": "600001", "price": 9.0}, {}) == []
    empty = finder.cautions_for("quality", {"symbol": "600001", "name": "甲", "price": 90.0, "volume": 1e6}, {})
    assert empty == []


@pytest.mark.parametrize("pb,word", [(0.34, "4 成"), (0.40, "5 成"), (0.53, "6 成"), (0.50, "6 成"), (0.59, "6 成")])
def test_low_pb_wording_never_overstates(pb, word):
    """0.40 倍不能说成“不到 4 成”。"""
    assert any(f"不到净资产的 {word}" in t for t in finder.cautions_for("value", {"symbol": "600001", "name": "甲", "price": 20.0, "pb": pb}, {}))


def test_high_debt_is_normal_for_banks_only():
    bank = {**company("600015", "华夏银行", 20.0), **FUND, "debt_ratio": 92.0, "gross_margin": None}
    assert not any("欠别人" in t for t in finder.cautions_for("steady", bank, {}))
    assert any("92 元是欠别人的" in t for t in finder.cautions_for("steady", {**bank, "gross_margin": 15.0}, {}))
    assert not any("100%" in t for t in finder.reasons_for("value", {**bank, "pe_ttm": 0.5 + 3}, {"pe": [float(i) for i in range(4, 1004)]}))


def test_screener_lot_cost_limit_and_bad_filter(api):
    put_spot([company("600001", "甲", 9.0), company("600002", "乙", 50.0)])
    r = api.post("/api/screener/run", json={"preset": "value", "max_lot_cost": 1000})
    assert [x["symbol"] for x in r.json()["rows"]] == ["600001"]
    r = api.post("/api/screener/run", json={"filters": [{"field": "pb", "op": ">", "value": 0}], "weights": {"main_net_inflow": 1, "ep": 1}}).json()
    assert r["missing"] == ["main_net_inflow"] and "主力净流入" in r["missing_note"] and len(r["rows"]) == 2
    r = api.post("/api/screener/run", json={"filters": [{"field": "没有的", "op": ">", "value": 0}]})
    assert r.status_code == 400 and "没有的" in r.json()["detail"]
    assert api.post("/api/screener/run", json={"preset": "不存在"}).status_code == 400       # 以前会当成没有条件，把所有股票都列出来


# ----------------------------- 我的股票 -----------------------------
def save_bars(code: str, last: date, asked: datetime = NOW, factor: float = 2.0):
    b = bars_until(last, end_price=REAL[code][2])
    cache.upsert_kline(code, "none", b)
    cache.upsert_kline(code, "hfq", b.with_columns([(pl.col(c) * factor).alias(c) for c in ("open", "high", "low", "close")]))
    for a in ("none", "hfq"):
        get_db().execute("INSERT OR REPLACE INTO fetch_log VALUES (?,?,?,?)", [f"daily:{code}:{a}", "新浪财经", asked, len(b)])


def test_mine_never_downloads_and_fills_in_background(api):
    for c in ("603005", "000623"):
        api.post("/api/watchlist", json={"symbol": c})
    save_bars("603005", DAY)
    r = api.get("/api/mine").json()
    w = {x["symbol"]: x for x in r["data"]["watch"]}
    assert api.net["kline_calls"] == []                                                    # 请求本身没有下载任何日线
    assert len(w["603005"]["spark"]) == 30 and w["603005"]["headline"] and w["603005"]["price"] == 19.46 and w["603005"]["lot_cost"] == 1946.0
    assert w["000623"]["spark"] == [] and w["000623"]["headline"] is None and w["000623"]["price"] == 17.18
    assert r["meta"]["extra"]["refreshing"] and [k for k, _ in api.net["bg"]] == ["mine:kline"]
    api.net["bars"] = bars_until(DAY)
    api.net["bg"][0][1]()                                                                   # 后台任务只补缺的那一只
    assert [c[0] for c in api.net["kline_calls"]] == ["000623"]


def test_mine_spark_joins_today_and_adjusts_for_dividend(api):
    api.post("/api/watchlist", json={"symbol": "603005"})
    save_bars("603005", date(2026, 12, 24), asked=NOW)                                       # 今天已经问过，日线还没出来：接上当天收盘价
    w = api.get("/api/mine").json()["data"]["watch"][0]
    assert w["spark"][-1] == 19.46 and w["spark"][-2] == pytest.approx(20.15) and len(w["spark"]) == 30
    api.net["quotes"]["603005"] = quote("603005", price=10.2, prev_close=10.075)             # 除权：昨收只有昨天收盘价的一半
    w = api.get("/api/mine").json()["data"]["watch"][0]
    assert w["spark"][-1] == 10.2 and w["spark"][-2] == pytest.approx(10.075, abs=0.001)


def test_mine_position_math(api):
    api.post("/api/positions", json={"symbol": "603005", "shares": 200, "cost": 20.0, "buy_date": "2026-12-01", "note": "第一笔"})
    api.post("/api/positions", json={"symbol": "000623", "shares": 100, "cost": 17.0, "buy_date": "2026-12-25"})
    d = api.get("/api/mine").json()["data"]
    a, b = d["positions"]
    assert a["note"] == "第一笔"                                                             # 页面上“撤销删除”要靠它把备注带回来
    # 200 × 19.46 = 3892；卖出费用：佣金 5 + 印花税 1.95 + 过户费 0.04 = 6.99
    assert (a["market_value"], a["pnl"], a["today_pnl"], a["sell_fee"], a["net_if_sold"]) == (3892.0, -108.0, -138.0, 6.99, 3885.01)
    assert a["pnl_pct"] == pytest.approx(19.46 / 20 - 1)
    assert b["today_pnl"] == b["pnl"] == 18.0                                               # 当天买的，当天盈亏从买入价算，不是从昨收算
    assert d["totals"] == {"market_value": 5610.0, "cost": 5700.0, "pnl": -90.0, "today_pnl": -120.0, "pnl_pct": pytest.approx(-90 / 5700)}


def test_mine_without_quotes_leaves_blanks(api):
    api.post("/api/positions", json={"symbol": "603005", "shares": 200, "cost": 20.0})
    api.net["down"] = True
    d = api.get("/api/mine").json()["data"]
    assert d["positions"][0]["price"] is None and d["positions"][0]["pnl"] is None and d["totals"]["market_value"] == 0 and d["totals"]["pnl_pct"] is None
    assert "暂时取不到" in d["error"]


def test_paper_preview_only_calculates(api, monkeypatch):
    from app.services import paper
    seen = {}
    monkeypatch.setattr(paper, "preview", lambda s, side, shares, order_type="market", limit_price=None: seen.update(a=(s, side, shares, order_type, limit_price)) or {"ok": True}, raising=False)
    assert api.post("/api/paper/preview", json={"symbol": "603005", "side": "buy", "shares": 100}).json()["data"] == {"ok": True}
    assert seen["a"] == ("603005", "buy", 100.0, "market", None)
    assert api.post("/api/paper/preview", json={"symbol": "603005", "side": "hold", "shares": 100}).status_code == 422


def test_no_personal_paths_in_messages():
    """仓库是公开的：代码里不能带本机路径。"""
    from pathlib import Path
    for f in (routes.__file__, finder.__file__, plain.__file__, factors.__file__, __file__):
        assert not re.search(r"/Users/(?!\(\?)[a-z]", Path(f).read_text(encoding="utf-8")), f


def test_screen_tech_check_not_limited_by_top(monkeypatch):
    """技术面检查的只数由 top_k 决定，不能被“显示几只”提前截断。"""
    from app.api import routes
    n = 20
    spot = pl.DataFrame({"symbol": [f"{600100 + i}" for i in range(n)]})
    monkeypatch.setattr(routes.provider, "get_spot", lambda *a, **k: (spot, provider.Meta("测试", "")))
    monkeypatch.setattr(routes.fundamentals, "cached_snapshot", lambda: None)
    monkeypatch.setattr(routes.factors, "prepare", lambda df, *a, **k: df.with_columns(name=pl.col("symbol")))
    monkeypatch.setattr(routes.factors, "missing_note", lambda *a: ([], None))
    monkeypatch.setattr(routes.factors, "score", lambda df, *a: df)
    checked = []
    monkeypatch.setattr(routes.provider, "get_kline", lambda s, *a, **k: (checked.append(s), None))
    monkeypatch.setattr(routes.factors, "technical_check", lambda *a: {"pass": True})
    out = routes._screen(routes.ScreenReq(filters=[], weights={"pe_ttm": 1}, top=5, tech={"ma_bull": True, "top_k": 12}))
    assert len(checked) == 12 and len(out["rows"]) == 5


def test_low_budget_does_not_claim_missing_data(api):
    """预算很低只剩一只，碰巧它没有市净率时，不能说成“市净率现在没有数据”。"""
    put_spot([company("600001", "便宜但缺市净率", 1.6, pb=None), company("600002", "正常", 30.0), company("600003", "也正常", 50.0)])
    d = api.post("/api/finder", json={"style": "value", "budget": 200}).json()["data"]
    assert d["universe"] == 1 and "没有数据" not in (d["warning"] or "")
