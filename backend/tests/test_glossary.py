"""大白话词典：结构、长度、禁用词，以及例子里的每个数字都用真实规则代码重新算一遍。"""
import re
from datetime import date, time
from math import comb

import pytest

from app.data import calendar
from app.education.glossary import get_glossary
from app.quant import ml, rules

TODAY = date(2026, 12, 25)   # 词典顶部写明的核实日期
CODES = {"主板": "600000", "创业板": "300001", "科创板": "688001", "北交所": "920001"}
GROUPS = get_glossary()["groups"]
TERMS = {t["id"]: t for g in GROUPS for t in g["terms"]}
IDS = list(TERMS)


def text(term_id: str) -> str:
    t = TERMS[term_id]
    return " ".join(t[k] or "" for k in ("term", "short", "detail", "example", "tip"))


def has(term_id: str, *parts: str) -> None:
    for p in parts:
        assert p in text(term_id), f"{TERMS[term_id]['term']} 里没有“{p}”"


def fee(amount: float, side: str):
    return rules.trade_fees(amount, side, TODAY)


def breakeven(price: float, shares: int) -> float:
    """最低的卖出价（精确到分）：扣掉手续费后，到手的钱不少于当初花的钱。"""
    cost, cents = price * shares + fee(price * shares, "buy").total, round(price * 100)
    while cents * shares / 100 - fee(cents * shares / 100, "sell").total < cost - 1e-9:
        cents += 1
    return cents / 100


# ----------------------------- 结构与文字 -----------------------------
def test_structure():
    g = get_glossary()
    assert set(g) == {"groups", "count"} and 6 <= len(g["groups"]) <= 8
    assert g["count"] == sum(len(x["terms"]) for x in g["groups"]) == len(TERMS) and 38 <= g["count"] <= 45   # 相等说明 id 没有重复
    assert len({x["id"] for x in g["groups"]}) == len(g["groups"]) and len({t["term"] for t in TERMS.values()}) == len(TERMS)
    for x in g["groups"]:
        assert set(x) == {"id", "name", "terms"} and x["name"] and len(x["terms"]) >= 5
        for t in x["terms"]:
            assert set(t) == {"id", "term", "short", "detail", "example", "tip"}
            assert re.fullmatch(r"[a-z][a-z0-9_]*", t["id"])


def test_returns_a_fresh_copy():
    get_glossary()["groups"][0]["terms"][0]["short"] = "被改掉了"
    assert get_glossary()["groups"][0]["terms"][0]["short"] != "被改掉了"


@pytest.mark.parametrize("tid", IDS)
def test_length_and_style(tid):
    t = TERMS[tid]
    for k in ("term", "short", "detail"):
        assert t[k] and t[k] == t[k].strip()
    assert len(t["short"]) <= 30 and not t["short"].endswith("。")
    assert 2 <= t["detail"].count("。") <= 4 and len(t["detail"]) <= 180, "detail 写 2–4 句"
    if t["example"]:
        assert t["example"].startswith(("假如", "真实例子：", "真实数字：")), "虚构的例子必须写明“假如”"
        assert re.search(r"\d", t["example"]) and len(t["example"]) <= 130
        if t["example"].startswith("真实"):
            assert re.search(r"20\d\d 年 \d+ 月 \d+ 日", t["example"]), "真实的例子要写日期"
    assert t["tip"] is None or len(t["tip"]) <= 80


def test_required_topics_are_covered():
    everything = " ".join(text(i) for i in IDS)
    for word in ("一手", "T+1", "涨停", "跌停", "停牌", "佣金", "印花税", "过户费", "回本", "跌 50% 要涨 100%", "市盈率", "市净率", "换手率", "成交额",
                 "大盘指数", "主板", "创业板", "科创板", "北交所", "ST", "1 元退市", "除权除息", "股息率", "财报", "市值", "热搜股", "追高", "荐股骗局",
                 "拉群", "App", "杠杆", "止损", "仓位", "回撤", "复利", "K 线", "均线", "MACD", "量比", "AI 预测", "交易时间"):
        assert word in everything, f"缺少：{word}"


BANNED = ("建议买", "建议卖", "建议", "推荐", "稳赚", "包赚", "必涨", "必跌", "会涨", "会跌", "一定涨", "保证收益", "稳定盈利", "牛股", "黑马",
          "抄底", "上车", "值得买", "可以买入", "目标价", "翻倍机会", "财富自由")


@pytest.mark.parametrize("word", BANNED)
def test_no_advice_or_promise(word):
    assert [TERMS[i]["term"] for i in IDS if word in text(i)] == []


def test_no_private_information():
    everything = " ".join(text(i) for i in IDS)
    assert not re.search(r"/Users/|[A-Za-z]:\\|@|https?://", everything)


# ----------------------------- 手续费与回本 -----------------------------
def test_commission_example():
    assert fee(1000, "buy").commission == 5 and fee(20000, "buy").commission == 5 and fee(20400, "buy").commission > 5
    by_rate = 1000 * 0.00025
    has("commission", "万分之 2.5", f"{by_rate:g} 元", "实际收 5 元", f"{5 / by_rate:g} 倍", "2 万元")


def test_tax_and_transfer_examples():
    assert fee(10000, "sell").stamp_tax == 5 and fee(10000, "buy").stamp_tax == 0
    has("stamp_tax", "万分之五", "印花税是 5 元", "印花税是 0 元", "2023 年 8 月 28 日")
    assert rules.stamp_tax_rate(date(2023, 8, 27), "sell") == 2 * rules.stamp_tax_rate(date(2023, 8, 28), "sell")
    assert fee(10000, "buy").transfer_fee == fee(10000, "sell").transfer_fee == 0.1
    has("transfer_fee", "十万分之一", "0.1 元", "2022 年 4 月 29 日")


def test_breakeven_example():
    one, twenty = breakeven(10, 100), breakeven(10, 2000)
    has("breakeven", f"买入费 {fee(1000, 'buy').total:.2f} 元", f"{one:.2f} 元卖出才不亏", f"要涨 {one / 10 - 1:.1%}",
        f"到 {twenty:.2f} 元就回本", f"只要涨 {twenty / 10 - 1:.1%}")


def test_stop_loss_example():
    sell = 10 * (1 - 0.08) * 100
    cost = fee(1000, "buy").total + fee(sell, "sell").total
    has("stop_loss", "9.2 元", f"亏 {1000 - sell:.0f} 元", f"大约 {round(cost)} 元手续费")


def test_dividend_tax_example():
    has("dividend_tax", "20%", "10%", "扣 20 元", "扣 10 元", "一分不扣")


# ----------------------------- 交易规则 -----------------------------
def test_trading_hours_match_calendar():
    assert calendar.MORNING == (time(9, 30), time(11, 30)) and calendar.AFTERNOON == (time(13, 0), time(15, 0))
    has("trading_hours", "9:30–11:30", "13:00–15:00")


def test_price_limits_match_rules():
    pct = {b: rules.limit_pct(c, TODAY) for b, c in CODES.items()}
    has("price_limit", f"主板股票一天最多涨 {pct['主板']:.0%}", f"创业板和科创板是 {pct['创业板']:.0%}", f"北交所是 {pct['北交所']:.0%}")
    assert pct["创业板"] == pct["科创板"]
    band = {b: "{1:g}–{0:g} 元".format(*rules.limit_prices(10, pct[b], c)) for b, c in CODES.items()}
    has("price_limit", f"主板今天只能在 {band['主板']}", f"创业板和科创板是 {band['创业板']}", f"北交所是 {band['北交所']}")


def test_main_board_st_limit_changed_on_2026_07_06():
    """沪深主板 ST：2026-07-03（周五）还是 5%，2026-07-06（周一）起 10%。来源见 glossary.py 顶部（证监会上海监管局）。"""
    has("price_limit", "以前一天只能涨跌 5%", "2026 年 7 月 6 日起也改成了 10%")
    assert rules.limit_pct(CODES["主板"], TODAY, is_st=True) == 0.10
    assert rules.limit_pct(CODES["主板"], date(2026, 7, 6), is_st=True) == 0.10
    assert rules.limit_pct(CODES["主板"], date(2026, 7, 3), is_st=True) == 0.05


def test_lot_sizes_match_rules():
    assert {b: (rules.lot_size(c), rules.lot_step(c)) for b, c in CODES.items()} == {"主板": (100, 100), "创业板": (100, 100), "科创板": (200, 1), "北交所": (100, 1)}
    has("lot", "一次至少买 100 股", "科创板至少买 200 股", "北交所至少 100 股", f"{25 * rules.lot_size(CODES['主板'])} 元", "3 万元")


def test_code_prefixes_match_rules():
    has("boards", "60、00 是主板，30 是创业板，68 是科创板，92 是北交所")
    for prefix, board in (("600", "主板"), ("603", "主板"), ("000", "主板"), ("002", "主板"), ("300", "创业板"), ("301", "创业板"), ("688", "科创板"), ("920", "北交所")):
        assert rules.board_of(prefix + "001") == board


def test_new_stock_days_match_rules():
    listed = date(2026, 12, 1)
    free = {b: sum(rules.ipo_no_limit(c, listed, TODAY, i) for i in range(10)) for b, c in CODES.items()}
    assert free == {"主板": 5, "创业板": 5, "科创板": 5, "北交所": 1}
    has("new_stock", "头 5 个交易日", "北交所只有第一天", "亏了一半")
    assert rules.is_new_no_limit("N某某") and rules.is_new_no_limit("C某某")


# ----------------------------- 其余算术 -----------------------------
def test_loss_recovery_and_compound():
    for loss, shown in ((0.5, "100%"), (0.1, "11.1%"), (0.2, "25%"), (0.3, "42.9%")):
        assert f"{(1 / (1 - loss) - 1) * 100:.3g}%" == shown
        has("loss_recovery", f"跌 {loss:.0%}", f"要涨 {shown}")
    has("compound", f"{1.1 ** 10:.2f} 万元", f"{10000 * 1.5 * 0.5:.0f} 元", f"{1.1 ** 12:.1f} 倍")
    has("drawdown", f"还多 {1.2 / 1 - 1:.0%}", f"回撤是 {1 - 1.2 / 1.5:.0%}")


def test_position_and_leverage():
    has("position", f"亏 {3000 * 0.2:.0f} 元", f"总钱数的 {3000 * 0.2 / 10000:.0%}", f"亏 {10000 * 0.2:.0f} 元")
    has("leverage", f"跌 25% 就亏 {20000 * 0.25:.0f} 元", "本金没了一半", "跌 50%，本金全部亏光")


def test_trap_examples():
    has("hot", f"涨了 {1.1 ** 3 - 1:.0%}")
    has("chase_high", f"你亏 {1 - 10 / 13:.0%}")
    has("scam", f"{1.2 ** 12:.1f} 万元", "12386")
    lucky = sum(comb(100, k) for k in range(53, 101)) / 2 ** 100
    assert 0.29 < lucky < 0.33
    has("ai_prediction", "三成机会猜对 53 次或更多", f"{len(ml.MODELS)} 种模型")


def test_company_and_quote_examples():
    has("pe", f"{200 / 10:.0f} 倍")
    has("pb", f"{80 / 100:g} 倍")
    has("roe", f"{15 / 100:.0%}")
    has("dividend_yield", f"{1 / 20:.0%}")
    has("turnover", f"{500 / 10000:.0%}")
    has("market_cap", f"{5 * 100} 亿元", f"{100 * 1} 亿元")
    has("ex_dividend", f"从 {10 - 0.5:g} 元算起")


def test_indicator_examples():
    closes = [10, 10.2, 10.4, 10.2, 10.7]
    has("ma", f"{sum(closes):g} 元", f"{sum(closes) / 5:g} 元")
    has("macd", f"{10.5 - 10.2:.1f} 元")
    has("volume_ratio", f"{2500 / 1000:g}")
    has("win_rate", f"还亏 {3 * 300 - 7 * 100} 元", "胜率 70%")
    has("backtest", f"{round(100 / 2 ** 5)} 个人左右")
