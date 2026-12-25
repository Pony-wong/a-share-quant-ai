"""基本面数据（免费数据源）与“时点正确”（point-in-time）对齐。

两类用途，规则不同：

1. 当前选股（截面快照）——东方财富“业绩报表 + 资产负债表”，取最近一个【已基本披露完毕】的报告期：
   ROE、ROA（年化）、营收同比、净利润同比、资产负债率、每股经营现金流、经营现金流/每股收益、毛利率。
   每只股票附带其公告日期；只用于“今天”的选股，不进入历史回测。

2. 单只股票的历史序列——新浪财务指标 + 巨潮资讯【实际披露日期】：
   每个报告期的数值只从“实际公告日的下一个交易日”起才视为可用；巨潮查不到时用法定截止日
   （一季报 4/30、半年报 8/31、三季报 10/31、年报次年 4/30）兜底并标注。

已知且无法用免费数据解决的问题（因此【禁止】基本面因子参与历史回测）：
- 免费接口只提供“最新版本”的财务数值：若公司事后更正/追溯调整，历史上某一天实际看到的数值可能不同；
- 已退市公司的历史财务数据不完整 → 用基本面回测会引入幸存者偏差；
- 东方财富截面快照只有“当前”报告期，没有历史各时点的全市场截面。
"""
from __future__ import annotations

import re
from datetime import date, timedelta

import polars as pl

from . import cache
from .provider import GUARDS, DataUnavailable, Meta, _ak, _meta, get_calendar, normalize_symbol

BACKTEST_POLICY = ("基本面因子不参与历史回测：免费数据源只有事后可能被更正的最新财务数值、缺少退市公司数据、"
                   "且没有全市场历史时点截面，用于回测会引入未来数据泄漏和幸存者偏差。")

SNAPSHOT_FIELDS = {
    "roe": ("ROE(%)", "净资产收益率（报告期累计，东方财富口径）", 1),
    "roa": ("ROA(%)", "净利润 ÷ 平均总资产（年初与期末平均）；报告期累计，未年化，与 ROE 口径一致", 1),
    "revenue_yoy": ("营收同比(%)", "营业总收入同比增长", 1),
    "profit_yoy": ("净利润同比(%)", "归母净利润同比增长", 1),
    "debt_ratio": ("资产负债率(%)", "总负债 ÷ 总资产；金融行业天然较高", -1),
    "ocf_ps": ("每股经营现金流(元)", "经营活动现金流量净额 ÷ 总股本", 1),
    "ocf_to_eps": ("现金流/每股收益", "每股经营现金流 ÷ 每股收益；>1 表示利润有现金支撑（EPS≤0 时为空）", 1),
    "gross_margin": ("毛利率(%)", "销售毛利率", 1),
}


def _quarter_ends(today: date, n: int = 4) -> list[date]:
    out, y = [], today.year
    for yy in (y, y - 1, y - 2):
        for m, d in ((12, 31), (9, 30), (6, 30), (3, 31)):
            q = date(yy, m, d)
            if q < today:
                out.append(q)
    return sorted(out, reverse=True)[:n]


def statutory_deadline(period: date) -> date:
    """法定披露截止日：一季报 4/30，半年报 8/31，三季报 10/31，年报次年 4/30。"""
    return {3: date(period.year, 4, 30), 6: date(period.year, 8, 31), 9: date(period.year, 10, 31),
            12: date(period.year + 1, 4, 30)}[period.month]


def _num(col: str) -> pl.Expr:
    return pl.col(col).cast(pl.Utf8).str.replace_all(",", "").cast(pl.Float64, strict=False)


def _em_call(fn, attempts: int = 3, **kw):
    """东方财富批量接口偶发 ChunkedEncodingError（响应被截断），重试最多 3 次。"""
    import time
    last = None
    for i in range(attempts):
        try:
            return GUARDS["em_his"].call(fn, **kw)
        except DataUnavailable as e:
            last = e
            if "冷却中" in str(e):
                break
            time.sleep(3 * (i + 1))
    raise last


def _balance(period: date) -> pl.DataFrame:
    zc = pl.from_pandas(_em_call(_ak().stock_zcfz_em, date=period.strftime("%Y%m%d")).astype(str))
    return zc.select(pl.col("股票代码").alias("symbol"), _num("资产-总资产").alias("total_assets"),
                     _num("资产负债率").alias("debt_ratio")).unique("symbol")


def _fetch_period(period: date) -> pl.DataFrame:
    yj = pl.from_pandas(_em_call(_ak().stock_yjbb_em, date=period.strftime("%Y%m%d")).astype(str))
    a = yj.select(
        pl.col("股票代码").alias("symbol"), _num("每股收益").alias("eps"), _num("营业总收入-同比增长").alias("revenue_yoy"),
        _num("净利润-净利润").alias("net_profit"), _num("净利润-同比增长").alias("profit_yoy"),
        _num("净资产收益率").alias("roe"), _num("每股经营现金流量").alias("ocf_ps"), _num("销售毛利率").alias("gross_margin"),
        pl.col("最新公告日期").str.slice(0, 10).alias("notice_date")).unique("symbol")
    end = _balance(period)
    # ROA 分母用“平均总资产”=(年初 + 期末)/2，与新浪/教科书口径一致；年初数据缺失时退回期末总资产
    try:
        begin = _balance(date(period.year - 1, 12, 31)).select("symbol", pl.col("total_assets").alias("ta_begin"))
    except DataUnavailable:
        begin = pl.DataFrame(schema={"symbol": pl.Utf8, "ta_begin": pl.Float64})
    df = a.join(end, on="symbol", how="left").join(begin, on="symbol", how="left").with_columns(
        pl.when(pl.col("ta_begin") > 0).then((pl.col("ta_begin") + pl.col("total_assets")) / 2)
        .otherwise(pl.col("total_assets")).alias("avg_assets"))
    df = df.with_columns(
        pl.when(pl.col("avg_assets") > 0).then(pl.col("net_profit") / pl.col("avg_assets") * 100).alias("roa"),
        pl.when(pl.col("eps") > 0).then(pl.col("ocf_ps") / pl.col("eps")).alias("ocf_to_eps"),
        pl.lit(str(period)).alias("report_period"),
    )
    return df.select("symbol", "report_period", "notice_date", *SNAPSHOT_FIELDS.keys())


def get_snapshot(force: bool = False) -> tuple[pl.DataFrame, Meta]:
    """全市场基本面截面：最近一个已有 ≥3000 家公司披露的报告期（避免只用少数“早披露”公司）。缓存 1 天。"""
    key = "fund_snapshot"
    hit = cache.get_frame(key, timedelta(days=1))
    if hit and not force:
        return hit[0], _meta(hit[1], hit[2], "hit", "fin", f"报告期 {hit[0]['report_period'][0]}")
    errs = []
    for q in _quarter_ends(cache.now_cn().date()):
        if cache.now_cn().date() < q + timedelta(days=20):
            continue
        try:
            df = _fetch_period(q)
        except DataUnavailable as e:
            errs.append(f"{q}: {e}")
            continue
        if df.filter(pl.col("roe").is_not_null()).height >= 3000:
            cache.put_frame(key, df, "东方财富（业绩报表+资产负债表）")
            return df, _meta("东方财富（业绩报表+资产负债表）", cache.now_cn(), "miss", "fin", f"报告期 {q}")
        errs.append(f"{q}: 仅 {df.height} 家披露，继续向前找")
    stale = cache.get_frame_any_age(key)
    if stale:
        return stale[0], _meta(stale[1], stale[2], "stale", "fin", "；".join(errs)[:200])
    raise DataUnavailable("基本面截面获取失败：" + "；".join(errs)[:300])


def cached_snapshot() -> tuple[pl.DataFrame, Meta] | None:
    """不触发网络请求，只读缓存（选股接口用，避免一次请求等待 90 秒）。"""
    hit = cache.get_frame_any_age("fund_snapshot")
    if not hit:
        return None
    state = "hit" if cache.is_fresh(hit[2], timedelta(days=1)) else "stale"
    return hit[0], _meta(hit[1], hit[2], state, "fin", f"报告期 {hit[0]['report_period'][0]}")


# ---------------------------------------------------------------------------
# 单只股票：时点正确的历史序列
# ---------------------------------------------------------------------------
PIT_FIELDS = {
    "净资产收益率(%)": "roe", "总资产净利润率(%)": "roa", "主营业务收入增长率(%)": "revenue_yoy",
    "净利润增长率(%)": "profit_yoy", "资产负债率(%)": "debt_ratio", "每股经营性现金流(元)": "ocf_ps",
    "经营现金净流量与净利润的比率(%)": "ocf_to_profit",
}
_CATS = {"年报": 12, "半年报": 6, "一季报": 3, "三季报": 9}


def _disclosure_dates(code: str, start_year: int) -> dict[date, date]:
    """巨潮资讯：每个报告期“首次”公告日（更正公告不覆盖首次日期）。"""
    out: dict[date, date] = {}
    end = cache.now_cn().date()
    for cat, month in _CATS.items():
        pdf = GUARDS["cninfo"].call(_ak().stock_zh_a_disclosure_report_cninfo, symbol=code, market="沪深京", category=cat,
                                    start_date=f"{start_year}0101", end_date=end.strftime("%Y%m%d"))
        for title, t in zip(pdf["公告标题"].astype(str), pdf["公告时间"].astype(str)):
            m = re.search(r"(\d{4})\s*年", title)
            if not m or "取消" in title:
                continue
            y = int(m.group(1))
            period = date(y, month, 30 if month in (6, 9) else 31)
            d = date.fromisoformat(t[:10])
            if period < d and (period not in out or d < out[period]):
                out[period] = d
    return out


def pit_series(symbol: str, start_year: int = 2010) -> tuple[pl.DataFrame, Meta]:
    code = normalize_symbol(symbol)
    key = f"fund_pit:{code}"
    hit = cache.get_frame(key, timedelta(days=7))
    if hit:
        return hit[0], _meta(hit[1], hit[2], "hit", "fin")
    try:
        pdf = GUARDS["sina"].call(_ak().stock_financial_analysis_indicator, symbol=code, start_year=str(start_year))
    except DataUnavailable:
        stale = cache.get_frame_any_age(key)
        if stale:
            return stale[0], _meta(stale[1], stale[2], "stale", "fin")
        raise
    df = pl.from_pandas(pdf.astype(str))
    cols = [c for c in PIT_FIELDS if c in df.columns]
    df = df.select(pl.col("日期").str.to_date(strict=False).alias("period"),
                   *[_num(c).alias(PIT_FIELDS[c]) for c in cols]).drop_nulls("period").unique("period").sort("period")
    try:
        dd = _disclosure_dates(code, start_year)
        src_note = "巨潮资讯实际披露日"
    except DataUnavailable as e:
        dd, src_note = {}, f"巨潮资讯不可用（{e}），全部使用法定截止日"
    periods = df["period"].to_list()
    df = df.with_columns(
        pl.Series("disclosed", [dd.get(p) or statutory_deadline(p) for p in periods], dtype=pl.Date),
        pl.Series("date_source", ["实际披露日" if p in dd else "法定截止日（未查到公告）" for p in periods]),
    )
    cal, _ = get_calendar()
    df = df.with_columns(pl.Series("available_from", [cal.next_trading_day(d) for d in df["disclosed"].to_list()], dtype=pl.Date))
    src = f"新浪财经（财务指标）+ {src_note}"
    cache.put_frame(key, df, src)
    return df, _meta(src, cache.now_cn(), "miss", "fin")


def asof_join(pit: pl.DataFrame, dates: list[date]) -> pl.DataFrame:
    """把时点正确的财务序列对齐到交易日：t 日只能看到 available_from ≤ t 的最近一期。"""
    left = pl.DataFrame({"date": dates}).with_columns(pl.col("date").cast(pl.Date)).sort("date")
    right = pit.sort("available_from")
    return left.join_asof(right, left_on="date", right_on="available_from", strategy="backward")
