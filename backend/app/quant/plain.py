"""把一只股票的数据翻译成普通人能看懂的几句话。

只描述“已经发生的事实”和“当前状态”，不给买卖结论、不预测涨跌。
每条都是纯函数计算出来的，数字可在专业模式里核对；数据缺失时直说“没有数据”，不猜。
"""
from __future__ import annotations

import math
import unicodedata
from datetime import date

import polars as pl

from . import rules

LEVELS = ("good", "neutral", "warn", "none")      # 仅用于配色：好 / 一般 / 要小心 / 没数据


def _item(key: str, question: str, answer: str, detail: str, level: str) -> dict:
    assert level in LEVELS
    return {"key": key, "question": question, "answer": answer, "detail": detail, "level": level}


def _num(x) -> bool:
    return x is not None and isinstance(x, (int, float)) and math.isfinite(x)


# ---------------------------------------------------------------------------
# 各页面共用：显示名称、涨跌颜色、涨跌停标签、有没有权限买、买一手的账
# ---------------------------------------------------------------------------
def tidy_name(name: str | None) -> str:
    """交易所名称里有补位空格和全角字母（“万  科Ａ”“深 赛 格”），显示时整理成“万科A”“深赛格”。"""
    return "".join(unicodedata.normalize("NFKC", str(name or "")).split())


def tone_of(pct: float | None) -> str:
    """涨 up / 跌 down / 平 flat；没有数据、或四舍五入后是 0.00% 都算 flat。"""
    if not _num(pct) or round(pct, 2) == 0:
        return "flat"
    return "up" if pct > 0 else "down"


def _row_date(row: dict) -> date:
    try:
        return date.fromisoformat(str(row.get("quote_date") or row.get("date"))[:10])
    except ValueError:
        return date.today()


def _limits(row: dict) -> tuple[float, float] | None:
    """这一行适用的 (涨停价, 跌停价)。优先用交易所给的；给的是 −1 或 0 表示当天不设涨跌幅，返回 (∞, 0)；
    行情源没带这两列时用昨收推算；连昨收都没有就返回 None，表示不知道。"""
    up, down = row.get("limit_up"), row.get("limit_down")
    if _num(up) and _num(down):
        return (up, down) if up > 0 and down > 0 else (math.inf, 0.0)
    code, name, prev = str(row.get("symbol") or ""), row.get("name") or "", row.get("prev_close")
    if rules.is_new_no_limit(name):
        return math.inf, 0.0
    if not _num(prev) and _num(row.get("price")) and _num(row.get("change")):
        prev = round(row["price"] - row["change"], 2)
    if not code or not _num(prev) or prev <= 0:
        return None
    return rules.limit_prices(prev, rules.limit_pct(code, _row_date(row), name=name), code)


def tag_of(row: dict) -> str | None:
    """涨停 / 跌停 / 停牌 / 新股，都不是返回 None。row 为全市场快照或实时报价的一行。"""
    px, vol, susp = row.get("price"), row.get("volume"), row.get("suspended")
    if susp or (susp is None and _num(vol) and vol <= 0):
        return "停牌"
    lim = _limits(row)
    if lim and _num(px):
        if px >= lim[0] - 0.001:
            return "涨停"
        if px <= lim[1] + 0.001:
            return "跌停"
    return "新股" if rules.is_new_no_limit(row.get("name")) else None


BOARD_ASSETS = {"创业板": 10, "科创板": 50, "北交所": 50}      # 开通权限要求的日均资产（万元），另外都要求两年交易经验


def buyable(code: str, name: str | None, boards: list[str] | None) -> tuple[bool, str]:
    """按用户已开通的板块判断有没有权限买，并用一句话说明原因。只说权限，不评价该不该买。"""
    board, name = rules.board_of(code), tidy_name(name)
    if board == "其他":
        return False, "这不是沪深北的 A 股，这里按买不了处理"
    if "退" in name:
        return False, "已进入退市整理期，过后就会从交易所摘牌；要有两年交易经验和 50 万元资产才能买，这里按买不了处理，以券商为准"
    if board not in (boards or ["主板"]):
        return False, f"{board}要单独开通：一般要满两年交易经验，并且开通前 20 个交易日账户平均有 {BOARD_ASSETS[board]} 万元，以券商为准" \
            if board in BOARD_ASSETS else f"你的设置里没有开通{board}"
    if "ST" in name:
        return True, "风险警示股：第一次买之前要在券商签一份风险揭示书，以券商为准"
    return True, "沪深主板，有普通股票账户就有权限" if board == "主板" else f"你的设置里已开通{board}"


def penny_note(price: float | None, code: str) -> str | None:
    """股价太低的退市风险。"""
    if not _num(price) or not 0 < price < 1.5:
        return None
    if price >= 1:
        return f"股价只有 {price:.2f} 元，离 1 元的退市线不远"
    return f"股价只有 {price:.2f} 元，" + ("长时间低于 1 元会被强制退市" if rules.board_of(code) == "北交所" else "连续 20 个交易日低于 1 元会被强制退市")


def status_notes(name: str | None, price: float | None, code: str) -> list[str]:
    """不管公司好不好，都必须先知道的几件事：退市、ST、股价低于 1 元、刚上市。"""
    name = name or ""
    out = ["已进入退市整理期，过后就会从交易所摘牌"] if "退" in name else ["这是风险警示股（ST），有退市风险"] if "ST" in name else []
    if rules.is_new_no_limit(name):
        out.append("刚上市的几天没有涨跌停限制，价格可能大起大落")
    return out + [x for x in [penny_note(price, code)] if x]


def _cents(x: float) -> int:
    return round(x * 100)


def _yuan(x: float) -> str:
    """金额写法：大数用千分位、不带小数；100 元以下保留到分，去掉多余的 0。"""
    return f"{x:,.0f}" if abs(x) >= 100 else f"{x:.2f}".rstrip("0").rstrip(".")


def cost_card(price: float | None, code: str, name: str | None, on: date, budget: float | None = None) -> dict | None:
    """买一手要多少钱、涨到多少才回本、碰上跌停亏多少、预算能买几手。没有价格时返回 None。

    全程用“分”做整数计算。回本价是逐分往上试出来的：在这个价格卖出，扣掉卖出费用后，
    收回的钱第一次不少于买入总花费。"""
    if not _num(price) or price <= 0:
        return None
    lot, p0 = rules.lot_size(code), _cents(price)

    def fee(cents: int, side: str, shares: int) -> int:
        return _cents(rules.trade_fees(cents / 100, side, on, code=code, shares=shares).total)
    amount = p0 * lot
    buy_fee, sell_fee = fee(amount, "buy", lot), fee(amount, "sell", lot)
    spent, p = amount + buy_fee, p0
    while p * lot - fee(p * lot, "sell", lot) < spent:
        p += 1
    limit = None if rules.is_new_no_limit(name) else rules.limit_pct(code, on, name=name)
    loss = None if limit is None else (p0 - _cents(rules.limit_prices(price, limit, code)[1])) * lot
    lots = None
    if _num(budget) and budget > 0:
        b = _cents(budget)
        lots = b // amount
        while lots and lots * amount + fee(lots * amount, "buy", lots * lot) > b:
            lots -= 1
    text = f"买一手（{lot} 股）要 {_yuan(amount / 100)} 元，一买一卖手续费约 {_yuan(round((buy_fee + sell_fee) / 100, 1))} 元，" \
           f"涨到 {p / 100:.2f} 元（涨 {(p / p0 - 1) * 100:.1f}%）才回本。"
    text += "刚上市的几天没有涨跌停限制，一天亏多少没有底。" if loss is None else \
        f"买完碰上一个跌停（跌 {limit:.0%}），一手就少了约 {_yuan(loss / 100)} 元。"
    if lots is not None:
        text += f"你的预算 {_yuan(budget)} 元，最多买 {lots} 手。" if lots else f"你的预算 {_yuan(budget)} 元，不够买一手。"
    return {"lot": lot, "amount": amount / 100, "buy_fee": buy_fee / 100, "sell_fee": sell_fee / 100,
            "breakeven_price": p / 100, "breakeven_pct": p / p0 - 1, "day_limit_pct": limit,
            "day_max_loss": None if loss is None else loss / 100, "budget": budget if lots is not None else None,
            "affordable_lots": lots, "text": text,
            "note": f"佣金按万分之 {rules.SETTINGS.fee.commission_rate * 1e4:g}、每笔最低 {rules.SETTINGS.fee.min_commission:g} 元估算，实际以你的券商为准。"}


def report_words(period, today: date | None = None) -> tuple[str, str]:
    """财报覆盖的时间和对比对象：2026-09-30 → (“今年前 9 个月”, “去年同期”)。跨年之后要改口，不能还说“今年”。"""
    try:
        d = date.fromisoformat(str(period)[:10])
    except ValueError:
        return "最近一期财报里", "前一年同期"
    ago = (today or date.today()).year - d.year
    y = {0: "今年", 1: "去年"}.get(ago, f"{d.year} 年")
    return y + ("全年" if d.month == 12 else f"前 {d.month} 个月"), "去年同期" if ago == 0 else "前一年同期"


def _short(n: int) -> str:
    return f"只有 {n} 个交易日的数据。" if n else "今天是上市第一天，还没有历史走势。"


def trend(close: list[float]) -> dict:
    q = "最近是涨还是跌？"
    if len(close) < 61:
        return _item("trend", q, "上市时间太短，还看不出来", _short(len(close)), "none")
    r20, r60 = close[-1] / close[-21] - 1, close[-1] / close[-61] - 1
    off, back = close[-1] / max(close[-21:]) - 1, close[-1] / min(close[-21:]) - 1       # 离近一个月最高、最低的收盘价有多远

    def word(r, flat):
        return "基本没动" if abs(r) < flat else f"涨了 {r:.0%}" if r > 0 else f"跌了 {-r:.0%}"
    more = ""
    if off <= -0.1 and r20 > -0.03:                       # 和一个月前比没跌，其实是冲高之后掉下来的
        ans, more = "涨上去后又跌下来不少", f"，现在比近 1 个月的最高收盘价低 {-off:.0%}"
    elif back >= 0.1 and r20 < 0.03:
        ans, more = "跌下去后又涨回来一些", f"，现在比近 1 个月的最低收盘价高 {back:.0%}"
    elif r20 > 0.03 and r60 > 0.05:
        ans = "最近一直在涨"
    elif r20 < -0.03 and r60 < -0.05:
        ans = "最近一直在跌"
    elif r20 > 0.03 and r60 < -0.05:
        ans = "之前跌得多，最近一个月有所回升"
    elif r20 < -0.03 and r60 > 0.05:
        ans = "之前涨得多，最近一个月有所回落"
    elif abs(r20) > 0.05:
        ans = f"最近一个月在{'涨' if r20 > 0 else '跌'}"
    elif abs(r60) > 0.1:
        ans = f"之前{'涨' if r60 > 0 else '跌'}了不少，最近一个月没怎么动"
    else:
        ans = "最近没有明显方向"
    return _item("trend", q, ans, f"近 1 个月{word(r20, .01)}，近 3 个月{word(r60, .01)}{more}。过去涨跌不代表接下来会怎样。", "neutral")


def bumpiness(close: list[float]) -> dict:
    q = "波动大吗？最坏亏过多少？"
    c = close[-251:]
    if len(c) < 121:
        return _item("risk", q, "数据太少，无法判断", _short(len(c)), "none")
    rets = [math.log(b / a) for a, b in zip(c, c[1:])]
    mean = sum(rets) / len(rets)
    vol = math.sqrt(sum((x - mean) ** 2 for x in rets) / (len(rets) - 1)) * math.sqrt(252)
    peak, mdd = c[0], 0.0
    for x in c:
        peak = max(peak, x)
        mdd = min(mdd, x / peak - 1)
    if vol >= 0.45:
        ans, level = "波动很大", "warn"
    elif mdd <= -0.5:                                     # 每天动得不算多，但一路跌下来也能亏掉一半：不能只说“波动中等”
        ans, level = "近一年从高点跌掉过一半以上", "warn"
    elif vol >= 0.25 or mdd <= -0.3:
        ans, level = "波动中等", "neutral"
    else:
        ans, level = "波动较小", "good"
    left = round(10000 * (1 + mdd) / 100) * 100
    return _item("risk", q, ans, f"近一年里，如果在最高点买入 1 万元，最惨时只剩约 {left:,} 元（跌 {-mdd:.0%}）。", level)


def valuation(pe: float | None, market_pe: list[float] | None = None) -> dict:
    q = "现在的价格贵吗？"
    if not _num(pe) or pe == 0:
        return _item("value", q, "没有市盈率数据", "数据源没有返回，无法判断。", "none")
    if pe < 0:
        return _item("value", q, "最近一年合计亏损，没法用利润衡量贵不贵", "市盈率是负数，说明最近 12 个月加起来没赚到钱。", "warn")
    if pe < 3:
        return _item("value", q, "市盈率低得不正常，不能当成便宜", f"市盈率只有 {pe:.1f}。多半是有一笔一次性的收入（比如卖资产、债务重组）把利润撑高了，明年不一定还有。", "warn")
    base = f"市盈率 {pe:.0f}：按最近一年的利润，要约 {pe:.0f} 年才能赚回买入价。"
    pos = [x for x in (market_pe or []) if _num(x) and x > 0]
    if len(pos) < 500:
        return _item("value", q, f"市盈率 {pe:.0f}", base + "暂时没有全市场数据可以对比。", "neutral")
    rank = sum(x < pe for x in pos) / len(pos)
    ans, level = ("比多数公司贵", "warn") if rank >= 0.7 else ("比多数公司便宜", "neutral") if rank <= 0.3 else ("不算贵也不算便宜", "neutral")
    return _item("value", q, ans, base + f"比 {rank:.0%} 的盈利公司更贵。便宜不一定好，可能是大家不看好它的将来。", level)


def business(f: dict | None, today: date | None = None) -> dict:
    q = "公司赚钱吗？"
    if f is None:
        return _item("business", q, "还没有下载财报", "到“找股票”里选一次“赚钱能力强”，就会自动下载全市场的财报。", "none")
    if not _num(f.get("roe")):
        return _item("business", q, "查不到这家公司的财报", "数据源里没有。刚上市的公司常会这样，过些日子再看。", "none")
    roe, py = f["roe"], f.get("profit_yoy")
    period = str(f.get("report_period") or "")[:10]
    when, before = report_words(period, today)
    grow = ""
    if _num(py):
        grow = f"，利润和{before}差不多" if abs(py) < 2 else f"，利润比{before}{'多' if py >= 0 else '少'}了 {abs(py):.0f}%"
        if py > 300:
            grow += "（前一年基数很低，这种增速很难持续）"
    if roe < 0:
        ans, level = "在亏损", "warn"
        trend_ = "" if not _num(py) else f"，不过情况比{before}好一些" if py >= 0 else f"，情况比{before}更差"
        detail = f"{when}没赚到钱，股东的钱在减少" + trend_
    else:
        if _num(py) and py <= -20:
            ans, level = "赚钱，但利润在明显下滑", "warn"
        elif roe >= 10 and (not _num(py) or py > -5):
            ans, level = "赚钱能力不错", "good"
        else:
            ans, level = "赚钱，但不算突出", "neutral"
        detail = f"{when}，股东每投入 100 元，公司赚了约 {roe:.1f} 元" + grow
    return _item("business", q, ans, detail + (f"（财报截至 {period}）。" if period else "。"), level)


def signal_value(analysis: dict) -> dict:
    """最近触发的技术信号，历史上到底有没有用。"""
    q = "技术指标有参考价值吗？"
    act = [a for a in analysis.get("active", []) if a.get("kind") in ("buy", "sell")]
    if not act:
        return _item("signal", q, "最近没有触发信号", "最近 3 个交易日，各项技术指标都没有特别的动静。", "neutral")
    names = "、".join(a["name"] for a in act)
    useful = [a["name"] for a in act
              if (((a.get("history") or {}).get("by_horizon") or {}).get("10") or {}).get("signal", {}).get("significant")]
    if useful:
        return _item("signal", q, "有信号，历史上略有差别，但别太当真",
                     f"最近触发：{names}。其中 {'、'.join(useful)} 过去在这只股票上和平常日子有差别，但同时检验很多指标时，偶尔出现一个是正常的。", "neutral")
    tested = any((((a.get("history") or {}).get("by_horizon") or {}).get("10") or {}).get("signal", {}).get("n") for a in act)
    if not tested:
        return _item("signal", q, "有信号，但历史太少，验证不了", f"最近触发：{names}。这只股票过去的样本不够，不知道它灵不灵。", "none")
    return _item("signal", q, "有信号，但过去并不灵", f"最近触发：{names}。在这只股票的历史上，出现它之后的表现和随便挑一天没有明显区别。", "neutral")


def summarize(bars: pl.DataFrame, analysis: dict, pe: float | None, market_pe: list[float] | None, fund: dict | None) -> dict:
    close = [float(x) for x in bars["close"].to_list() if x is not None]
    young = len(close) < 61
    sig = _item("signal", "技术指标有参考价值吗？", "数据太少，算不出来", _short(len(close)), "none") if young else signal_value(analysis)
    items = [business(fund), valuation(pe, market_pe), trend(close), bumpiness(close), sig]
    losing = items[0]["answer"] == "在亏损"
    warns = [i for i in items if i["level"] == "warn" and not (losing and i["key"] == "value" and _num(pe) and pe < 0)]
    goods = [i for i in items if i["level"] == "good"]

    def says(i):                                          # 放进一句话里时只留前半句，不然顿号和逗号混在一起读不顺
        s = i["answer"].replace("，但", "但").split("，")[0]
        return "公司在亏损" if s == "在亏损" else "价格" + s if s.startswith("比") else s
    parts = []
    if goods:
        parts.append("还不错的地方：" + "、".join(says(i) for i in goods))
    if warns:
        parts.append("要小心的地方：" + "、".join(says(i) for i in warns))
    if young:
        parts.append("上市没多久，能看的数据还很少")
    return {"headline": "；".join(parts) + "。" if parts else "各方面都比较普通，没有特别突出的好处或风险。",
            "items": items, "date": str(bars["date"][-1]) if len(bars) else None,       # 第一天上市的股票还没有历史
            "line": {"date": [str(d) for d in bars["date"].tail(250).to_list()], "close": close[-250:]},
            "note": "这里只说已经发生的事，不预测涨跌，也不是买卖建议。"}


# ---------------------------------------------------------------------------
# 每日最火：解读 + 历史涨跌次数
# ---------------------------------------------------------------------------
def explain_hot(row: dict, zt: dict | None = None, tag: str | None = None) -> dict:
    """为什么火、要小心什么。只用行情事实，不猜测消息面原因。
    zt 为涨停池里的一行（要和 row 是同一个交易日），tag 为 tag_of(row) 的结果，不传就在这里算。"""
    why, care = [], []
    chg, amt, turn, c20 = (row.get(k) for k in ("pct_chg", "amount", "turnover_rate", "chg_20d"))
    name, px = row.get("name") or "", row.get("price")
    tag = tag or tag_of(row)
    if zt and tag is None and _limits(row) is None:       # 行情里判断不出涨跌停时，才以涨停池为准
        tag = "涨停"
    size = f"{abs(chg):.1f}%" if _num(chg) else ""
    if tag == "涨停":
        n = int((zt or {}).get("连板数") or 1)
        why.append(f"已经连续 {n} 天涨停" if n >= 2 else "当天涨停" + (f"（涨 {size}）" if size else ""))
        if (zt or {}).get("所属行业"):
            why.append(f"属于{zt['所属行业']}行业")
        care.append("涨停时通常买不进去，等能买到时往往已经涨过了")
    elif tag == "跌停":
        why.append("当天跌停" + (f"（跌 {size}）" if size else ""))
        care.append("跌停时想卖也很难卖出去，已经买了的人可能被困住")
    elif tag == "停牌":
        why.append("当天停牌，没有交易")
        care.append("停牌期间不能买也不能卖，恢复交易后价格可能一下子变很多")
    elif tag == "新股":
        first = name.startswith("N")
        if size:
            why.append(f"当天刚上市，比发行价{'高' if chg >= 0 else '低'} {size}" if first else f"上市没几天，当天{'涨' if chg >= 0 else '跌'}了 {size}")
        else:
            why.append("刚上市")
        care.append("刚上市的几天没有涨跌停限制，一天涨跌几十个点都有可能")
    elif _num(chg) and abs(chg) >= 5:
        why.append(f"当天大{'涨' if chg > 0 else '跌'} {size}")
    elif _num(chg) and abs(chg) >= 3:
        why.append(f"当天{'涨' if chg > 0 else '跌'}了 {size}")
    if _num(amt) and amt >= 1e9:
        why.append(f"一天成交了 {amt / 1e8:.0f} 亿元，买卖的人很多")
    if not why:
        why.append("当天价格变化不大，主要是搜索和讨论的人多")
    if _num(turn) and turn >= 15:
        care.append(f"一天就有 {turn:.0f}% 的流通股换了手，短线资金很多，容易大起大落")
    if _num(c20) and tag != "新股":
        if c20 >= 30:
            care.append(f"一个月已经涨了 {c20:.0f}%，现在买是接在高位")
        elif c20 <= -30:
            care.append(f"一个月已经跌了 {-c20:.0f}%，跌得多不等于便宜")
    if penny := penny_note(px, str(row.get("symbol") or "")):
        care.append(penny)
    if _num(row.get("pe_ttm")) and row["pe_ttm"] < 0:
        care.append("公司目前在亏损")
    if "退" in name:
        care.append("已进入退市整理期，过后就会从交易所摘牌")
    elif "ST" in name:
        care.append("这是风险警示股，有退市风险")
    return {"why": "；".join(why) + "。", "care": "；".join(care) + "。" if care else "没有特别突出的异常，但热门股的波动通常比平时大。"}


def day_limits(bars: pl.DataFrame, code: str, name: str | None) -> list[float]:
    """每一天适用的涨跌停幅度，用来剔除“第二天一开盘就涨停、根本买不进”的情况。

    以前哪几天是 ST，免费数据查不到，只知道现在的名称。现在是 ST 的股票，在涨跌幅放宽到 10%（rules.ST_MAIN_BOARD_10PCT）之前先按 5% 算；
    但那一天前后各 60 个交易日里如果出现过超过 5.6% 的涨跌，说明当时还不是 ST，改按普通股票的幅度。"""
    days = bars["date"].to_list()
    lim = [rules.limit_pct(code, d, name=name) for d in days]
    if "ST" not in (name or ""):
        return lim
    c = bars["close"].to_list()
    big = [0] + [int(abs(b / a - 1) > 0.056) for a, b in zip(c, c[1:])]
    seen = [0]
    for x in big:
        seen.append(seen[-1] + x)
    n = len(days)
    return [rules.limit_pct(code, days[i]) if seen[min(n, i + 61)] - seen[max(0, i - 60)] else lim[i] for i in range(n)]


def year_range(close: list[float], days: list, price: float | None = None, n: int = 250) -> dict | None:
    """近一年（最多 250 个交易日）收盘价的最低、最高，以及现在处在中间什么位置（0 = 最低，1 = 最高）。
    不足 20 天时没有意义，返回 None。"""
    pts = [(float(c), d) for c, d in zip(close[-n:], days[-n:]) if _num(c)]
    if len(pts) < 20:
        return None
    low, high = min(pts, key=lambda x: x[0]), max(pts, key=lambda x: x[0])
    now = price if _num(price) and price > 0 else pts[-1][0]
    pos = (now - low[0]) / (high[0] - low[0]) if high[0] > low[0] else 0.5
    return {"low": low[0], "high": high[0], "low_date": str(low[1]), "high_date": str(high[1]), "pos": min(max(pos, 0.0), 1.0), "n": len(pts)}


def after_similar_days(bars: pl.DataFrame, limits: list[float] | None = None, h: int = 5) -> dict:
    """这只股票过去出现“和最近一天类似的走势”之后，次日开盘买入、拿到第 h 天收盘，涨了几次、跌了几次。

    - bars 用后复权日线；limits 是每天的涨停幅度，次日开盘就涨停（买不进）的情况剔除；
    - 触发样本之间持有期不重叠；与“平常日子”（每 h 天取一次）比较，差异用 Welch t 检验。
    """
    import numpy as np
    from .signals import _non_overlapping
    c, o, v = (bars[k].to_numpy().astype(float) for k in ("close", "open", "volume"))
    n = len(c)
    if n < 250:
        return {"n": 0, "verdict": "none", "up10": None, "base10": None, "text": "上市时间太短，没有足够的历史可以数。"}
    chg = np.full(n, np.nan)
    chg[1:] = c[1:] / c[:-1] - 1
    avg = np.full(n, np.nan)
    cs = np.cumsum(np.insert(v, 0, 0.0))
    avg[20:] = (cs[20:n] - cs[0:n - 20]) / 20             # 前 20 日均量，不含当日
    vr = np.divide(v, avg, out=np.full(n, np.nan), where=avg > 0)
    if chg[-1] >= 0.05:
        mask, like = chg >= 0.05, "一天大涨 5% 以上"
    elif chg[-1] <= -0.05:
        mask, like = chg <= -0.05, "一天大跌 5% 以上"
    elif vr[-1] >= 2:
        mask, like = vr >= 2, "成交量突然翻倍"
    else:
        mask, like = None, None
    fwd = np.full(n, np.nan)
    fwd[:n - h] = c[h:] / o[1:n - h + 1] - 1
    blocked = np.zeros(n, dtype=bool)
    lim = np.array(limits if limits is not None else [0.10] * n, dtype=float)
    blocked[:-1] = o[1:] / c[:-1] - 1 >= lim[1:] - 0.005   # 次日开盘即涨停，买不进
    ok = ~np.isnan(fwd) & ~blocked
    base = fwd[np.where(ok)[0][::h]]
    b_rate = float((base > 0).mean())
    base10 = int(b_rate * 10 + 0.5)
    out = {"horizon": h, "base_n": len(base), "base_rate": b_rate, "base10": base10, "up10": None}
    usual = f"平常随便哪天买，拿 {h} 天，10 次里约有 {base10} 次是涨的"
    if mask is None:
        return {**out, "n": 0, "verdict": "same", "text": f"这天的走势很平常，没有特别之处。{usual}。"}
    x = fwd[_non_overlapping(np.where(mask & ok)[0], h)]
    k, m = int((x > 0).sum()), len(x)
    out.update({"n": m, "up": k, "like": like, "mean": float(x.mean()) if m else None})
    if m < 20:
        return {**out, "verdict": "none", "text": f"过去“{like}”只有 {m} 次能算进来，次数太少，说明不了什么。{usual}。"}
    out["up10"] = int(k / m * 10 + 0.5)
    se = math.sqrt(x.var(ddof=1) / m + base.var(ddof=1) / len(base))
    t = float((x.mean() - base.mean()) / se) if se > 0 else 0.0
    out["t"] = t
    head = f"过去“{like}”之后第二天买入、拿 {h} 天：{m} 次里涨了 {k} 次、跌或平 {m - k} 次，平均{'赚' if x.mean() >= 0 else '亏'} {abs(x.mean()):.1%}（没扣手续费）。{usual}。"
    if abs(t) < 2:
        return {**out, "verdict": "same", "text": head + "两者差不多，看不出更容易涨。"}
    word = "好一些" if t > 0 else "差一些"
    return {**out, "verdict": "better" if t > 0 else "worse", "text": head + f"过去这种时候比平常{word}，但只是历史，不保证这次也一样。"}
