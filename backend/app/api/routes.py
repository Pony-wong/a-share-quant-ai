"""REST API。所有行情类响应都带 meta（数据源、抓取时间、缓存状态、延迟说明）。"""
from __future__ import annotations

import json
from datetime import date, timedelta
from typing import Any

import numpy as np
import polars as pl
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from ..config import DISCLAIMER, SETTINGS
from ..data import fundamentals, provider
from ..data.cache import now_cn
from ..db import get_db
from ..education import content as edu
from ..quant import backtest as bt
from ..quant import factors, market, ml, plain, risk, rules, signals
from ..quant.indicators import INDICATOR_COLUMNS, add_all
from ..quant.metrics import clean
from ..services import monitor, notify, paper, predlog
from . import jobs

router = APIRouter(prefix="/api")


def _err(e: Exception, code: int = 503):
    raise HTTPException(status_code=code, detail=str(e))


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
def kline(symbol: str, period: str = "daily", adjust: str = "qfq", limit: int = 1500, markers: bool = True):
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
    try:
        q, _ = provider.get_quotes([code])
        return (q.get(code) or {}).get("name", "")
    except provider.DataUnavailable:
        return ""


@router.get("/stock/{symbol}/signals")
def stock_signals(symbol: str):
    try:
        code = provider.normalize_symbol(symbol)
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
    import unicodedata
    try:
        hot, meta = provider.get_hot_list()
        spot, smeta = provider.get_spot()
    except provider.DataUnavailable as e:
        _err(e)
    norm = lambda x: "".join(unicodedata.normalize("NFKC", str(x or "")).split()).upper()  # noqa: E731
    by_code = {r["symbol"]: r for r in spot.to_dicts()}
    by_name = {norm(r["name"]): r for r in by_code.values()}
    zts = {}
    try:
        zt = provider.get_limit_pools()[0].get("zt")
        if zt is not None and not zt.is_empty():
            zts = {r["代码"]: r for r in zt.to_dicts()}
    except provider.DataUnavailable:
        pass
    rows, seen = [], set()
    for h in hot:
        r = by_code.get(h.get("symbol") or "") or by_name.get(norm(h.get("name")))
        if not r or r["symbol"] in seen:
            continue
        seen.add(r["symbol"])
        at_limit = False
        if r.get("price") and r.get("change") is not None:
            up = rules.limit_prices(r["price"] - r["change"], rules.limit_pct(r["symbol"], now_cn().date(), "ST" in r["name"]))[0]
            at_limit = abs(r["price"] - up) < 0.005
        rows.append({"symbol": r["symbol"], "name": r["name"], "price": r.get("price"), "pct_chg": r.get("pct_chg"),
                     "board": rules.board_of(r["symbol"]), **plain.explain_hot(r, zts.get(r["symbol"]), at_limit)})
        if len(rows) >= limit:
            break
    return wrap(rows, meta, spot_meta=smeta.dict())


@router.get("/stock/{symbol}/odds")
def stock_odds(symbol: str):
    """这只股票过去出现类似走势之后，真实涨跌了几次；附最近一周的公告标题（事实线索，不做因果判断）。"""
    try:
        code = provider.normalize_symbol(symbol)
        df, meta = provider.get_kline(code, "daily", "hfq", live=False)
    except (provider.DataUnavailable, ValueError) as e:
        _err(e)
    res = plain.after_similar_days(df, [rules.limit_pct(code, d) for d in df["date"].to_list()])
    try:
        res["notices"] = provider.get_notices(code, 7)[0][:2]
    except Exception:  # noqa: BLE001  公告只是补充信息，失败不影响主体
        res["notices"] = []
    return wrap({**res, "date": str(df["date"][-1])}, meta)


@router.get("/stock/{symbol}/plain")
def stock_plain(symbol: str):
    """大白话总结：只用已缓存的全市场快照和财报，不触发额外的大批量下载。"""
    try:
        code = provider.normalize_symbol(symbol)
        df, meta = provider.get_kline(code, "daily", "qfq", live=False)
    except (provider.DataUnavailable, ValueError) as e:
        _err(e)
    quote = {}
    try:
        quote = provider.get_quotes([code])[0].get(code) or {}
    except provider.DataUnavailable:
        pass
    name = quote.get("name") or ""
    spot = provider.cache.get_frame_any_age("spot")
    snap = fundamentals.cached_snapshot()
    fund = None
    if snap is not None:
        rows = snap[0].filter(pl.col("symbol") == code).to_dicts()
        fund = rows[0] if rows else None
    res = plain.summarize(df, signals.analyze(df, is_st="ST" in name), quote.get("pe_ttm"),
                          spot[0]["pe_ttm"].to_list() if spot else None, fund)
    if "ST" in name:
        res["headline"] = "这是风险警示股（ST），有退市风险。" + res["headline"]
    return wrap({**res, "symbol": code, "name": name, "price": quote.get("price"), "pct_chg": quote.get("pct_chg")}, meta)


@router.get("/stock/{symbol}/rule-stats")
def rule_stats(symbol: str):
    try:
        df, meta = provider.get_kline(symbol, "daily", "hfq", live=False)
    except (provider.DataUnavailable, ValueError) as e:
        _err(e)
    return wrap(signals.all_rule_stats(df), meta)


@router.get("/stock/{symbol}/financials")
def financials(symbol: str):
    try:
        data, meta = provider.get_financials(symbol)
    except (provider.DataUnavailable, ValueError) as e:
        _err(e)
    return wrap(data, meta)


@router.get("/stock/{symbol}/quality")
def data_quality(symbol: str):
    """日线数据质量报告（不复权价格）。"""
    try:
        code = provider.normalize_symbol(symbol)
        bars, meta = provider.get_daily_bars(code)
        cal, _ = provider.get_calendar()
    except (provider.DataUnavailable, ValueError) as e:
        _err(e)
    return wrap(provider.quality_report(bars.select("date", "open", "high", "low", "close"), cal, code), meta)


@router.get("/stock/{symbol}/fundamentals-pit")
def fundamentals_pit(symbol: str):
    """时点正确的财务指标序列：每期数据从实际公告日的下一个交易日起才可用。"""
    try:
        df, meta = fundamentals.pit_series(symbol)
    except (provider.DataUnavailable, ValueError) as e:
        _err(e)
    return wrap({"rows": df.sort("period", descending=True).to_dicts(), "policy": fundamentals.BACKTEST_POLICY,
                 "note": "“可用日”= 公告日的下一个交易日（公告多在盘后发布）。数值为数据源当前版本，若公司事后更正，"
                         "历史当时看到的数值可能不同。"}, meta)


@router.get("/stock/{symbol}/notices")
def notices(symbol: str, days: int = 180):
    try:
        data, meta = provider.get_notices(symbol, days)
    except (provider.DataUnavailable, ValueError) as e:
        _err(e)
    return wrap(data, meta)


@router.get("/stock/{symbol}/fundflow")
def fundflow(symbol: str):
    try:
        data, meta = provider.get_fund_flow(symbol)
    except (provider.DataUnavailable, ValueError) as e:
        _err(e)
    return wrap(data, meta)


@router.get("/stock/{symbol}/profile")
def profile(symbol: str):
    try:
        data, meta = provider.get_profile(symbol)
    except Exception as e:  # noqa: BLE001
        _err(e)
    return wrap(data, meta)


# =========================== 市场 ===========================
@router.get("/market/overview")
def market_overview():
    errors = []
    spot, smeta = None, None
    try:
        spot, smeta = provider.get_spot()
    except provider.DataUnavailable as e:
        errors.append(str(e))
    pools, pmeta = {}, None
    try:
        pools, pmeta = provider.get_limit_pools()
    except provider.DataUnavailable as e:
        errors.append(str(e))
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
                  "meta": {"spot": smeta.dict() if smeta else None, "pools": pmeta.dict() if pmeta else None}, "errors": errors})


@router.get("/market/rotation")
def market_rotation():
    ranks, metas, errors = {}, [], []
    try:
        s, m = provider.get_industry_summary()
        ranks["今日"] = s.select("name", "pct_chg")
        metas.append(m.dict())
    except provider.DataUnavailable as e:
        errors.append(str(e))
        s = None
    for h in ("5日排行", "10日排行", "20日排行"):
        try:
            df, m = provider.get_industry_rank(h)
            ranks[h.replace("排行", "")] = df
            metas.append(m.dict())
        except provider.DataUnavailable as e:
            errors.append(str(e))
    rot = market.rotation_matrix(ranks)
    return clean({"rotation": rot, "summary": s.to_dicts() if s is not None else [], "meta": metas[0] if metas else None, "errors": errors})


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
    try:
        data, meta = provider.get_hot_list()
    except provider.DataUnavailable as e:
        _err(e)
    return wrap(data[:50], meta)


@router.get("/market/sentiment-history")
def sentiment_history(days: int = 15):
    cal, _ = provider.get_calendar()
    end = cal.last_complete_bar_date(now_cn())
    out = []
    for d in cal.recent(min(days, 30), end):
        try:
            pools, _ = provider.get_limit_pools(d)
        except provider.DataUnavailable:
            continue
        zt, dt, zb = (pools.get(k) for k in ("zt", "dt", "zb"))
        if zt is None:
            continue
        out.append({"date": str(d), "limit_up": len(zt), "limit_down": len(dt) if dt is not None else None,
                    "broken": len(zb) if zb is not None else None,
                    "max_lianban": int(zt["连板数"].max()) if not zt.is_empty() else 0})
    return {"data": out, "meta": {"source": "东方财富涨跌停池", "note": "历史涨跌停数据可回溯约近一个月"}}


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
    top: int = 50
    tech: dict = Field(default_factory=dict)   # {ma_bull, macd_above, above_ma20, rsi_min, rsi_max, max_vol, top_k}


def _screen(req: ScreenReq, progress=None) -> dict:
    spot, meta = provider.get_spot()
    p = factors.PRESETS.get(req.preset or "", {})
    filters = req.filters or p.get("filters", [])
    weights = req.weights or p.get("weights", {})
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
    universe = len(df)
    df = factors.apply_filters(df, filters)
    passed = len(df)
    df = factors.score(df, weights, req.directions)
    result = df.head(max(req.top, 1))
    rows = result.to_dicts()
    tech_note = None
    if req.tech and any(v not in (None, False) for k, v in req.tech.items() if k != "top_k"):
        k = min(int(req.tech.get("top_k", 30)), 60)
        cands = rows[:k]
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
        rows = kept
        tech_note = f"对因子得分前 {len(cands)} 名进行了技术面检查，{len(kept)} 只通过"
    return clean({"rows": rows, "universe": universe, "passed_filters": passed, "filters": filters, "weights": weights,
                  "tech_note": tech_note, "meta": meta.dict(), "fund_note": fund_note,
                  "warning": "因子值来自实时快照（当前时点），适合当下筛选；若要检验因子历史有效性需使用时点数据，避免未来函数。"})


@router.post("/screener/run")
def screener_run(req: ScreenReq):
    if req.tech and any(v not in (None, False) for k, v in req.tech.items() if k != "top_k"):
        return {"job_id": jobs.submit("screener", lambda p: _screen(req, p))}
    try:
        return _screen(req)
    except provider.DataUnavailable as e:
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
        code = provider.normalize_symbol(req.symbol)
        bars, meta = provider.get_daily_bars(code)
        bench, bmeta = provider.get_benchmark_daily()
    except (provider.DataUnavailable, ValueError) as e:
        _err(e)
    name = _name_of(code)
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
            syms = req.symbols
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
        code = provider.normalize_symbol(symbol)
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
        res["logged"] = {"id": rec["id"], "hash": rec["hash"], "eligible": rec["eligible"], "entry_date": str(rec["entry_date"])} if rec else None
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
        except provider.DataUnavailable:
            pass
    return wrap(rows, meta)


@router.post("/watchlist")
def watch_add(req: WatchReq):
    code = provider.normalize_symbol(req.symbol)
    name = _name_of(code)
    get_db().execute("INSERT OR REPLACE INTO watchlist (symbol, name, note, added_at) VALUES (?,?,?,?)", [code, name, req.note, now_cn()])
    return {"ok": True, "symbol": code, "name": name}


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
    get_db().execute("DELETE FROM watchlist WHERE symbol=?", [provider.normalize_symbol(symbol)])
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
            qq = q.get(r["symbol"]) or {}
            r["price"] = qq.get("price")
            r["pct_chg"] = qq.get("pct_chg")
            px = r["price"] or r["cost"]
            r["market_value"] = px * r["shares"]
            r["pnl"] = (px - r["cost"]) * r["shares"]
            r["pnl_pct"] = px / r["cost"] - 1 if r["cost"] else None
            r["today_pnl"] = (qq.get("change") or 0) * r["shares"]
    return wrap(rows, meta)


@router.post("/positions")
def position_add(req: PositionReq):
    code = provider.normalize_symbol(req.symbol)
    get_db().execute("INSERT INTO positions (symbol, name, shares, cost, buy_date, note) VALUES (?,?,?,?,?,?)",
                     [code, _name_of(code), req.shares, req.cost, req.buy_date, req.note])
    return {"ok": True}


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
    code = provider.normalize_symbol(req.symbol)
    get_db().execute("INSERT INTO alert_rule (symbol, name, kind, op, value, cooldown_minutes, note) VALUES (?,?,?,?,?,?,?)",
                     [code, _name_of(code), req.kind, req.op, req.value, req.cooldown_minutes, req.note])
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
