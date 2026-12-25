"""把一只股票的数据翻译成普通人能看懂的几句话。

只描述“已经发生的事实”和“当前状态”，不给买卖结论、不预测涨跌。
每条都是纯函数计算出来的，数字可在专业模式里核对；数据缺失时直说“没有数据”，不猜。
"""
from __future__ import annotations

import math

import polars as pl

LEVELS = ("good", "neutral", "warn", "none")      # 仅用于配色：好 / 一般 / 要小心 / 没数据


def _item(key: str, question: str, answer: str, detail: str, level: str) -> dict:
    assert level in LEVELS
    return {"key": key, "question": question, "answer": answer, "detail": detail, "level": level}


def _num(x) -> bool:
    return x is not None and isinstance(x, (int, float)) and math.isfinite(x)


def trend(close: list[float]) -> dict:
    q = "最近是涨还是跌？"
    if len(close) < 61:
        return _item("trend", q, "上市时间太短，还看不出来", f"只有 {len(close)} 个交易日的数据。", "none")
    r20, r60 = close[-1] / close[-21] - 1, close[-1] / close[-61] - 1

    def word(r, flat):
        return "基本没动" if abs(r) < flat else f"涨了 {r:.0%}" if r > 0 else f"跌了 {-r:.0%}"
    if r20 > 0.03 and r60 > 0.05:
        ans = "最近一直在涨"
    elif r20 < -0.03 and r60 < -0.05:
        ans = "最近一直在跌"
    elif r20 > 0.03 and r60 < -0.05:
        ans = "之前跌得多，最近一个月有所回升"
    elif r20 < -0.03 and r60 > 0.05:
        ans = "之前涨得多，最近一个月有所回落"
    else:
        ans = "最近没有明显方向"
    return _item("trend", q, ans, f"近 1 个月{word(r20, .01)}，近 3 个月{word(r60, .01)}。过去涨跌不代表接下来会怎样。", "neutral")


def bumpiness(close: list[float]) -> dict:
    q = "波动大吗？最坏亏过多少？"
    c = close[-251:]
    if len(c) < 121:
        return _item("risk", q, "数据太少，无法判断", f"只有 {len(c)} 个交易日的数据。", "none")
    rets = [math.log(b / a) for a, b in zip(c, c[1:])]
    mean = sum(rets) / len(rets)
    vol = math.sqrt(sum((x - mean) ** 2 for x in rets) / (len(rets) - 1)) * math.sqrt(252)
    peak, mdd = c[0], 0.0
    for x in c:
        peak = max(peak, x)
        mdd = min(mdd, x / peak - 1)
    ans, level = ("波动很大", "warn") if vol >= 0.45 else ("波动中等", "neutral") if vol >= 0.25 else ("波动较小", "good")
    left = round(10000 * (1 + mdd) / 100) * 100
    return _item("risk", q, ans, f"近一年里，如果在最高点买入 1 万元，最惨时只剩约 {left:,} 元（跌 {-mdd:.0%}）。", level)


def valuation(pe: float | None, market_pe: list[float] | None = None) -> dict:
    q = "现在的价格贵吗？"
    if not _num(pe) or pe == 0:
        return _item("value", q, "没有市盈率数据", "数据源没有返回，无法判断。", "none")
    if pe < 0:
        return _item("value", q, "公司在亏损，没法用利润衡量贵不贵", "市盈率是负数，说明最近一年没赚到钱。", "warn")
    base = f"市盈率 {pe:.0f}：按现在的利润，要约 {pe:.0f} 年才能赚回买入价。"
    pos = [x for x in (market_pe or []) if _num(x) and x > 0]
    if len(pos) < 500:
        return _item("value", q, f"市盈率 {pe:.0f}", base + "暂时没有全市场数据可以对比。", "neutral")
    rank = sum(x < pe for x in pos) / len(pos)
    ans, level = ("比多数公司贵", "warn") if rank >= 0.7 else ("比多数公司便宜", "neutral") if rank <= 0.3 else ("不算贵也不算便宜", "neutral")
    return _item("value", q, ans, base + f"比 {rank:.0%} 的盈利公司更贵。便宜不一定好，可能是大家不看好它的将来。", level)


def business(f: dict | None) -> dict:
    q = "公司赚钱吗？"
    if not f or not _num(f.get("roe")):
        return _item("business", q, "没有最新财报数据", "可在专业模式的“多因子选股”页下载基本面数据。", "none")
    roe, py = f["roe"], f.get("profit_yoy")
    period = str(f.get("report_period") or "")[:10]
    grow = ""
    if _num(py):
        grow = "，利润和去年同期差不多" if abs(py) < 2 else f"，利润比去年同期{'多' if py >= 0 else '少'}了 {abs(py):.0f}%"
        if py > 300:
            grow += "（去年基数很低，这种增速很难持续）"
    if roe < 0:
        ans, level = "在亏损", "warn"
        trend_ = "" if not _num(py) else "，不过亏得比去年同期少" if py >= 0 else "，情况比去年同期更差"
        detail = "今年以来没赚到钱，股东的钱在减少" + trend_
    else:
        if _num(py) and py <= -20:
            ans, level = "赚钱，但利润在明显下滑", "warn"
        elif roe >= 10 and (not _num(py) or py > -5):
            ans, level = "赚钱能力不错", "good"
        else:
            ans, level = "赚钱，但不算突出", "neutral"
        detail = f"今年以来，股东每投入 100 元，公司赚了约 {roe:.1f} 元" + grow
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
    items = [business(fund), valuation(pe, market_pe), trend(close), bumpiness(close), signal_value(analysis)]
    losing = items[0]["answer"] == "在亏损"
    warns = [i for i in items if i["level"] == "warn" and not (losing and i["key"] == "value" and _num(pe) and pe < 0)]
    goods = [i for i in items if i["level"] == "good"]
    def says(i):
        return ("价格" if i["key"] == "value" and i["answer"].startswith("比") else "") + i["answer"].replace("，但", "但").replace("在亏损", "公司在亏损", 1 if i["key"] == "business" else 0)
    parts = []
    if goods:
        parts.append("还不错的地方：" + "、".join(says(i) for i in goods))
    if warns:
        parts.append("要小心的地方：" + "、".join(says(i) for i in warns))
    return {"headline": "；".join(parts) + "。" if parts else "各方面都比较普通，没有特别突出的好处或风险。",
            "items": items, "date": str(bars["date"][-1]),
            "line": {"date": [str(d) for d in bars["date"].tail(250).to_list()], "close": close[-250:]},
            "note": "这里只说已经发生的事，不预测涨跌，也不是买卖建议。"}


# ---------------------------------------------------------------------------
# 每日最火：解读 + 历史涨跌次数
# ---------------------------------------------------------------------------
def explain_hot(row: dict, zt: dict | None = None, at_limit: bool = False) -> dict:
    """为什么火、要小心什么。只用行情事实，不猜测消息面原因。"""
    why, care = [], []
    chg, amt, turn, c20 = row.get("pct_chg"), row.get("amount"), row.get("turnover_rate"), row.get("chg_20d")
    if zt:
        n = int(zt.get("连板数") or 1)
        why.append(f"已经连续 {n} 天涨停" if n >= 2 else "当天涨停")
        if zt.get("所属行业"):
            why.append(f"属于{zt['所属行业']}行业")
        care.append("涨停时通常买不进去，等能买到时往往已经涨过了")
    elif at_limit:
        why.append(f"当天涨停（涨 {chg:.1f}%）")
        care.append("涨停时通常买不进去，等能买到时往往已经涨过了")
    elif _num(chg) and abs(chg) >= 3:
        why.append(f"当天大{'涨' if chg > 0 else '跌'} {abs(chg):.1f}%")
    if _num(amt) and amt >= 1e9:
        why.append(f"一天成交了 {amt / 1e8:.0f} 亿元，买卖的人很多")
    if not why:
        why.append("当天价格变化不大，主要是搜索和讨论的人多")
    if _num(turn) and turn >= 15:
        care.append(f"一天就有 {turn:.0f}% 的流通股换了手，短线资金很多，容易大起大落")
    if _num(c20) and c20 >= 30:
        care.append(f"一个月已经涨了 {c20:.0f}%，现在买是接在高位")
    px = row.get("price")
    if _num(px) and px < 1:
        care.append(f"股价只有 {px:.2f} 元，连续 20 个交易日低于 1 元会被强制退市")
    elif _num(px) and px < 1.5:
        care.append(f"股价只有 {px:.2f} 元，离 1 元的退市线不远")
    if _num(row.get("pe_ttm")) and row["pe_ttm"] < 0:
        care.append("公司目前在亏损")
    if "ST" in (row.get("name") or ""):
        care.append("这是风险警示股，有退市风险")
    return {"why": "；".join(why) + "。", "care": "；".join(care) + "。" if care else "没有特别突出的异常，但热门股的波动通常比平时大。"}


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
        return {"n": 0, "verdict": "none", "text": "上市时间太短，没有足够的历史可以数。"}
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
    out = {"horizon": h, "base_n": len(base), "base_rate": b_rate}
    usual = f"平常随便哪天买，拿 {h} 天，10 次里约有 {b_rate * 10:.0f} 次是涨的"
    if mask is None:
        return {**out, "n": 0, "verdict": "same", "text": f"这天的走势很平常，没有特别之处。{usual}。"}
    x = fwd[_non_overlapping(np.where(mask & ok)[0], h)]
    k, m = int((x > 0).sum()), len(x)
    out.update({"n": m, "up": k, "like": like, "mean": float(x.mean()) if m else None})
    if m < 20:
        return {**out, "verdict": "none", "text": f"过去“{like}”只有 {m} 次能算进来，次数太少，说明不了什么。{usual}。"}
    se = math.sqrt(x.var(ddof=1) / m + base.var(ddof=1) / len(base))
    t = float((x.mean() - base.mean()) / se) if se > 0 else 0.0
    out["t"] = t
    head = f"过去“{like}”之后第二天买入、拿 {h} 天：{m} 次里涨了 {k} 次、跌或平 {m - k} 次，平均{'赚' if x.mean() >= 0 else '亏'} {abs(x.mean()):.1%}（没扣手续费）。{usual}。"
    if abs(t) < 2:
        return {**out, "verdict": "same", "text": head + "两者差不多，看不出更容易涨。"}
    word = "好一些" if t > 0 else "差一些"
    return {**out, "verdict": "better" if t > 0 else "worse", "text": head + f"过去这种时候比平常{word}，但只是历史，不保证这次也一样。"}
