"""REST API。所有行情类响应都带 meta（数据源、抓取时间、缓存状态、延迟说明）。"""
from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from typing import Any, Callable

import numpy as np
import polars as pl
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from ..config import CN_TZ, DISCLAIMER, SETTINGS
from ..data import fundamentals, provider
from ..data.cache import now_cn
from ..data.calendar import CLOSE_SETTLED
from ..db import get_db
from ..education import content as edu
from ..quant import backtest as bt
from ..quant import factors, market, ml, plain, risk, rules, signals
from ..quant.indicators import INDICATOR_COLUMNS, add_all
from ..quant.metrics import clean
from ..services import monitor, notify, paper, predlog, settings
from . import jobs

router = APIRouter(prefix="/api")


def _err(e: Exception, code: int | None = None):
    """统一报错：输入不对（ValueError，包括不是有效的股票代码）→ 400；数据源暂时取不到 → 503。"""
    msg = str(e.args[0]) if isinstance(e, KeyError) and e.args else str(e)        # str(KeyError("x")) 会多出一层引号
    raise HTTPException(status_code=code or (400 if isinstance(e, ValueError) else 503), detail=msg) from e


def known_stock(symbol: str) -> tuple[str, str]:
    """核对代码确实是一只沪深北 A 股，返回 (代码, 名称)。
    不是有效代码、或查无此股 → BadSymbol（400）；名单里没有、又暂时连不上行情源 → DataUnavailable（503）。"""
    code = provider.normalize_symbol(symbol)
    if rules.board_of(code) == "其他":
        raise provider.BadSymbol(f"{code} 不是沪深北 A 股的代码（基金、债券、B 股和指数暂不支持）")
    lst = provider.cache.get_frame_any_age("stock_list")
    names = lst[0].filter(pl.col("symbol") == code)["name"].to_list() if lst else []
    if names:
        return code, names[0]
    q = provider.get_quotes([code])[0].get(code) or {}          # 名单每天收盘后才更新，当天上市的新股要问实时报价
    if not q.get("name"):
        raise provider.BadSymbol(f"没有代码是 {code} 的股票，请核对一下")
    if q.get("suspended") and (q.get("limit_up") or 0) < 0 and not rules.is_new_no_limit(q["name"]):       # 退市后仍查得到名字，但没有涨跌停价、也没有成交
        raise provider.BadSymbol(f"{code} {plain.tidy_name(q['name'])} 已经退市，不能再买卖了")
    return code, q["name"]


def stock_code(symbol: str) -> str:
    """路径里的股票代码。先核对再去下载：输错的代码会让几个数据源接连报错、进入冷却，连累其他股票也查不了。"""
    try:
        return known_stock(symbol)[0]
    except (provider.DataUnavailable, ValueError) as e:
        _err(e)


NO_BARS = pl.DataFrame(schema={"date": pl.Date, "open": pl.Float64, "close": pl.Float64, "volume": pl.Float64})


def is_first_day(q: dict) -> bool:
    """今天是不是上市第一天：名称以 N 开头，而且报价就是今天的（第一天是周五的话，周末名称还没变，但日线已经有了）。
    这一天还没有日线，去各个数据源白问一圈只会接连报错，让它们进入冷却、连累其他股票，所以要先认出来。"""
    return str(q.get("name") or "").startswith("N") and rules.is_new_no_limit(q["name"]) and q.get("date") == str(now_cn().date())


def _listed_today(code: str) -> bool:
    if not _name_of(code).startswith("N"):
        return False
    try:
        return is_first_day(provider.get_quotes([code])[0].get(code) or {})      # 名单收盘后才更新，第二天白天里面还是 N，要看实时名称
    except provider.DataUnavailable:
        return False


def bars_code(code: str = Depends(stock_code)) -> str:
    """要用历史日线的接口用这个来核对代码。"""
    if _listed_today(code):
        _err(ValueError("今天是上市第一天，还没有历史走势可看"))
    return code


def _bars_err(e: Exception):
    """给大白话页面用：历史价格取不到时先说人话，技术细节放在括号里。"""
    if isinstance(e, ValueError):
        _err(e)
    raise HTTPException(status_code=503, detail=f"历史价格暂时取不到，过几分钟再试一次。（{str(e)[:150]}）") from e


def load_ready(name: str, keys: list[str], fn: Callable[..., tuple[Any, provider.Meta]], errors: list[str]) -> tuple[Any, provider.Meta | None, bool]:
    """页面用的取数方式，不让页面等：有缓存就直接给（旧的同时在后台更新）；从来没抓过的放到后台去抓，这次先空着。
    返回 (数据, meta, 是否正在后台更新)。"""
    try:
        have = get_db().execute(f"SELECT count(*) FROM blob_cache WHERE key IN ({','.join('?' * len(keys))})", keys)[0][0]
        if have < len(keys):
            busy = provider.refresh_in_background(keys[0], lambda: fn(wait=True))
            errors.append(f"{name}正在后台获取，稍等几秒" if busy else f"{name}暂时取不到，过一会儿再试")
            return None, None, busy
        data, meta = fn()
        return data, meta, bool(meta.extra.get("refreshing"))
    except provider.DataUnavailable as e:
        errors.append(f"{name}：{e}")
        return None, None, False


def frame_cols(df: pl.DataFrame) -> dict[str, list]:
    out = {}
    for c in df.columns:
        s = df[c]
        if s.dtype in (pl.Date, pl.Datetime):
            out[c] = [str(x) for x in s.to_list()]
        elif s.dtype.is_float():
            out[c] = [None if (x is None or x != x or x in (float("inf"), float("-inf"))) else round(x, 4) for x in s.to_list()]
        else:
            out[c] = s.to_list()
    return out


def wrap(data: Any, meta: provider.Meta | dict | None = None, **extra) -> dict:
    m = meta.dict() if isinstance(meta, provider.Meta) else meta
    return clean({"data": data, "meta": m, **extra})


# =========================== 系统 ===========================
@router.get("/status")
def status():
    cal, cmeta = provider.get_calendar()
    now = now_cn()
    return {"now": now.isoformat(timespec="seconds"), "session": cal.session_state(now), "trading_day": cal.is_trading_day(now.date()),
            "last_bar_date": str(cal.last_complete_bar_date(now)), "sources": provider.source_status(), "calendar_meta": cmeta.dict(),
            "monitor": monitor.scheduler_status(), "disclaimer": DISCLAIMER}


@router.get("/search")
def search(q: str):
    return {"data": provider.search_stocks(q)}


@router.get("/quote")
def quote(symbols: str):
    try:
        data, meta = provider.get_quotes([s for s in symbols.split(",") if s.strip()])
    except (provider.DataUnavailable, ValueError) as e:
        _err(e)
    return wrap(data, meta)


@router.get("/indices")
def indices():
    try:
        data, meta = provider.get_index_quotes()
    except provider.DataUnavailable as e:
        _err(e)
    return wrap(data, meta)


# =========================== 个股 ===========================
@router.get("/kline/{symbol}")
def kline(symbol: str = Depends(bars_code), period: str = "daily", adjust: str = "qfq", limit: int = 1500, markers: bool = True):
    if period not in ("daily", "weekly", "monthly") or adjust not in ("qfq", "hfq", "none"):
        _err(ValueError("参数错误"), 400)
    try:
        df, meta = provider.get_kline(symbol, period, adjust)
    except (provider.DataUnavailable, ValueError) as e:
        _err(e)
    partial = df["partial"].to_list() if "partial" in df.columns else None
    ind = add_all(df.drop("partial") if "partial" in df.columns else df)
    ind = ind.tail(limit)
    cols = ["date", "open", "close", "low", "high", "volume", "amount", "turnover", *INDICATOR_COLUMNS]
    out = frame_cols(ind.select([c for c in cols if c in ind.columns]))
    mk = []
    if markers and period == "daily":
        first = str(ind["date"][0])
        mk = [m for m in signals.signal_markers(df.drop("partial")) if m["date"] >= first]
    return wrap({"columns": out, "markers": mk, "partial_last": bool(partial[-1]) if partial else False,
                 "symbol": provider.normalize_symbol(symbol), "period": period, "adjust": adjust}, meta)


def _name_of(code: str) -> str:
    """股票名称；暂时查不到时返回空字符串。"""
    try:
        return known_stock(code)[1]
    except (provider.DataUnavailable, ValueError):
        return ""


@router.get("/stock/{symbol}/signals")
def stock_signals(code: str = Depends(bars_code)):
    try:
        df, meta = provider.get_kline(code, "daily", "qfq", live=False)
    except (provider.DataUnavailable, ValueError) as e:
        _err(e)
    name = _name_of(code)
    res = signals.analyze(df, is_st="ST" in name)
    return wrap({**res, "name": name, "symbol": code, "disclaimer": DISCLAIMER}, meta,
                note_adjust="信号基于前复权日线计算并显示价格；所有规则均为比例/交叉类条件，前复权与后复权的触发结果完全一致（复权只改变价格尺度）。只使用已收盘的完整 K 线。")


@router.get("/hot/plain")
def hot_plain(limit: int = Query(8, ge=1, le=20)):
    """每日最火：热度榜 + 全市场快照 + 涨停池，翻译成大白话。不排“谁更会涨”。"""
    from .home import hot_rows                     # 和首页用同一套解读，两处说法才不会打架
    errors: list[str] = []
    hot, meta, b1 = load_ready("热度榜", ["hot:list"], provider.get_hot_list, errors)
    spot, smeta, b2 = load_ready("全市场行情", ["spot"], provider.get_spot, errors)
    if hot is None or spot is None:
        if not (b1 or b2):
            _err(provider.DataUnavailable("；".join(errors)))
        return wrap([], provider.Meta(source="", fetched_at="", note="；".join(errors), extra={"refreshing": True}))
    day = smeta.extra["date"]
    pools, _, b3 = load_ready("涨停名单", [f"pool:{k}:{day}" for k in ("zt", "dt", "zb")],
                              lambda wait=False: provider.get_limit_pools(date.fromisoformat(day), wait=wait), errors)
    zt = (pools or {}).get("zt")
    zts = {r["代码"]: r for r in zt.to_dicts()} if zt is not None and not zt.is_empty() else {}
    followed = {r[0] for r in get_db().execute("SELECT symbol FROM watchlist")}
    meta.extra["refreshing"] = b1 or b2 or b3
    return wrap(hot_rows(hot, spot, zts, settings.get()["boards"], followed)[:limit], meta, spot_meta=smeta.dict())


NOTICE_WAIT_S = 3.0      # 个股页最多为公告等几秒


def _notices_later(code: str, limit_s: float | None = None) -> Callable[[], tuple[list[dict], bool]]:
    """马上在后台开始取最近一周的公告，并返回一个“拿结果”的函数：从现在起最多等 3 秒，没取到就先空着，
    后台取好后下次打开就有。公告只是补充信息，不能让整张卡等它。结果为 (公告, 是否还在取)。"""
    limit_s = NOTICE_WAIT_S if limit_s is None else limit_s
    box, done, began = [], threading.Event(), time.monotonic()

    def fetch():
        try:
            box.append(provider.get_notices(code, 7)[0][:2])
        finally:
            done.set()
    busy = provider.refresh_in_background(f"notice:{code}:7", fetch)

    def collect() -> tuple[list[dict], bool]:
        if busy:
            done.wait(max(0.0, limit_s - (time.monotonic() - began)))
        return (box[0] if box else []), busy and not done.is_set()
    return collect


@router.get("/stock/{symbol}/odds")
def stock_odds(code: str = Depends(stock_code)):
    """这只股票过去出现类似走势之后，真实涨跌了几次；附最近一周的公告标题（事实线索，不做因果判断）。"""
    collect, now = _notices_later(code), now_cn()
    if _listed_today(code):                                                # 没有历史可数，也不去下载
        df, meta = NO_BARS, provider.Meta("腾讯财经", now.isoformat(timespec="seconds"))
    else:
        try:
            df, meta = provider.get_kline(code, "daily", "hfq", live="closed")
        except (provider.DataUnavailable, ValueError) as e:
            _bars_err(e)
    res = plain.after_similar_days(df, plain.day_limits(df, code, _name_of(code)))
    res["notices"], waiting = collect()
    if waiting:
        meta.extra["refreshing"] = True
    last = df["date"][-1] if len(df) else None
    cal, _ = provider.get_calendar()
    return wrap({**res, "date": str(last) if last else None, "basis": "closed" if last == cal.quote_date(now) else "previous"}, meta)


def _price_label(q: dict, last_bar: date | None, state: str, suspended: bool, today: date) -> str:
    """现价旁边的一句说明：这是什么时候的价格。"""
    if not q.get("price"):
        return f"{last_bar.month} 月 {last_bar.day} 日的收盘价，最新报价暂时取不到" if last_bar else "暂时取不到价格"
    if suspended:
        return "停牌中，这是停牌前的价格"
    day = date.fromisoformat(q["date"]) if q.get("date") else None
    if day == today:
        return {"交易中": "交易中，价格还在变", "午间休市": "午间休市，下午 1 点继续", "已收盘": "今天的收盘价"}.get(state, "今天还没开盘，这是上一个收盘价")
    return (f"{day.month} 月 {day.day} 日的收盘价" if day else "最近一次收盘价") + ("，今天还没开盘" if state in ("盘前", "集合竞价") else "")


@router.get("/stock/{symbol}/plain")
def stock_plain(code: str = Depends(stock_code)):
    """大白话总结：只用已缓存的全市场快照和财报，不触发额外的大批量下载。"""
    now = now_cn()
    cal, _ = provider.get_calendar()
    state, name, q = cal.session_state(now), _name_of(code), {}
    with ThreadPoolExecutor(2) as pool:                                    # 日线和报价同时取，谁也不等谁
        bars = None if name.startswith("N") else pool.submit(provider.get_kline, code, "daily", "qfq", "closed")
        quote = pool.submit(provider.get_quotes, [code])
        try:
            q = dict(quote.result()[0].get(code) or {})
        except provider.DataUnavailable:
            pass
        name = q.get("name") or name
        if is_first_day(q):                                                # 今天第一天上市，还没有历史日线可下载
            df, meta = NO_BARS, provider.Meta("腾讯财经", now.isoformat(timespec="seconds"))
        else:
            try:
                df, meta = bars.result() if bars else provider.get_kline(code, "daily", "qfq", "closed")
            except (provider.DataUnavailable, ValueError) as e:
                _bars_err(e)
    spot = provider.cache.get_frame_any_age("spot")
    if state in ("盘前", "集合竞价") and spot and q:                        # 开盘前所有股票的成交量都是 0，停没停牌要看上一个交易日
        v = spot[0].filter(pl.col("symbol") == code)["volume"].to_list()
        q["suspended"] = bool(v) and not v[0]
    snap = fundamentals.cached_snapshot()
    fund = next(iter(snap[0].filter(pl.col("symbol") == code).to_dicts()), {}) if snap else None      # 没下载过 → None；下载过但没有这家 → {}
    analysis = signals.analyze(df, is_st="ST" in name) if len(df) else {}
    res = plain.summarize(df, analysis, q.get("pe_ttm"), spot[0]["pe_ttm"].to_list() if spot else None, fund)
    closes, days = df["close"].to_list(), df["date"].to_list()
    qday = date.fromisoformat(q["date"]) if q.get("date") else None
    if days and qday and q.get("prev_close") and days[-1] < qday and days[-1] == cal.prev_trading_day(qday):
        k = q["prev_close"] / closes[-1]                                   # 今天是除权除息日时，把以前的价格换算到和现价同一口径
        closes = [c * k for c in closes] if abs(k - 1) > 1e-4 else closes
    price = q.get("price") or (closes[-1] if closes else None)
    res["headline"] = "".join(f"{x}。" for x in plain.status_notes(name, price, code)) + res["headline"]
    st = settings.get()
    can_buy, buy_note = plain.buyable(code, name, st["boards"])
    suspended = bool(q.get("suspended"))
    return wrap({**res, "symbol": code, "name": plain.tidy_name(name), "price": price, "change": q.get("change"), "pct_chg": q.get("pct_chg"),
                 "tone": plain.tone_of(q.get("pct_chg")), "tag": plain.tag_of({**q, "symbol": code, "name": name}) if q else None,
                 "suspended": suspended, "board": rules.board_of(code), "can_buy": can_buy, "buy_note": buy_note,
                 "followed": bool(get_db().execute("SELECT 1 FROM watchlist WHERE symbol=?", [code])),
                 "state_label": _price_label(q, days[-1] if days else None, state, suspended, now.date()), "quote_time": q.get("time"),
                 "cost": plain.cost_card(price, code, name, now.date(), st["budget"]), "year": plain.year_range(closes, days, price)}, meta)


@router.get("/stock/{symbol}/rule-stats")
def rule_stats(symbol: str = Depends(bars_code)):
    try:
        df, meta = provider.get_kline(symbol, "daily", "hfq", live=False)
    except (provider.DataUnavailable, ValueError) as e:
        _err(e)
    return wrap(signals.all_rule_stats(df), meta)


@router.get("/stock/{symbol}/financials")
def financials(symbol: str = Depends(stock_code)):
    try:
        data, meta = provider.get_financials(symbol)
    except (provider.DataUnavailable, ValueError) as e:
        _err(e)
    return wrap(data, meta)


@router.get("/stock/{symbol}/quality")
def data_quality(code: str = Depends(bars_code)):
    """日线数据质量报告（不复权价格）。"""
    try:
        bars, meta = provider.get_daily_bars(code)
        cal, _ = provider.get_calendar()
    except (provider.DataUnavailable, ValueError) as e:
        _err(e)
    return wrap(provider.quality_report(bars.select("date", "open", "high", "low", "close"), cal, code), meta)


@router.get("/stock/{symbol}/fundamentals-pit")
def fundamentals_pit(symbol: str = Depends(stock_code)):
    """时点正确的财务指标序列：每期数据从实际公告日的下一个交易日起才可用。"""
    try:
        df, meta = fundamentals.pit_series(symbol)
    except (provider.DataUnavailable, ValueError) as e:
        _err(e)
    return wrap({"rows": df.sort("period", descending=True).to_dicts(), "policy": fundamentals.BACKTEST_POLICY,
                 "note": "“可用日”= 公告日的下一个交易日（公告多在盘后发布）。数值为数据源当前版本，若公司事后更正，"
                         "历史当时看到的数值可能不同。"}, meta)


@router.get("/stock/{symbol}/notices")
def notices(symbol: str = Depends(stock_code), days: int = 180):
    try:
        data, meta = provider.get_notices(symbol, days)
    except (provider.DataUnavailable, ValueError) as e:
        _err(e)
    return wrap(data, meta)


@router.get("/stock/{symbol}/fundflow")
def fundflow(symbol: str = Depends(stock_code)):
    try:
        data, meta = provider.get_fund_flow(symbol)
    except (provider.DataUnavailable, ValueError) as e:
        _err(e)
    return wrap(data, meta)


@router.get("/stock/{symbol}/profile")
def profile(symbol: str = Depends(stock_code)):
    try:
        data, meta = provider.get_profile(symbol)
    except Exception as e:  # noqa: BLE001
        _err(e)
    return wrap(data, meta)


# =========================== 市场 ===========================
@router.get("/market/overview")
def market_overview():
    errors: list[str] = []
    spot, smeta, b1 = load_ready("全市场行情", ["spot"], provider.get_spot, errors)
    cal, _ = provider.get_calendar()
    day = date.fromisoformat(smeta.extra["date"]) if smeta else cal.quote_date(now_cn())       # 涨跌停名单要和行情是同一天
    pools, pmeta, b2 = load_ready("涨跌停名单", [f"pool:{k}:{day}" for k in ("zt", "dt", "zb")],
                                  lambda wait=False: provider.get_limit_pools(day, wait=wait), errors)
    pools = pools or {}
    zt, dt, zb = (pools.get(k) for k in ("zt", "dt", "zb"))
    cnt = lambda d: None if d is None else len(d)  # noqa: E731
    max_lb = int(zt["连板数"].max()) if zt is not None and not zt.is_empty() and "连板数" in zt.columns else (0 if zt is not None else None)
    senti = market.sentiment(spot, cnt(zt), cnt(dt), cnt(zb), max_lb)
    top = {}
    if spot is not None:
        act = spot.filter(pl.col("volume").fill_null(0) > 0)
        top = {"gainers": act.sort("pct_chg", descending=True, nulls_last=True).head(15).select("symbol", "name", "price", "pct_chg", "amount").to_dicts(),
               "losers": act.sort("pct_chg", nulls_last=True).head(15).select("symbol", "name", "price", "pct_chg", "amount").to_dicts(),
               "turnover": act.sort("amount", descending=True, nulls_last=True).head(15).select("symbol", "name", "price", "pct_chg", "amount").to_dicts()}
    ladder = []
    if zt is not None and not zt.is_empty():
        ladder = zt.sort("连板数", descending=True).head(30).select(
            pl.col("代码").alias("symbol"), pl.col("名称").alias("name"), pl.col("连板数").alias("lianban"),
            pl.col("所属行业").alias("industry"), pl.col("首次封板时间").alias("first_time"), pl.col("炸板次数").alias("broken")).to_dicts()
    return clean({"sentiment": senti, "top": top, "ladder": ladder, "hot_industries": market.hot_industries_from_pool(zt),
                  "meta": {"spot": smeta.dict() if smeta else None, "pools": pmeta.dict() if pmeta else None, "extra": {"refreshing": b1 or b2}},
                  "refreshing": b1 or b2, "errors": errors})


@router.get("/market/rotation")
def market_rotation():
    ranks, metas, errors, busy = {}, [], [], False
    s, m, b = load_ready("今日行业涨跌", ["industry:summary"], provider.get_industry_summary, errors)
    busy |= b
    if s is not None:
        ranks["今日"] = s.select("name", "pct_chg")
        metas.append(m.dict())
    for h in ("5日排行", "10日排行", "20日排行"):
        df, m, b = load_ready(f"行业{h}", [f"industry:rank:{h}"], lambda wait=False, h=h: provider.get_industry_rank(h, wait=wait), errors)
        busy |= b
        if df is not None:
            ranks[h.replace("排行", "")] = df
            metas.append(m.dict())
    rot = market.rotation_matrix(ranks)
    meta = metas[0] if metas else {"source": "", "fetched_at": "", "extra": {}}
    meta["extra"] = {**meta["extra"], "refreshing": busy}
    return clean({"rotation": rot, "summary": s.to_dicts() if s is not None else [], "meta": meta, "refreshing": busy, "errors": errors})


@router.get("/market/industry/{name}")
def market_industry(name: str):
    try:
        df, meta = provider.get_industry_history(name)
        bench, _ = provider.get_index_daily("sh000300")
    except provider.DataUnavailable as e:
        _err(e)
    j = df.join(bench.select("date", pl.col("close").alias("bench")), on="date", how="left").with_columns(
        (pl.col("close") / pl.col("close").first()).alias("norm"), (pl.col("bench") / pl.col("bench").first()).alias("bench_norm"))
    j = j.with_columns((pl.col("norm") / pl.col("bench_norm")).alias("relative_strength"))
    return wrap(frame_cols(j), meta)


@router.get("/market/hot")
def market_hot():
    errors: list[str] = []
    data, meta, busy = load_ready("热度榜", ["hot:list"], provider.get_hot_list, errors)
    if data is None:
        if not busy:
            _err(provider.DataUnavailable("；".join(errors)))
        return wrap([], provider.Meta(source="", fetched_at="", note="；".join(errors), extra={"refreshing": True}))
    return wrap(data[:50], meta)


@router.get("/market/sentiment-history")
def sentiment_history(days: int = 15):
    """最近若干个交易日收盘时的涨停、跌停只数。只读缓存；缺的日子放到后台补，不让页面等。"""
    cal, _ = provider.get_calendar()
    now = now_cn()
    out, missing = [], []
    for d in cal.recent(max(1, min(days, 30)), cal.last_complete_bar_date(now)):
        hit = {k: provider.cache.get_frame_any_age(f"pool:{k}:{d}") for k in ("zt", "dt", "zb")}
        closed = datetime.combine(d, CLOSE_SETTLED, tzinfo=CN_TZ)
        if any(h is None or h[2] < closed for h in hit.values()):           # 没抓过，或只在盘中抓过（不是当天的最终结果）
            missing.append(d)
            continue
        zt, dt, zb = (hit[k][0] for k in ("zt", "dt", "zb"))
        if zt.is_empty():                                                   # 数据源只保留约一个月，更早的返回空表，不能当成“0 只涨停”
            continue
        out.append({"date": str(d), "limit_up": len(zt), "limit_down": len(dt), "broken": len(zb), "max_lianban": int(zt["连板数"].max())})
    busy = bool(missing) and provider.refresh_in_background("pool:history", lambda: [provider.get_limit_pools(d, wait=True) for d in missing])
    note = "历史涨跌停数据可回溯约近一个月" + (f"；还有 {len(missing)} 天{'正在后台补' if busy else '暂时取不到'}" if missing else "")
    return {"data": out, "meta": {"source": "东方财富涨跌停池", "note": note, "extra": {"refreshing": busy, "missing": [str(d) for d in missing]}}}


# =========================== 选股 ===========================
@router.get("/screener/meta")
def screener_meta():
    snap = fundamentals.cached_snapshot()
    return {"factors": {k: {"name": v[0], "group": v[1], "direction": v[2], "desc": v[3]} for k, v in factors.FACTOR_DEFS.items()},
            "presets": factors.PRESETS, "ops": list(factors.OPS),
            "fundamentals": {"ready": snap is not None, "meta": snap[1].dict() if snap else None, "policy": fundamentals.BACKTEST_POLICY}}


@router.post("/screener/fundamentals/refresh")
def screener_fund_refresh():
    """后台下载全市场基本面截面（约 1–2 分钟）。"""
    return {"job_id": jobs.submit("fundamentals", lambda p: {"rows": fundamentals.get_snapshot(force=True)[0].height})}


class ScreenReq(BaseModel):
    preset: str | None = None
    filters: list[dict] = Field(default_factory=list)
    weights: dict[str, float] = Field(default_factory=dict)
    directions: dict[str, int] = Field(default_factory=dict)
    exclude_st: bool = True
    exclude_bj: bool = False
    main_board_only: bool = False    # 只看沪深主板（无交易经验门槛）
    max_lot_cost: float | None = Field(None, gt=0)     # 买一手最多花多少钱（元）；科创板一手按 200 股算
    top: int = 50
    tech: dict = Field(default_factory=dict)   # {ma_bull, macd_above, above_ma20, rsi_min, rsi_max, max_vol, top_k}


def _screen(req: ScreenReq, progress=None) -> dict:
    if req.preset and req.preset not in factors.PRESETS:
        raise ValueError(f"没有这套预设：{req.preset}")
    p = factors.PRESETS.get(req.preset or "", {})
    filters = req.filters or p.get("filters", [])
    weights = req.weights or p.get("weights", {})
    factors.check_filters(filters)
    spot, meta = provider.get_spot()
    df = factors.prepare(spot, req.exclude_st, req.exclude_bj, req.main_board_only)
    used_fund = [f.get("field") for f in filters if f.get("field") in factors.FUNDAMENTAL_FIELDS] + \
                [k for k in weights if k in factors.FUNDAMENTAL_FIELDS]
    snap = fundamentals.cached_snapshot()
    fund_note = None
    if snap is not None:
        df = df.join(snap[0], on="symbol", how="left")
        fund_note = f"基本面：{snap[1].source}，{snap[1].note}，更新于 {snap[1].fetched_at}；未披露该期的股票取值为空（不会被基本面条件选中）"
    elif used_fund:
        raise provider.DataUnavailable("基本面数据尚未下载：请先点击“下载基本面数据”（约 1–2 分钟）")
    missing = factors.missing_note(df, weights, filters)
    if req.max_lot_cost:
        df = df.filter(pl.col("lot_cost") <= req.max_lot_cost)
    universe = len(df)
    df = factors.apply_filters(df, filters)
    passed = len(df)
    df = factors.score(df, weights, req.directions)
    result = df.head(max(req.top, 1))
    rows = result.to_dicts()
    tech_note = None
    if req.tech and any(v not in (None, False) for k, v in req.tech.items() if k != "top_k"):
        k = min(int(req.tech.get("top_k", 30)), 60)
        cands = df.head(k).to_dicts()          # 从全部结果里取，不受“显示几只”的限制
        kept = []
        for i, r in enumerate(cands):
            if progress:
                progress(i, len(cands), f"技术面检查 {r['name']}")
            try:
                bars, _ = provider.get_kline(r["symbol"], "daily", "hfq", live=False)
                tc = factors.technical_check(bars, req.tech)
            except Exception as e:  # noqa: BLE001
                r["tech_error"] = str(e)[:80]
                continue
            r["tech"] = tc
            if tc["pass"]:
                kept.append(r)
        rows = kept[:max(req.top, 1)]
        tech_note = f"对因子得分前 {len(cands)} 名进行了技术面检查，{len(kept)} 只通过"
    return clean({"rows": rows, "universe": universe, "passed_filters": passed, "filters": filters, "weights": weights,
                  "tech_note": tech_note, "meta": meta.dict(), "fund_note": fund_note, "missing": missing[0], "missing_note": missing[1],
                  "warning": "因子值来自实时快照（当前时点），适合当下筛选；若要检验因子历史有效性需使用时点数据，避免未来函数。"})


@router.post("/screener/run")
def screener_run(req: ScreenReq):
    if req.tech and any(v not in (None, False) for k, v in req.tech.items() if k != "top_k"):
        return {"job_id": jobs.submit("screener", lambda p: _screen(req, p))}
    try:
        return _screen(req)
    except (provider.DataUnavailable, ValueError) as e:
        _err(e)


# =========================== 回测 ===========================
@router.get("/backtest/strategies")
def strategies():
    return {"policy": fundamentals.BACKTEST_POLICY, "data": [{"id": s.id, "name": s.name, "defaults": s.defaults, "grid": s.grid, "description": s.description}
                     for s in bt.STRATEGIES.values()]}


class BacktestReq(BaseModel):
    symbol: str
    strategy: str = "ma_cross"
    params: dict = Field(default_factory=dict)
    start: date | None = None
    end: date | None = None
    mode: str = Field("single", pattern="^(single|scan|walk_forward)$")
    initial_cash: float = Field(1_000_000, gt=10_000, le=1e10)
    slippage_bps: float = Field(SETTINGS.fee.slippage_bps, ge=0, le=500)
    commission_rate: float = Field(SETTINGS.fee.commission_rate, ge=0, le=0.003)
    folds: int = Field(5, ge=2, le=10)


@router.post("/backtest/run")
def backtest_run(req: BacktestReq):
    if req.strategy not in bt.STRATEGIES:
        _err(ValueError("未知策略"), 400)
    if req.start and req.end and req.start >= req.end:
        _err(ValueError("开始日期必须早于结束日期"), 400)
    try:
        code, name = known_stock(req.symbol)
        bars, meta = provider.get_daily_bars(code)
        bench, bmeta = provider.get_benchmark_daily()
    except (provider.DataUnavailable, ValueError) as e:
        _err(e)
    start = req.start or (bars["date"][-1] - timedelta(days=365 * 5))
    cfg = bt.BacktestConfig(initial_cash=req.initial_cash, slippage_bps=req.slippage_bps, commission_rate=req.commission_rate)
    if req.mode == "scan":
        res = bt.param_scan(bars, code, req.strategy, bench, start, req.end, cfg, name)
    elif req.mode == "walk_forward":
        res = bt.walk_forward(bars, code, req.strategy, bench, folds=req.folds, name=name, cfg=cfg)
    else:
        res = bt.backtest_single(bars, code, req.strategy, req.params, start, req.end, bench, cfg, name)
    if isinstance(res.get("assumptions"), dict):
        res["assumptions"]["benchmark"] = f"{bmeta.source}：{bmeta.note}"
    return wrap({**res, "symbol": code, "name": name}, meta, benchmark_meta=bmeta.dict(), disclaimer=DISCLAIMER)


class RotationReq(BaseModel):
    pool: str = "watchlist"          # watchlist / hs300 / custom
    symbols: list[str] = Field(default_factory=list)
    max_stocks: int = 30
    start: date | None = None
    lookback: int = 120
    skip: int = 20
    top_n: int = 5
    rebalance_every: int = 20


@router.post("/backtest/rotation")
def backtest_rotation(req: RotationReq):
    def job(progress):
        note = ""
        if req.pool == "hs300":
            syms, _ = provider.get_index_constituents("000300")
            note = "股票池为沪深300【当前】成分股：历史上被剔除/退市的股票不在池中，存在幸存者偏差，结果会被高估。"
        elif req.pool == "custom":
            syms = [known_stock(s)[0] for s in req.symbols]
            note = "自定义股票池：若池子是按“今天的表现”挑选的，回测结果会有严重的事后偏差。"
        else:
            syms = [r["symbol"] for r in get_db().query_dicts("SELECT symbol FROM watchlist")]
            note = "股票池为自选股：自选股往往是事后挑出的“好股票”，存在选择偏差。"
        syms = [provider.normalize_symbol(s) for s in syms][: max(2, min(req.max_stocks, 80))]
        if len(syms) < 2:
            raise ValueError(f"股票池只有 {len(syms)} 只（{'自选股为空' if req.pool not in ('hs300', 'custom') else '请至少输入 2 个代码'}），"
                             "轮动至少需要 2 只：请先添加自选股，或改用“沪深300”/“自定义”股票池")
        bars, failed = {}, []
        for i, s in enumerate(syms):
            progress(i, len(syms), f"下载 {s} 日线")
            try:
                bars[s], _ = provider.get_daily_bars(s)
            except provider.DataUnavailable as e:
                failed.append(s)
        if len(bars) < 2:
            raise ValueError(f"可用股票不足 2 只：{len(failed)} 只下载失败（{', '.join(failed[:5])}），可能是数据源临时限流，请稍后重试")
        bench, bmeta = provider.get_benchmark_daily()
        start = req.start or (bench["date"][-1] - timedelta(days=365 * 5))
        progress(len(syms), len(syms), "回测计算中")
        res = bt.backtest_rotation(bars, bench, start, req.lookback, req.skip, req.top_n, req.rebalance_every, note)
        res["assumptions"]["benchmark"] = f"{bmeta.source}：{bmeta.note}"
        res["failed"] = failed
        res["pool"] = syms
        return res
    return {"job_id": jobs.submit("rotation", job)}


@router.get("/jobs/{job_id}")
def job_status(job_id: str):
    j = jobs.get(job_id)
    if not j:
        _err(KeyError("任务不存在"), 404)
    return clean(j)


# =========================== 机器学习 ===========================
class MLReq(BaseModel):
    symbol: str
    horizon: int = 5
    model: str = "gbdt"
    record: bool = True


def _ml_inputs(symbol: str):
    try:
        code = known_stock(symbol)[0]
        bars, meta = provider.get_kline(code, "daily", "hfq", live=False)
        bench, _ = provider.get_index_daily(SETTINGS.benchmark_symbol)
    except (provider.DataUnavailable, ValueError) as e:
        _err(e)
    return code, bars, bench, meta


@router.get("/ml/models")
def ml_models():
    return {"data": {"models": ml.available_models(), "baselines": ml.BASELINES, "features": ml.FEATURES,
                     "target": "T+1 开盘买入、持有至第 h 个交易日收盘的收益是否 > 0（后复权价格）",
                     "horizons": [1, 3, 5, 10, 20]}}


@router.post("/ml/predict")
def ml_predict(req: MLReq):
    if req.horizon not in (1, 3, 5, 10, 20) or req.model not in ml.available_models():
        _err(ValueError("参数错误：不支持的预测期或模型"), 400)
    code, bars, bench, meta = _ml_inputs(req.symbol)
    res = ml.predict(bars, bench, req.horizon, req.model)
    if req.record and not res.get("error"):
        rec = predlog.record(code, res, source="manual")
        res["logged"] = {"id": rec["id"], "hash": rec["hash"], "eligible": rec["eligible"], "entry_date": str(rec["entry_date"]),
                         "duplicate": rec["duplicate"], "created_at": rec["created_at"]} if rec else None
    return wrap(res, meta)


@router.post("/ml/compare")
def ml_compare(req: MLReq):
    """多模型对比较慢（5 个模型 × 6 折），作为后台任务运行。"""
    if req.horizon not in (1, 3, 5, 10, 20):
        _err(ValueError("参数错误"), 400)
    code, bars, bench, meta = _ml_inputs(req.symbol)
    jid = jobs.submit("ml_compare", lambda prog: {**ml.compare_models(bars, bench, req.horizon), "symbol": code, "meta": meta.dict()})
    return {"job_id": jid}


@router.get("/ml/predictions")
def ml_predictions(limit: int = Query(100, ge=1, le=1000)):
    return {"data": {"stats": predlog.stats(), "chain": predlog.verify_chain(), "records": predlog.recent(limit)}}


@router.post("/ml/predictions/evaluate")
def ml_predictions_evaluate():
    return {"data": predlog.evaluate_pending()}


# =========================== 自选 / 持仓 / 风险 ===========================
class WatchReq(BaseModel):
    symbol: str
    note: str = ""


@router.get("/watchlist")
def watchlist():
    rows = get_db().query_dicts("SELECT * FROM watchlist ORDER BY added_at")
    meta = None
    if rows:
        try:
            q, meta = provider.get_quotes([r["symbol"] for r in rows])
            for r in rows:
                r["quote"] = q.get(r["symbol"])
                r["name"] = (r["quote"] or {}).get("name") or r["name"]        # 新股、ST 会改名，以最新报价为准
        except provider.DataUnavailable:
            pass
    return wrap(rows, meta)


@router.post("/watchlist")
def watch_add(req: WatchReq):
    """加自选。已经在自选里的保留加入时间；没写新备注就保留原来的备注。"""
    try:
        code, name = known_stock(req.symbol)
    except (provider.DataUnavailable, ValueError) as e:
        _err(e)
    with get_db().transaction() as tx:
        had = bool(tx.query_dicts("SELECT 1 AS x FROM watchlist WHERE symbol=?", [code]))
        if not had:
            tx.execute("INSERT INTO watchlist (symbol, name, note, added_at) VALUES (?,?,?,?)", [code, name, req.note, now_cn()])
        elif req.note:
            tx.execute("UPDATE watchlist SET name=?, note=? WHERE symbol=?", [name, req.note, code])
        else:
            tx.execute("UPDATE watchlist SET name=? WHERE symbol=?", [name, code])
    return {"ok": True, "symbol": code, "name": name, "existed": had}


class WatchBatchReq(BaseModel):
    text: str = Field("", max_length=20000)          # 自由文本：代码或名称，空格/逗号/换行分隔
    symbols: list[str] = Field(default_factory=list, max_length=200)   # 或直接给代码列表（选股结果“全部加入”）


@router.post("/watchlist/batch")
def watch_add_batch(req: WatchBatchReq):
    """批量加自选。已在自选里的保留原备注和加入时间；无法识别的逐项返回原因，不会猜测。"""
    text = req.text + " " + " ".join(req.symbols)
    if not text.strip():
        _err(ValueError("没有可导入的内容"), 400)
    try:
        resolved, unresolved = provider.resolve_stocks(text)
    except ValueError as e:
        _err(e, 400)
    except provider.DataUnavailable as e:
        _err(e)
    db = get_db()
    added, existing = [], []
    with db.transaction() as tx:
        have = {r["symbol"] for r in tx.query_dicts("SELECT symbol FROM watchlist")}
        now = now_cn()
        for r in resolved:
            item = {"symbol": r["symbol"], "name": r["name"], "token": r["token"]}
            if r["symbol"] in have:
                existing.append(item)
            else:
                tx.execute("INSERT INTO watchlist (symbol, name, note, added_at) VALUES (?,?,?,?)", [r["symbol"], r["name"], "", now])
                added.append(item)
    return {"added": added, "existing": existing, "unresolved": unresolved}


@router.delete("/watchlist/{symbol}")
def watch_del(symbol: str):
    try:
        code = provider.normalize_symbol(symbol)              # 只核对格式：以前误存的代码也要能删掉
    except ValueError as e:
        _err(e)
    get_db().execute("DELETE FROM watchlist WHERE symbol=?", [code])
    return {"ok": True}


@router.get("/watchlist/signals")
def watch_signals():
    out = []
    for r in get_db().query_dicts("SELECT symbol, name FROM watchlist"):
        try:
            df, _ = provider.get_kline(r["symbol"], "daily", "qfq", live=False)
            a = signals.analyze(df, is_st="ST" in (r["name"] or ""))
            out.append({"symbol": r["symbol"], "name": r["name"], "decision": a.get("decision"), "score": a.get("score"),
                        "active": [{"name": x["name"], "kind": x["kind"], "reason": x["reason"], "days_ago": x["days_ago"]} for x in a.get("active", [])],
                        "risks": [x["name"] for x in a.get("risks", [])], "date": a.get("date")})
        except Exception as e:  # noqa: BLE001
            out.append({"symbol": r["symbol"], "name": r["name"], "error": str(e)[:120]})
    return {"data": out, "disclaimer": DISCLAIMER}


class PositionReq(BaseModel):
    symbol: str
    shares: float = Field(gt=0, le=1e10)
    cost: float = Field(gt=0, le=1e6)
    buy_date: date | None = None
    note: str = ""


def value_position(r: dict, q: dict) -> dict:
    """按最新报价算一笔持仓的市值和盈亏（没扣卖出手续费）。没有报价就全部留空，不拿成本价冒充现价。"""
    px, n, paid = q.get("price"), r["shares"], r["cost"] * r["shares"]
    if not px:
        return dict.fromkeys(("price", "pct_chg", "market_value", "pnl", "pnl_pct", "today_pnl"))
    mv = round(px * n, 2)
    bought_today = bool(r["buy_date"] and q.get("date")) and str(r["buy_date"]) == q["date"]            # 当天买的，当天盈亏从买入价算起
    return {"price": px, "pct_chg": q.get("pct_chg"), "market_value": mv, "pnl": round(mv - paid, 2), "pnl_pct": px / r["cost"] - 1 if r["cost"] else None,
            "today_pnl": round(mv - paid if bought_today else (q.get("change") or 0) * n, 2)}


@router.get("/positions")
def positions():
    rows = get_db().query_dicts("SELECT * FROM positions ORDER BY id")
    meta = None
    if rows:
        try:
            q, meta = provider.get_quotes([r["symbol"] for r in rows])
        except provider.DataUnavailable:
            q = {}
        for r in rows:
            r.update(value_position(r, q.get(r["symbol"]) or {}))
    return wrap(rows, meta)


@router.post("/positions")
def position_add(req: PositionReq):
    try:
        if req.buy_date and req.buy_date > now_cn().date():
            raise ValueError("买入日期不能晚于今天")
        code, name = known_stock(req.symbol)
    except (provider.DataUnavailable, ValueError) as e:
        _err(e)
    get_db().execute("INSERT INTO positions (symbol, name, shares, cost, buy_date, note) VALUES (?,?,?,?,?,?)",
                     [code, name, req.shares, req.cost, req.buy_date, req.note])
    return {"ok": True, "symbol": code, "name": name}


@router.delete("/positions/{pid}")
def position_del(pid: int):
    get_db().execute("DELETE FROM positions WHERE id=?", [pid])
    return {"ok": True}


@router.get("/portfolio/risk")
def portfolio_risk(source: str = "positions"):
    if source == "paper":
        hs = paper.holdings()
        items = [{"symbol": h["symbol"], "name": h["name"], "shares": h["shares"]} for h in hs]
    else:
        items = get_db().query_dicts("SELECT symbol, any_value(name) AS name, sum(shares) AS shares FROM positions GROUP BY symbol")
    if not items:
        return {"data": {"error": "暂无持仓"}}
    try:
        q, _ = provider.get_quotes([i["symbol"] for i in items])
    except provider.DataUnavailable as e:
        _err(e)
    values = {i["symbol"]: ((q.get(i["symbol"]) or {}).get("price") or 0) * i["shares"] for i in items}
    missing = [s for s, v in values.items() if v <= 0]
    total = sum(values.values())
    if total <= 0:
        _err(provider.DataUnavailable("持仓均无有效报价，无法计算风险"))
    weights = {k: v / total for k, v in values.items() if v > 0}
    names = {i["symbol"]: i["name"] for i in items}
    rets = None
    for s in weights:
        try:
            df, _ = provider.get_kline(s, "daily", "hfq", live=False)
        except provider.DataUnavailable as e:
            _err(e)
        r = df.select("date", pl.col("close").pct_change().alias(s)).tail(250)
        rets = r if rets is None else rets.join(r, on="date", how="full", coalesce=True)
    rets = rets.sort("date")
    bench, _ = provider.get_index_daily(SETTINGS.benchmark_symbol)
    bret = bench.select("date", pl.col("close").pct_change().alias("bench"))
    industries = {s: provider.get_industry_of(s) for s in weights}
    res = risk.portfolio_risk(rets, weights, bret, names, industries, total)
    return {"data": {**res, "total_value": total, "missing_quotes": missing}, "disclaimer": DISCLAIMER}


# =========================== 模拟交易 ===========================
class OrderReq(BaseModel):
    symbol: str
    side: str
    shares: float = Field(gt=0, le=1e9)
    order_type: str = "market"
    limit_price: float | None = None


@router.get("/paper")
def paper_summary():
    return clean(paper.summary())


@router.post("/paper/order")
def paper_order(req: OrderReq):
    try:
        return clean(paper.place_order(req.symbol, req.side, req.shares, req.order_type, req.limit_price))
    except ValueError as e:
        _err(e, 400)
    except provider.DataUnavailable as e:
        _err(e)


@router.post("/paper/cancel/{oid}")
def paper_cancel(oid: int):
    if not paper.cancel_order(oid):
        _err(KeyError("委托不存在或已不是待成交状态"), 404)
    return {"ok": True}


class ResetReq(BaseModel):
    initial_cash: float = Field(1_000_000, gt=0, le=1e10)


@router.post("/paper/reset")
def paper_reset(req: ResetReq):
    if req.initial_cash <= 0:
        _err(ValueError("初始资金必须为正"), 400)
    return paper.reset_account(req.initial_cash)


# =========================== 监控与通知 ===========================
class AlertReq(BaseModel):
    symbol: str
    kind: str
    op: str = Field(">=", pattern="^(>|>=|<|<=)$")
    value: float = 0
    cooldown_minutes: int = Field(60, ge=1, le=7 * 24 * 60)
    note: str = ""


@router.get("/alerts/meta")
def alerts_meta():
    return {"kinds": monitor.RULE_KINDS, "ops": list(monitor.OPS), "channels": notify.CHANNEL_KINDS}


@router.get("/alerts")
def alerts():
    db = get_db()
    return clean({"rules": db.query_dicts("SELECT * FROM alert_rule ORDER BY id"),
                  "events": db.query_dicts("SELECT * FROM alert_event ORDER BY triggered_at DESC LIMIT 100"),
                  "runs": db.query_dicts("SELECT * FROM monitor_run ORDER BY id DESC LIMIT 20"),
                  "scheduler": monitor.scheduler_status()})


@router.post("/alerts")
def alert_add(req: AlertReq):
    if req.kind not in monitor.RULE_KINDS:
        _err(ValueError("未知规则类型"), 400)
    try:
        code, name = known_stock(req.symbol)
    except (provider.DataUnavailable, ValueError) as e:
        _err(e)
    get_db().execute("INSERT INTO alert_rule (symbol, name, kind, op, value, cooldown_minutes, note) VALUES (?,?,?,?,?,?,?)",
                     [code, name, req.kind, req.op, req.value, req.cooldown_minutes, req.note])
    return {"ok": True}


@router.delete("/alerts/{rid}")
def alert_del(rid: int):
    get_db().execute("DELETE FROM alert_rule WHERE id=?", [rid])
    return {"ok": True}


@router.post("/alerts/{rid}/toggle")
def alert_toggle(rid: int):
    get_db().execute("UPDATE alert_rule SET enabled = NOT enabled WHERE id=?", [rid])
    return {"ok": True}


@router.post("/alerts/run-now")
def alert_run_now():
    return monitor.run_once(force=True)


@router.post("/alerts/events/read")
def alert_read():
    get_db().execute("UPDATE alert_event SET read = true")
    return {"ok": True}


@router.post("/alerts/events/clear")
def alert_clear():
    """清空站内通知（预警规则保留）。"""
    get_db().execute("DELETE FROM alert_event")
    return {"ok": True}


class ChannelReq(BaseModel):
    kind: str
    name: str = ""
    config: dict


@router.get("/channels")
def channels():
    return {"data": notify.list_channels(), "kinds": notify.CHANNEL_KINDS}


@router.post("/channels")
def channel_add(req: ChannelReq):
    if req.kind not in notify.CHANNEL_KINDS:
        _err(ValueError("未知渠道"), 400)
    get_db().execute("INSERT INTO notify_channel (kind, name, config) VALUES (?,?,?)",
                     [req.kind, req.name or notify.CHANNEL_KINDS[req.kind]["name"], json.dumps(req.config, ensure_ascii=False)])
    return {"ok": True}


@router.delete("/channels/{cid}")
def channel_del(cid: int):
    get_db().execute("DELETE FROM notify_channel WHERE id=?", [cid])
    return {"ok": True}


@router.post("/channels/{cid}/test")
def channel_test(cid: int):
    ch = [c for c in notify.list_channels(masked=False) if c["id"] == cid]
    if not ch:
        _err(KeyError("渠道不存在"), 404)
    try:
        notify.send_one(ch[0]["kind"], ch[0]["config"], "测试消息", "这是一条来自 A-Share Quant AI 的测试通知。")
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)[:300]}
    return {"ok": True}


# =========================== 教学中心 ===========================
@router.get("/learn")
def learn_list():
    return {"data": edu.list_lessons()}


@router.get("/learn/{lid}")
def learn_get(lid: str):
    if lid not in edu.LESSONS:
        _err(KeyError("课程不存在"), 404)
    return edu.get_lesson(lid)
