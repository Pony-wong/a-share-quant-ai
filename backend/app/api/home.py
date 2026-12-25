"""首页用的接口：今天的行情、热搜解读、热搜成绩单、用户偏好、系统状态、词典。

首页要一点就开，所以这里只读缓存：旧的先显示、同时在后台更新。
任何一块取不到都只影响它自己，原因用大白话写进 errors，不会让整页打不开。
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from typing import Any, Callable

import polars as pl
from fastapi import APIRouter, Body, HTTPException

from ..config import CN_TZ
from ..data import provider
from ..data.cache import fetch_info, now_cn
from ..data.calendar import AFTERNOON, MORNING, TradingCalendar
from ..db import get_db
from ..quant import plain, rules
from ..services import hot as hot_service
from ..services import settings
from .routes import wrap

router = APIRouter(prefix="/api")
log = logging.getLogger("home")

HOME_INDICES = ("sh000001", "sz399001", "sz399006")       # 上证指数、深证成指、创业板指
HOT_ROWS = 10


# ---------------------------------------------------------------------------
# 日期的说法：只有今天的行情才说“今天”
# ---------------------------------------------------------------------------
def _week(d: date) -> str:
    return "周" + "一二三四五六日"[d.weekday()]


def _weeks_apart(a: date, b: date) -> int:
    """b 在 a 之后第几周（周一算一周的开始）。"""
    return ((b - timedelta(days=b.weekday())) - (a - timedelta(days=a.weekday()))).days // 7


def day_label(d: date) -> str:
    return f"{d.month} 月 {d.day} 日 {_week(d)}"


def past_day(d: date, today: date) -> str:
    """今天 / 昨天 / 周五 / 上周五；更早的直接写日期。"""
    if (today - d).days in (0, 1):
        return "今天" if d == today else "昨天"
    weeks = _weeks_apart(d, today)
    return _week(d) if weeks == 0 else f"上{_week(d)}" if weeks == 1 else f"{d.month} 月 {d.day} 日"


def next_open(cal: TradingCalendar, now: datetime) -> tuple[datetime | None, str | None]:
    """下一次开盘的时刻和说法；正在交易时没有。"""
    state, today = cal.session_state(now), now.date()
    if state == "交易中":
        return None, None
    if state == "午间休市":
        return datetime.combine(today, AFTERNOON[0], tzinfo=CN_TZ), "今天 13:00 继续交易"
    if state in ("盘前", "集合竞价"):
        return datetime.combine(today, MORNING[0], tzinfo=CN_TZ), "今天 9:30 开盘"
    d = cal.next_trading_day(today)
    weeks = _weeks_apart(today, d)
    word = "明天" if (d - today).days == 1 else _week(d) if weeks == 0 else f"下{_week(d)}" if weeks == 1 else day_label(d)
    return datetime.combine(d, MORNING[0], tzinfo=CN_TZ), f"{word} 9:30 开盘"


def quote_time_text(cal: TradingCalendar, now: datetime, day: date, at: datetime, settled: bool, stale: bool, refreshing: bool) -> str:
    """一句话说清这份行情是什么时候的。"""
    s = "这是今天" if day == now.date() else f"这是 {day.month} 月 {day.day} 日（{_week(day)}）"
    s += "收盘时的行情" if settled else f"{' ' if s.endswith('天') else ''}{at.hour}:{at.minute:02d} 的行情"
    if stale:
        return s + ("，正在更新成最新的。" if refreshing else "，最新的暂时拿不到。")
    state = cal.session_state(now)
    return s + {"交易中": "，价格还在变。", "午间休市": "，下午 1 点继续交易。", "已收盘": "。" if settled else "，收盘价还没最后确定。",
                "休市": "，今天休市。"}.get(state, "，今天还没开盘。")


# ---------------------------------------------------------------------------
# 今天市场怎么样
# ---------------------------------------------------------------------------
def out_of_ten(*counts: int) -> list[int]:
    """把几类数量换算成“每 10 只里约几只”，合计一定是 10（最大余数法，直接四舍五入可能加出 11 或 9）。"""
    total = sum(counts)
    if not total:
        return [0] * len(counts)
    exact = [c * 10 / total for c in counts]
    out = [int(x) for x in exact]
    for i in sorted(range(len(counts)), key=lambda i: exact[i] - out[i], reverse=True)[:10 - sum(out)]:
        out[i] += 1
    return out


def _limit_counts(spot: pl.DataFrame) -> tuple[int | None, int | None]:
    """按交易所给出的涨跌停价数涨停、跌停只数（含 ST 股）。旧快照没有这两列数据时返回 None，不猜。"""
    known = spot.filter((pl.col("limit_up") > 0) & (pl.col("limit_down") > 0))
    if len(known) < 0.9 * len(spot):
        return None, None
    return (known.filter(pl.col("price") >= pl.col("limit_up") - 0.001).height,
            known.filter(pl.col("price") <= pl.col("limit_down") + 0.001).height)


def market_card(spot: pl.DataFrame, day: date, now: datetime, live: bool, when: str) -> dict | None:
    """全市场涨跌概况。spot 为全市场快照，day 是它所属的交易日，live 表示正在交易、数字还会变。"""
    rows = spot.filter(pl.col("price").is_not_null())
    traded = rows.filter((pl.col("volume").fill_null(0) > 0) & pl.col("pct_chg").is_not_null())
    if len(traded) < 0.2 * len(rows) or traded.is_empty():       # 开盘前行情源会清零，这时的数字没有意义
        return None
    up, down = traded.filter(pl.col("pct_chg") > 0).height, traded.filter(pl.col("pct_chg") < 0).height
    n = len(traded)
    flat = n - up - down
    up10, down10, _ = out_of_ten(up, down, flat)
    tone = "up" if up / n >= 0.55 else "down" if down / n >= 0.55 else "flat"
    word = past_day(day, now.date()) + ("到现在，" if live else "")
    if tone == "flat":
        title = f"{word}涨的和跌的差不多"
    else:
        a, b, share = ("涨", "跌", up / n) if tone == "up" else ("跌", "涨", down / n)
        title = f"{word}{a}的比{b}的多" if share < 0.8 else f"{word}大部分股票{'在' + a if live else '都' + a + '了'}"
    median = float(traded["pct_chg"].median())
    limit_up, limit_down = _limit_counts(traded)
    text = f"每 10 只股票里，大约 {up10} 只涨、{down10} 只跌。"
    text += "把所有股票按涨跌排队，正中间那只" + (f"{'涨' if median > 0 else '跌'}了 {abs(median):.1f}%。" if abs(median) >= 0.05 else "基本没动。")
    if limit_up is not None:
        text += f"涨停 {limit_up} 只、跌停 {limit_down} 只（含 ST 股）。"
    return {"up": up, "down": down, "flat": flat, "suspended": len(rows) - n, "total": len(rows), "up10": up10, "down10": down10,
            "tone": tone, "title": title, "text": text + when, "limit_up": limit_up, "limit_down": limit_down,
            "median_pct": round(median, 2), "amount": float(traded["amount"].sum())}


# ---------------------------------------------------------------------------
# 大家都在搜什么
# ---------------------------------------------------------------------------
def hot_rows(hot: list[dict], spot: pl.DataFrame, zts: dict[str, dict], boards: list[str], followed: set[str], limit: int = HOT_ROWS) -> list[dict]:
    """热度榜 + 全市场快照 + 涨停池，翻译成大白话。不排“谁更会涨”。"""
    codes = {h.get("symbol") or "" for h in hot}
    if "" in codes:                                               # 有的来源只给名称，按名称找代码
        by_name = {plain.tidy_name(n).upper(): s for s, n in spot.select("symbol", "name").rows()}
        hot = [h if h.get("symbol") else {**h, "symbol": by_name.get(plain.tidy_name(h.get("name")).upper())} for h in hot]
        codes = {h["symbol"] for h in hot if h["symbol"]}
    quotes = {r["symbol"]: r for r in spot.filter(pl.col("symbol").is_in(list(codes))).to_dicts()}
    out, seen = [], set()
    for h in hot:
        r = quotes.get(h.get("symbol"))
        if r is None or r["symbol"] in seen:
            continue
        seen.add(r["symbol"])
        code, price = r["symbol"], r.get("price")
        tag = plain.tag_of(r)
        can_buy, note = plain.buyable(code, r["name"], boards)
        out.append({"rank": len(out) + 1, "symbol": code, "name": plain.tidy_name(r["name"]), "price": price, "pct_chg": r.get("pct_chg"),
                    "tag": tag, "board": rules.board_of(code), "can_buy": can_buy, "buy_note": note,
                    "lot_cost": round(price * rules.lot_size(code), 2) if price else None, "followed": code in followed,
                    **plain.explain_hot(r, zt=zts.get(code), tag=tag)})
        if len(out) >= limit:
            break
    return out


# ---------------------------------------------------------------------------
# 接口
# ---------------------------------------------------------------------------
class _Parts:
    """收集首页的各个部分：每块单独兜底，并记下有没有正在后台更新。"""

    def __init__(self):
        self.errors: list[str] = []
        self.refreshing = False

    def run(self, name: str, fn: Callable[[], Any], default: Any = None) -> Any:
        try:
            return fn()
        except provider.DataUnavailable as e:
            self.errors.append(f"{name}暂时拿不到：{str(e)[:120]}")
        except Exception:  # noqa: BLE001  一块出错不能拖垮整页，原因写进日志
            log.exception("首页的“%s”出错", name)
            self.errors.append(f"{name}暂时显示不了，稍后再试")
        return default

    def load(self, name: str, key: str, fn: Callable[..., tuple[Any, provider.Meta]], optional: bool = False) -> tuple[Any, provider.Meta | None]:
        """只读缓存。从来没抓过的放到后台去抓，这次先空着，绝不让页面等。optional：锦上添花的数据，缺了不用告诉用户。"""
        def go():
            if not get_db().execute("SELECT 1 FROM blob_cache WHERE key = ?", [key]):
                busy = provider.refresh_in_background(key, lambda: fn(wait=True))
                self.refreshing |= busy
                if not optional:
                    self.errors.append(f"还没有{name}，正在下载，通常十几秒就好" if busy else f"{name}暂时拿不到，过一会儿会自动再试")
                return None, None
            data, meta = fn()
            busy = bool(meta.extra.get("refreshing"))
            self.refreshing |= busy
            if meta.cache == "stale" and not busy and not optional:
                at = datetime.fromisoformat(meta.fetched_at)
                self.errors.append(f"{name}暂时更新不了，显示的是 {at.month} 月 {at.day} 日 {at.hour}:{at.minute:02d} 的数据")
            return data, meta
        return self.run(name, go, (None, None))


@router.get("/home")
def home():
    now, parts = now_cn(), _Parts()
    cal, _ = provider.get_calendar()
    spot, smeta = parts.load("全市场行情", "spot", provider.get_spot)
    day = date.fromisoformat(smeta.extra["date"]) if smeta else cal.quote_date(now)
    settled = smeta.extra["settled"] if smeta else day < now.date() or cal.is_closed_for_day(now)

    def market():
        if spot is None:
            return None
        at, stale = datetime.fromisoformat(smeta.fetched_at), smeta.cache == "stale"
        live = day == now.date() and not settled and cal.session_state(now) in ("交易中", "午间休市")
        when = quote_time_text(cal, now, day, at, settled, stale, bool(smeta.extra.get("refreshing")))
        return market_card(spot, day, now, live, when)

    def hot():
        rows, meta = parts.load("热搜榜", "hot:list", provider.get_hot_list)
        if rows is None or spot is None:
            return {"source": meta.source if meta else "", "rows": []}
        zt, _ = parts.load("涨停名单", f"pool:zt:{day}", lambda wait=False: provider._pool("zt", day, wait), optional=True)
        zts = {r["代码"]: r for r in zt.to_dicts()} if zt is not None and not zt.is_empty() else {}
        followed = {r[0] for r in get_db().execute("SELECT symbol FROM watchlist")}
        return {"source": meta.source, "rows": hot_rows(rows, spot, zts, settings.get()["boards"], followed)}

    def indices():
        rows, _ = parts.load("大盘指数", "indices", provider.get_index_quotes)
        by = {r["symbol"]: r for r in rows or []}
        return [{k: by[s].get(k) for k in ("symbol", "name", "price", "pct_chg")} for s in HOME_INDICES if s in by]

    opens_at, opens_text = next_open(cal, now)
    data = {
        "session": {"state": cal.session_state(now), "date": str(day), "label": day_label(day), "settled": settled,
                    "next_open": opens_at.isoformat() if opens_at else None, "next_label": opens_text},
        "market": parts.run("市场概况", market), "indices": parts.run("大盘指数", indices, []),
        "hot": parts.run("热搜解读", hot, {"source": "", "rows": []}),
    }
    data.update(refreshing=parts.refreshing, errors=parts.errors)
    return wrap(data, smeta or provider.Meta(source="", fetched_at="", cache="miss"))


@router.get("/hot/report")
def hot_report():
    """跟着热搜买，后来怎么样。只用存下来的榜单和日线计算；缺的在后台补。"""
    data = hot_service.report()
    busy = hot_service.needs_update() and provider.refresh_in_background("hot:daily", hot_service.daily_update)
    last = fetch_info(hot_service.LOG_KEY)
    note = "正在后台补记最近几天的热搜和价格" if busy else "" if data["follow"] else "历史数据还没准备好，过一会儿会自动再试"
    return wrap(data, provider.Meta(
        source="百度股市通热搜（15 点）+ 新浪财经日线", fetched_at=last[1].isoformat(timespec="seconds") if last else "", cache="hit",
        delay="每个交易日收盘后更新", note=note, extra={"refreshing": busy}))


def _local(source: str) -> provider.Meta:
    return provider.Meta(source=source, fetched_at=now_cn().isoformat(timespec="seconds"), cache="hit")


@router.get("/settings")
def get_settings():
    return wrap(settings.get(), _local("本机设置"))


@router.put("/settings")
def put_settings(patch: Any = Body(None)):
    try:
        return wrap(settings.update(patch), _local("本机设置"))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@router.get("/system")
def system():
    """后台任务、备份、交易日历、数据源的状态：出了什么问题，都要能在页面上看到。"""
    cal, cmeta = provider.get_calendar()
    parts = _Parts()

    def jobs():
        from ..services import joblog
        return joblog.latest()

    def backups():
        from ..services import backup
        return backup.status()
    return wrap({
        "jobs": parts.run("后台任务记录", jobs, []), "backup": parts.run("备份状态", backups),
        "calendar": {"until": str(cal.days[-1]), "official_years": cmeta.extra.get("official_years", []),
                     "approx_years": cmeta.extra.get("approx_years", []), "note": cmeta.note},
        "sources": provider.source_status(), "errors": parts.errors}, _local("本机"))


@router.get("/glossary")
def glossary():
    from ..education.glossary import get_glossary
    return wrap(get_glossary(), _local("平台自带词典"))
