"""帮我挑公司、我的股票、模拟下单前的预览。

挑公司只是“按公开的规则筛选 + 排序”：每条理由和提醒都由当时的真实数值算出来，每种风格都写明缺点，不预测涨跌。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

import polars as pl
from fastapi import APIRouter
from pydantic import BaseModel, Field

from ..config import CN_TZ
from ..data import cache, fundamentals, provider
from ..data.cache import now_cn
from ..db import get_db
from ..quant import factors, plain, rules
from ..services import settings
from .routes import _err, is_first_day, load_ready, value_position, wrap

router = APIRouter(prefix="/api")

FUND_MAX_AGE = timedelta(days=7)       # 财报按季度披露，全市场截面一周更新一次就够

STYLES = {
    "quality": {"name": "赚钱能力强", "icon": "medal", "preset": "quality_growth",
                "plain": "从财报里找：赚钱多、欠债不太重、利润是真收到了现金的公司。",
                "weakness": "只看已经公布的财报，最近几个月的变化看不到；好公司的价格常常也不便宜，买贵了照样会亏。"},
    "value": {"name": "价格便宜", "icon": "tag", "preset": "value", "extra": [{"field": "pe_ttm", "op": ">=", "value": 3}],
              "plain": "和公司的利润、资产相比，股价偏低的公司。",
              "weakness": "便宜往往有原因：可能是大家不看好它以后的生意，也可能会便宜很多年。"},
    "dividend": {"name": "每年分钱多", "icon": "coins", "preset": "dividend",
                 "plain": "最近一年分红多，而且分的钱没有超过赚的钱。",
                 "weakness": "这里只看得到最近一年的分红，以后分不分、分多少都会变。分红那天股价会相应下调，不是白拿的钱；拿不满一个月就卖，分红还要交 20% 的税。"},
    "steady": {"name": "大公司、波动小", "icon": "anchor", "preset": "steady",
               "plain": "市值 500 亿元以上，过去一年股价起伏相对小的公司。",
               "weakness": "过去平稳不等于以后平稳，大公司也会大跌；起伏小，通常涨得也慢。"},
}


def style_info(sid: str) -> dict:
    return {"id": sid, **{k: STYLES[sid][k] for k in ("name", "plain", "weakness", "icon")}}


# ---------------------------------------------------------------------------
# 理由与提醒：每一句都来自这只股票当时的真实数值；没有数值就不说
# ---------------------------------------------------------------------------
def _ok(x) -> bool:
    return isinstance(x, (int, float)) and x == x and abs(x) != float("inf")


def _is_financial(r: dict) -> bool:
    """银行、券商、保险：财报里没有毛利率、负债率又天然很高（2026-12-25 用全市场名单核对过）。"""
    return "gross_margin" in r and r["gross_margin"] is None and _ok(r.get("debt_ratio")) and r["debt_ratio"] >= 60


def _yi(x: float) -> str:
    return f"{x / 1e12:.1f} 万亿" if x >= 1e12 else f"{x / 1e8:,.0f} 亿"


def _when(r: dict) -> tuple[str, str]:
    return plain.report_words(r.get("report_period"), now_cn().date())


def _r_earning(r, ctx):
    if _ok(r.get("roe")) and r["roe"] > 0:
        return f"{_when(r)[0]}，股东每投入 100 元，公司赚了约 {r['roe']:.0f} 元"


def _r_growth(r, ctx):
    g = r.get("profit_yoy")
    if _ok(g) and 5 <= g <= 200:
        return f"利润比{_when(r)[1]}多了 {g:.0f}%"


def _r_debt(r, ctx):
    if _ok(r.get("debt_ratio")) and r["debt_ratio"] <= 60:
        return f"每 100 元家当里，欠别人的约 {r['debt_ratio']:.0f} 元"


def _r_cash(r, ctx):
    if _ok(r.get("ocf_to_eps")) and r["ocf_to_eps"] >= 0.8:
        return f"账面每赚 1 元，经营上实际收进约 {r['ocf_to_eps']:.1f} 元现金"


def _r_pe(r, ctx):
    pe = r.get("pe_ttm")
    if _ok(pe) and pe > 0:
        s = f"市盈率 {pe:.0f}：按最近一年的利润，约 {pe:.0f} 年赚回买入价"
        pos = ctx.get("pe") or []
        if len(pos) >= 500:
            cheaper = sum(x > pe for x in pos) / len(pos)
            if cheaper >= 0.6:
                s += f"，比 {min(cheaper, 0.99):.0%} 的盈利公司便宜"
        return s


def _r_pb(r, ctx):
    pb = r.get("pb")
    if _ok(pb) and 0 < pb < 1:
        return f"股价比账上的家当还低：每 1 元净资产，现在只卖 {pb:.2f} 元"
    if _ok(pb) and 0 < pb <= 2:
        return f"每 1 元净资产，现在卖 {pb:.1f} 元"


def _r_dividend(r, ctx):
    y = r.get("dividend_yield")
    if _ok(y) and y >= 2:
        return f"按最近一年的分红和现在的价格算，每 1 万元大约分到 {y * 100:,.0f} 元（税前）"


def _r_payout(r, ctx):
    p = r.get("payout_ratio")
    if _ok(p) and 0 < p <= 100:
        return f"赚 100 元，分掉约 {p:.0f} 元" + ("，还留了不少" if p <= 60 else "")


def _r_size(r, ctx):
    mv, all_ = r.get("total_mv"), ctx.get("mv") or []
    if _ok(mv) and mv > 0:
        s = f"公司总市值约 {_yi(mv)}元"
        return s + (f"，在 {len(all_):,} 只股票里排第 {sum(x > mv for x in all_) + 1}" if len(all_) >= 500 else "")


def _r_calm(r, ctx):
    x, usual = r.get("range_52w"), ctx.get("range")
    if _ok(x):
        return f"过去一年，最高价只比最低价高 {x:.0f}%" + (f"（一般的股票要高 {usual:.0f}% 左右）" if _ok(usual) and x < usual * 0.7 else "")


REASONS = {"quality": (_r_earning, _r_growth, _r_debt, _r_cash, _r_pe), "value": (_r_pe, _r_pb, _r_earning, _r_dividend),
           "dividend": (_r_dividend, _r_payout, _r_pe, _r_size), "steady": (_r_calm, _r_size, _r_earning, _r_dividend, _r_pe)}


def reasons_for(style: str, r: dict, ctx: dict, n: int = 3) -> list[str]:
    return [t for t in (f(r, ctx) for f in REASONS[style]) if t][:n]


def cautions_for(style: str, r: dict, ctx: dict, n: int = 3) -> list[str]:
    """要小心的地方，按重要程度排序，最多 n 条。"""
    out, g = [], r.get
    tag, y, p, py, c20, c60 = plain.tag_of(r), g("dividend_yield"), g("payout_ratio"), g("profit_yoy"), g("chg_20d"), g("chg_60d")
    if tag == "涨停":
        out.append("当天涨停，通常买不进去")
    elif tag == "跌停":
        out.append("当天跌停，想卖也很难卖出去")
    if _ok(y) and y > 12:
        out.append(f"股息率 {y:.0f}% 高得不正常，多半是一次性的特别分红，或者股价跌了很多，明年不一定还有")
    if _ok(p) and p > 100:
        out.append(f"赚 100 元却分掉约 {p:.0f} 元，很难一直这样分")
    if _ok(g("roe")) and g("roe") < 0:
        out.append(f"{_when(r)[0]}是亏损的")
    if _ok(py) and py <= -10:
        out.append(f"利润比{_when(r)[1]}少了 {min(-py, 999):.0f}%")
    elif _ok(py) and py > 200:
        out.append(f"利润增长 {py:.0f}%，多半是前一年基数太低，这种速度很难持续")
    if _ok(c60) and c60 >= 30:
        out.append(f"近 3 个月已经涨了 {c60:.0f}%，现在买是接在高位")
    elif _ok(c20) and c20 >= 20:
        out.append(f"近 1 个月已经涨了 {c20:.0f}%，现在买是接在高位")
    elif _ok(c60) and c60 <= -20:
        out.append(f"近 3 个月跌了 {-c60:.0f}%，先弄清楚为什么跌")
    if penny := plain.penny_note(g("price"), r["symbol"]):
        out.append(penny)
    if style in ("value", "dividend") and _ok(g("pb")) and 0 < g("pb") < 0.6:
        out.append(f"股价不到净资产的 {int(g('pb') * 10 + 1e-9) + 1} 成，通常是因为很多人不看好它以后的生意")
    if _ok(g("debt_ratio")) and g("debt_ratio") >= 75 and not _is_financial(r):          # 银行、券商、保险的负债率本来就高，提示没有意义
        out.append(f"每 100 元家当里约 {g('debt_ratio'):.0f} 元是欠别人的，负债偏高")
    if _ok(g("turnover_rate")) and g("turnover_rate") >= 15:
        out.append(f"一天就有 {g('turnover_rate'):.0f}% 的流通股换了手，短线资金很多")
    if style in ("quality", "steady") and _ok(g("pe_ttm")) and g("pe_ttm") >= 30:
        out.append(f"市盈率 {g('pe_ttm'):.0f}，价格不算便宜")
    card = plain.cost_card(g("price"), r["symbol"], g("name"), now_cn().date())
    if card and card["breakeven_pct"] >= 0.015:
        out.append(f"一手才 {card['amount']:,.0f} 元，但每笔最低收 5 元佣金：只买一手的话，要涨 {card['breakeven_pct'] * 100:.1f}% 才回本")
    return out[:n]


# ---------------------------------------------------------------------------
# 挑公司
# ---------------------------------------------------------------------------
class FinderReq(BaseModel):
    style: str
    budget: float | None = Field(None, gt=0, le=1e9)       # 不传：用设置里的预算；传 null：不限预算
    limit: int = Field(12, ge=1, le=50)


@router.get("/finder/styles")
def finder_styles():
    return wrap([style_info(k) for k in STYLES], provider.Meta(source="平台自带", fetched_at=now_cn().isoformat(timespec="seconds"), cache="hit"))


def _fund_snapshot() -> tuple[pl.DataFrame | None, provider.Meta | None, bool]:
    """全市场财报截面：有就先用；没有、或超过一周没更新，就放到后台下载（约 1–2 分钟）。"""
    snap = fundamentals.cached_snapshot()
    old = snap is None or now_cn() - datetime.fromisoformat(snap[1].fetched_at) > FUND_MAX_AGE
    busy = old and provider.refresh_in_background("fund_snapshot", lambda: fundamentals.get_snapshot(force=True))
    return (snap[0], snap[1], busy) if snap else (None, None, busy)


def _affordable(r: dict, budget: float) -> bool:
    """连买入手续费一起算，买得起一手。"""
    lot = rules.lot_size(r["symbol"])
    return r["lot_cost"] + rules.trade_fees(r["lot_cost"], "buy", now_cn().date(), code=r["symbol"], shares=lot).total <= budget + 1e-9


@router.post("/finder")
def finder(req: FinderReq):
    if req.style not in STYLES:
        _err(ValueError(f"没有这种风格：{req.style}"))
    style, st = STYLES[req.style], settings.get()
    budget = req.budget if "budget" in req.model_fields_set else st["budget"]
    preset = factors.PRESETS[style["preset"]]
    filters = preset["filters"] + style.get("extra", [])
    base = {"style": style_info(req.style), "rows": [], "total": 0, "universe": 0, "budget": budget, "boards": st["boards"], "note": "", "warning": None}

    errors: list[str] = []
    spot, meta, busy = load_ready("全市场行情", ["spot"], provider.get_spot, errors)
    if spot is None:
        return wrap({**base, "warning": "；".join(errors)}, provider.Meta(source="", fetched_at="", extra={"refreshing": busy}))
    fund, fmeta, fund_busy = _fund_snapshot()
    if req.style == "quality" and fund is None:            # 没有财报就没法判断赚不赚钱，不拿别的数据凑
        meta.extra["refreshing"] = busy or fund_busy
        return wrap({**base, "warning": "挑这类公司要用全市场的财报，本机还没有。" + (
            "已经开始在后台下载，大约 1–2 分钟，下好后再点一次就行。" if fund_busy else "刚才下载失败了，过一分钟再点一次试试。")}, meta)

    everyone = spot.filter((pl.col("price").fill_null(0) > 0) & (pl.col("volume").fill_null(0) > 0))
    df = factors.prepare(spot, boards=st["boards"])
    df = df.filter(~pl.col("name").map_elements(rules.is_new_no_limit, return_dtype=pl.Boolean))       # 刚上市几天的没有可比的历史
    if fund is not None:
        df = df.join(fund, on="symbol", how="left")
    lacking, missing = factors.missing_note(df, preset["weights"], filters)       # 先查缺不缺数据再按预算筛：只剩几只时，碰巧都没有某项不等于没数据
    if budget is not None:
        df = df.filter(pl.col("lot_cost") <= budget)
    universe = len(df)
    picked = factors.score(factors.apply_filters(df, filters), preset["weights"])
    rows = [r for r in picked.to_dicts() if budget is None or _affordable(r, budget)]

    spans = factors.prepare(everyone, exclude_st=False)
    ctx = {"pe": [x for x in everyone["pe_ttm"].to_list() if _ok(x) and x > 0], "mv": [x for x in everyone["total_mv"].to_list() if _ok(x)],
           "range": spans["range_52w"].median() if "range_52w" in spans.columns else None}
    followed = {r[0] for r in get_db().execute("SELECT symbol FROM watchlist")}
    out = [{"symbol": r["symbol"], "name": plain.tidy_name(r["name"]), "price": r["price"], "pct_chg": r["pct_chg"], "tag": plain.tag_of(r),
            "board": rules.board_of(r["symbol"]), "lot_cost": r["lot_cost"], "followed": r["symbol"] in followed,
            "reasons": reasons_for(req.style, r, ctx), "cautions": cautions_for(req.style, r, ctx)} for r in rows[:req.limit]]

    where = "、".join(st["boards"]) + (f"、一手不超过 {plain._yuan(budget)} 元" if budget else "")
    note = f"先按“{where}”留下 {universe:,} 只（已去掉 ST、停牌和刚上市的），其中 {len(rows):,} 只符合这个风格。排在前面只表示更符合规则，不代表接下来会怎样。"
    if req.style == "dividend":
        odd = df.filter(pl.col("dividend_yield") > 12).height
        note += f"股息率超过 12% 的 {odd} 只没有列入：多半是一次性的特别分红，或者股价跌了很多。" if odd else ""
    if req.style == "value":
        odd = df.filter((pl.col("pe_ttm") > 0) & (pl.col("pe_ttm") < 3)).height
        note += f"市盈率低于 3 的 {odd} 只没有列入：多半是一次性的收入把利润撑高了。" if odd else ""
    if fund is not None:
        note += f"财报数据：{fmeta.note}，来自{fmeta.source}。"
    if lacking and busy:
        warning = f"行情里还缺{factors.labels(lacking)}，正在后台更新，几秒后会自动补上。"
    elif missing:
        warning = missing
    elif not rows:
        warning = "没有符合条件的公司。" + ("可以把预算调高一点，或者换一种风格。" if budget else "可以换一种风格。")
    else:
        warning = None
    meta.extra["refreshing"] = busy or (fund_busy and fund is None)
    return wrap({**base, "rows": out, "total": len(rows), "universe": universe, "note": note, "warning": warning}, meta)


# ---------------------------------------------------------------------------
# 我的股票：关注的 + 手动记下的持仓。只读缓存的日线，不为它下载
# ---------------------------------------------------------------------------
def _cached_closes(codes: list[str], since: date) -> dict[str, dict]:
    """从本机缓存读最近的收盘价。返回 {代码: {dates, raw 不复权, hfq 后复权}}；两种口径都有的日期才算。"""
    if not codes:
        return {}
    marks = ",".join("?" * len(codes))
    rows = get_db().execute(
        f"SELECT a.symbol, a.date, a.close, b.close FROM kline a JOIN kline b ON a.symbol=b.symbol AND a.date=b.date AND b.period='daily' AND b.adjust='hfq' "
        f"WHERE a.period='daily' AND a.adjust='none' AND a.symbol IN ({marks}) AND a.date >= ? ORDER BY a.symbol, a.date", [*codes, since])
    out: dict[str, dict] = {}
    for sym, d, raw, hfq in rows:
        o = out.setdefault(sym, {"dates": [], "raw": [], "hfq": []})
        o["dates"].append(d), o["raw"].append(raw), o["hfq"].append(hfq)
    return out


def _needs_bars(codes: list[str], cal, now: datetime) -> list[str]:
    """日线没下载过，或缺最近一个交易日的（停牌的股票不会有新日线：今天已经问过一次就不再反复问）。"""
    if not codes:
        return []
    need = cal.last_complete_bar_date(now)
    ready = datetime.combine(need, datetime.min.time(), tzinfo=CN_TZ) + timedelta(hours=15, minutes=30)
    marks = ",".join("?" * len(codes))
    last = dict(get_db().execute(f"SELECT symbol, max(date) FROM kline WHERE period='daily' AND adjust='hfq' AND symbol IN ({marks}) GROUP BY symbol", codes))
    out = []
    for c in codes:
        asked = cache.fetch_info(f"daily:{c}:hfq")
        if c not in last or (last[c] < need and not (asked and asked[1] >= ready)):
            out.append(c)
    return out


def _headline(code: str, name: str, price: float | None, closes: list[float], days: list, pe, market_pe, fund: dict | None) -> str | None:
    """和个股页同一套规则得出的一句话；这句话用不到技术指标，所以不必逐只计算。"""
    notes = "".join(f"{x}。" for x in plain.status_notes(name, price or (closes[-1] if closes else None), code))
    if not closes:
        return notes or None
    h = plain.summarize(pl.DataFrame({"date": days, "close": closes}), {}, pe, market_pe, fund)["headline"]
    return notes + h


@router.get("/mine")
def mine():
    db, now, today = get_db(), now_cn(), now_cn().date()
    cal, _ = provider.get_calendar()
    watch = db.query_dicts("SELECT symbol, name, added_at FROM watchlist ORDER BY added_at DESC, symbol")
    held = db.query_dicts("SELECT id, symbol, name, shares, cost, buy_date, note FROM positions ORDER BY id")
    codes = list(dict.fromkeys(r["symbol"] for r in [*watch, *held]))
    quotes, meta, error = {}, provider.Meta(source="", fetched_at=now.isoformat(timespec="seconds")), None
    if codes:
        try:
            quotes, meta = provider.get_quotes(codes)
        except (provider.DataUnavailable, ValueError) as e:
            error = f"最新报价暂时取不到：{e}"
    spot, snap = cache.get_frame_any_age("spot"), fundamentals.cached_snapshot()
    if cal.session_state(now) in ("盘前", "集合竞价") and spot:                 # 开盘前成交量都是 0，停没停牌看上一个交易日
        idle = set(spot[0].filter((pl.col("volume").fill_null(0) <= 0) & pl.col("symbol").is_in(codes))["symbol"].to_list())
        quotes = {c: {**q, "suspended": c in idle} for c, q in quotes.items()}
    watched = [r["symbol"] for r in watch]
    funds = {r["symbol"]: r for r in snap[0].filter(pl.col("symbol").is_in(watched)).to_dicts()} if snap else {}
    market_pe = spot[0]["pe_ttm"].to_list() if spot else None
    bars = _cached_closes(watched, today - timedelta(days=400))
    lacking = _needs_bars([c for c in watched if not is_first_day(quotes.get(c) or {})], cal, now)       # 上市第一天没有日线可下载

    def fill():
        failed = []
        for c in lacking:
            try:
                provider.get_kline(c, "daily", "qfq", live=False)
            except provider.DataUnavailable as e:
                failed.append(f"{c}：{str(e)[:80]}")
        if len(failed) == len(lacking):
            raise provider.DataUnavailable("；".join(failed)[:300])
    busy = bool(lacking) and provider.refresh_in_background("mine:kline", fill)

    out = []
    for r in watch:
        c, q = r["symbol"], quotes.get(r["symbol"]) or {}
        name = q.get("name") or r["name"] or ""
        b, closes, days = bars.get(c), [], []
        if b and c not in lacking:                                       # 日线太旧时宁可不画，也不拿断开的走势冒充最近的
            days, k = b["dates"], b["raw"][-1] / b["hfq"][-1]
            qday = date.fromisoformat(q["date"]) if q.get("date") else None
            closes = [x * k for x in b["hfq"]]
            if q.get("price") and qday and qday > days[-1] and not q.get("suspended"):
                j = q["prev_close"] / closes[-1] if q.get("prev_close") and days[-1] == cal.prev_trading_day(qday) else 1.0
                closes, days = [x * (j if abs(j - 1) > 1e-4 else 1.0) for x in closes] + [q["price"]], [*days, qday]
        out.append({"symbol": c, "name": plain.tidy_name(name), "price": q.get("price"), "pct_chg": q.get("pct_chg"),
                    "tag": plain.tag_of(q) if q else None, "lot_cost": round(q["price"] * rules.lot_size(c), 2) if q.get("price") else None,
                    "headline": _headline(c, name, q.get("price"), closes, days, q.get("pe_ttm"), market_pe, funds.get(c, {}) if snap else None),
                    "spark": [round(x, 3) for x in closes[-30:]], "added_at": r["added_at"].astimezone(CN_TZ).isoformat(timespec="seconds") if r["added_at"] else None})

    pos, tot = [], {"market_value": 0.0, "cost": 0.0, "pnl": 0.0, "today_pnl": 0.0}
    for r in held:
        c, q, n = r["symbol"], quotes.get(r["symbol"]) or {}, r["shares"]
        row = {**r, "buy_date": str(r["buy_date"]) if r["buy_date"] else None, "name": plain.tidy_name(q.get("name") or r["name"]),
               **value_position(r, q), "sell_fee": None, "net_if_sold": None}
        if row["price"]:
            fee = rules.trade_fees(row["market_value"], "sell", today, code=c, shares=n).total
            row.update(sell_fee=round(fee, 2), net_if_sold=round(row["market_value"] - fee, 2))
            tot["cost"] += r["cost"] * n
            for k in ("market_value", "pnl", "today_pnl"):
                tot[k] += row[k]
        pos.append(row)
    unpriced = [p["name"] or p["symbol"] for p in pos if p["price"] is None]
    if unpriced and not error:
        error = f"{'、'.join(unpriced[:3])} 暂时没有报价，没有算进合计"
    totals = {k: round(v, 2) for k, v in tot.items()} | {"pnl_pct": tot["pnl"] / tot["cost"] if tot["cost"] else None}
    meta.extra["refreshing"] = busy
    return wrap({"watch": out, "positions": pos, "totals": totals, "error": error}, meta)


# ---------------------------------------------------------------------------
# 模拟下单前的预览
# ---------------------------------------------------------------------------
class PreviewReq(BaseModel):
    symbol: str
    side: str = Field(pattern="^(buy|sell)$")
    shares: float = Field(gt=0, le=1e9)
    order_type: str = Field("market", pattern="^(market|limit)$")
    limit_price: float | None = Field(None, gt=0, le=1e6)


@router.post("/paper/preview")
def paper_preview(req: PreviewReq):
    """下单前先算清楚：能不能下、要花多少钱、手续费多少。只计算，不写数据库。"""
    from ..services import paper
    if not hasattr(paper, "preview"):
        _err(provider.DataUnavailable("模拟下单预览暂时不可用"))
    try:
        data = paper.preview(req.symbol, req.side, req.shares, order_type=req.order_type, limit_price=req.limit_price)
    except (provider.DataUnavailable, ValueError) as e:
        _err(e)
    return wrap(data, provider.Meta(source="腾讯财经", fetched_at=now_cn().isoformat(timespec="seconds"), delay=provider.DELAY_NOTES["quote"]))
