"""数据提供层：封装 AKShare 及公开行情接口，负责多源回退、限流熔断与缓存。

原则：
1. 只使用免费、公开、无需 VPN 的数据源；
2. 每次返回都带 meta（来源 / 抓取时间 / 是否缓存 / 延迟说明）；
3. 所有数据源都失败时抛出 DataUnavailable，绝不编造数据。
"""
from __future__ import annotations

import contextlib
import logging
import re
import threading
import time
import warnings
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from datetime import time as dtime
from typing import Any, Callable

import httpx
import pandas as pd
import polars as pl

from ..config import CN_TZ, SETTINGS
from . import cache
from .calendar import TradingCalendar, weekday_fallback_calendar

warnings.filterwarnings("ignore")
log = logging.getLogger("provider")
logging.getLogger("httpx").setLevel(logging.WARNING)   # 它会把整条网址写进日志，批量行情一条就有几千个字符


class DataUnavailable(RuntimeError):
    """所有数据源都无法获取数据。"""


class BadSymbol(ValueError):
    """用户输入的不是有效股票代码（接口层统一返回 400，而不是 500）。"""


# ---------------------------------------------------------------------------
# 元数据
# ---------------------------------------------------------------------------
DELAY_NOTES = {
    "quote": "免费公开网页快照，通常延迟数秒，非交易所授权行情",
    "spot": "全市场快照，抓取约 15 秒，期间价格仍在变化；收盘后为当日收盘行情",
    "daily": "日K 在收盘后约 15:30 更新；盘中最后一根为由实时快照合成的临时 K 线",
    "fin": "按报告期披露，上市公司公告后更新",
    "notice": "巨潮资讯网（证监会指定披露平台），公告发布后即可获取",
    "board": "板块数据来自同花顺/东方财富网页，盘中延迟约 1–3 分钟",
    "pool": "涨跌停池来自东方财富，盘中延迟约 1 分钟，收盘后为当日终值",
    "calendar": "新浪财经交易日历",
}


@dataclass
class Meta:
    source: str
    fetched_at: str
    cache: str = "miss"            # hit / miss / stale
    delay: str = ""
    note: str = ""
    extra: dict = field(default_factory=dict)

    def dict(self) -> dict:
        return asdict(self)


def _meta(source: str, fetched_at: datetime, cache_state: str, kind: str, note: str = "") -> Meta:
    return Meta(source=source, fetched_at=fetched_at.astimezone(CN_TZ).isoformat(timespec="seconds"),
                cache=cache_state, delay=DELAY_NOTES.get(kind, ""), note=note)


# ---------------------------------------------------------------------------
# 限流 + 熔断
# ---------------------------------------------------------------------------
# mini_racer 的 V8 引擎不能多线程并发使用：并发时会让整个进程崩溃（不是 Python 异常，捕获不到）。
_JS_LOCK = threading.Lock()


class SourceGuard:
    """每个数据源一个：保证请求间隔，连续失败或被限流时进入冷却期，避免把 IP 拉黑。"""

    def __init__(self, name: str, min_interval: float, cooldown: float = 300, js: bool = False):
        self.name = name
        self.js = js                      # AKShare 对该源使用 V8（mini_racer）解密，必须全局串行
        self.min_interval = min_interval
        self.cooldown = cooldown
        self._last = 0.0
        self._open_until = 0.0
        self._fails = 0
        self._lock = threading.Lock()

    def available(self) -> bool:
        return time.monotonic() >= self._open_until

    def status(self) -> dict:
        left = max(0.0, self._open_until - time.monotonic())
        return {"source": self.name, "available": left == 0, "cooldown_left_s": round(left), "fails": self._fails}

    def call(self, fn: Callable, *args, _js: bool | None = None, **kwargs):
        if not self.available():
            raise DataUnavailable(f"{self.name} 冷却中（约 {int(self._open_until - time.monotonic())} 秒后重试）")
        with self._lock:
            wait = self.min_interval - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
        try:
            with _JS_LOCK if (self.js if _js is None else _js) else contextlib.nullcontext():
                result = fn(*args, **kwargs)
        except Exception as e:  # noqa: BLE001 —— 第三方库异常类型繁多
            self._fails += 1
            msg = str(e)
            rate_limited = "限流" in msg or "RateLimit" in type(e).__name__ or "429" in msg
            if rate_limited:
                self._open_until = time.monotonic() + max(self.cooldown, 600)
            elif self._fails >= 3:
                self._open_until = time.monotonic() + self.cooldown
            raise DataUnavailable(f"{self.name}: {type(e).__name__}: {msg[:160]}") from e
        self._fails = 0
        return result


GUARDS = {
    "em": SourceGuard("东方财富行情", 0.6, cooldown=600),        # push2：全市场快照
    "em_his": SourceGuard("东方财富历史", 0.6, cooldown=600),    # push2his：K线、资金流
    "em_pool": SourceGuard("东方财富涨停池", 0.6, cooldown=300),  # push2ex：涨跌停池
    "em_hot": SourceGuard("东方财富人气榜", 0.6, cooldown=600),
    "sina": SourceGuard("新浪财经", SETTINGS.request_min_interval, js=True),
    "tx": SourceGuard("腾讯财经", SETTINGS.request_min_interval),
    "ths": SourceGuard("同花顺", 1.5, js=True),
    "cninfo": SourceGuard("巨潮资讯", 0.5, js=True),
    "baidu": SourceGuard("百度股市通", 0.5),
    "csindex": SourceGuard("中证指数公司", 1.0),
}


def source_status() -> list[dict]:
    return [g.status() for g in GUARDS.values()]


def _ak():
    import akshare as ak  # 延迟导入：akshare 导入较慢
    return ak


# ---------------------------------------------------------------------------
# “先给旧数据、后台更新”：页面不等慢接口
# ---------------------------------------------------------------------------
_bg_lock = threading.Lock()
_bg_running: set[str] = set()
_bg_failed: dict[str, float] = {}
_key_locks: dict[str, threading.Lock] = {}
BG_RETRY_S = 60


def refresh_in_background(key: str, fn: Callable[[], Any]) -> bool:
    """后台线程执行 fn。同一个 key 同时只跑一个；失败后 60 秒内不再重试，避免不停请求出问题的数据源。
    返回 True 表示正在更新，页面过几秒再来取就行。"""
    with _bg_lock:
        if key in _bg_running:
            return True
        if time.monotonic() - _bg_failed.get(key, -1e9) < BG_RETRY_S:
            return False
        _bg_running.add(key)

    def run():
        try:
            fn()
            _bg_failed.pop(key, None)
        except Exception as e:  # noqa: BLE001
            _bg_failed[key] = time.monotonic()
            log.warning("后台更新 %s 失败：%s", key, str(e)[:300])
        finally:
            with _bg_lock:
                _bg_running.discard(key)
    threading.Thread(target=run, name=f"refresh-{key}", daemon=True).start()
    return True


def _serve(key: str, kind: str, fetch: Callable[[], tuple[pl.DataFrame, str]], fresh: Callable[[datetime], bool],
           wait: bool = False, note: str = "") -> tuple[pl.DataFrame, Meta]:
    """统一的取数流程：
    - 缓存仍然有效 → 直接用；
    - 缓存过期且 wait=False → 立刻返回旧数据（标为 stale，并写明正在更新），后台去抓新的；
    - 没有缓存，或 wait=True（后台任务）→ 等待抓取；抓不到但有旧数据时返回旧数据并说明原因。
    缓存时间记录的是【开始】抓取的时刻，因此“收盘前开始、收盘后结束”的快照不会被当成收盘行情。"""
    def refresh() -> tuple[pl.DataFrame, Meta]:
        with _bg_lock:
            lock = _key_locks.setdefault(key, threading.Lock())
        with lock:
            again = cache.get_frame_any_age(key)      # 等锁期间可能已经被别的请求更新
            if again and fresh(again[2]):
                return again[0], _meta(again[1], again[2], "hit", kind, note)
            started = cache.now_cn()
            df, src = fetch()
            cache.put_frame(key, df, src, at=started)
            return df, _meta(src, started, "miss", kind, note)

    hit = cache.get_frame_any_age(key)
    if hit and fresh(hit[2]):
        return hit[0], _meta(hit[1], hit[2], "hit", kind, note)
    if hit and not wait:
        busy = refresh_in_background(key, refresh)
        m = _meta(hit[1], hit[2], "stale", kind, "正在后台更新，先显示上一次的数据" if busy else "暂时更新不了，先显示上一次的数据")
        m.extra["refreshing"] = busy
        return hit[0], m
    try:
        return refresh()
    except DataUnavailable as e:
        if hit:
            return hit[0], _meta(hit[1], hit[2], "stale", kind, f"更新失败，先显示上一次的数据：{e}")
        raise


def _market_fresh(live_ttl: timedelta) -> Callable[[datetime], bool]:
    """行情类数据的有效期：交易时段看时长，其余时间看是否在最近一次收盘（或午休）之后抓取。"""
    cal, _ = get_calendar()
    now = cache.now_cn()
    return lambda at: cal.is_current(at, now, live_ttl)


# ---------------------------------------------------------------------------
# 代码规范化
# ---------------------------------------------------------------------------
def normalize_symbol(symbol: str) -> str:
    """返回 6 位数字代码。接受 600519 / sh600519 / 600519.SH 等写法。"""
    s = re.sub(r"[^0-9]", "", str(symbol))
    if len(s) != 6:
        raise BadSymbol(f"“{symbol}”不是有效的股票代码，应为 6 位数字")
    return s


def market_prefix(code: str) -> str:
    code = normalize_symbol(code)
    if code.startswith(("6", "9")) and not code.startswith("920"):
        return "sh"
    if code.startswith(("4", "8", "920")):
        return "bj"
    return "sz"


def full_symbol(code: str) -> str:
    return market_prefix(code) + normalize_symbol(code)


# ---------------------------------------------------------------------------
# 交易日历
# ---------------------------------------------------------------------------
_cal: TradingCalendar | None = None
_cal_meta: Meta | None = None
_cal_checked: datetime | None = None
_cal_lock = threading.Lock()
CAL_RECHECK = timedelta(hours=12)       # 服务可能连续运行几个月，日历不能只在启动时读一次


def _build_calendar(df: pl.DataFrame, src: str, at: datetime, state: str, today: date) -> tuple[TradingCalendar, Meta]:
    from .calendar import OFFICIAL_SOURCE, extend_days
    days, official, approx = extend_days(df["trade_date"].to_list(), date(today.year + 1, 12, 31))
    notes = [f"{y} 年按{OFFICIAL_SOURCE[y]}补全" for y in official]
    notes += [f"{y} 年休市安排尚未公布，暂按工作日估算" for y in approx]
    meta = _meta(src, at, state, "calendar", "；".join(notes))
    meta.extra = {"source_until": str(df["trade_date"].max()), "official_years": official, "approx_years": approx}
    return TradingCalendar(days), meta


def _fetch_calendar() -> pl.DataFrame:
    df = pl.from_pandas(GUARDS["sina"].call(_ak().calendar_trade_date_hist_sina)).with_columns(pl.col("trade_date").cast(pl.Date))
    cache.put_frame("calendar", df, "新浪财经")
    return df


def _refresh_calendar() -> None:
    global _cal, _cal_meta, _cal_checked
    df, now = _fetch_calendar(), cache.now_cn()
    with _cal_lock:
        _cal, _cal_meta = _build_calendar(df, "新浪财经", now, "miss", now.date())
        _cal_checked = now


def get_calendar() -> tuple[TradingCalendar, Meta]:
    global _cal, _cal_meta, _cal_checked
    now = cache.now_cn()
    if _cal is not None and now - _cal_checked < CAL_RECHECK:
        return _cal, _cal_meta
    with _cal_lock:
        if _cal is not None and now - _cal_checked < CAL_RECHECK:
            return _cal, _cal_meta
        hit = cache.get_frame_any_age("calendar")
        # 数据源快用完时（每年 12 月）每天检查一次有没有补上新一年，平时 7 天一次
        running_out = bool(hit) and hit[0]["trade_date"].max() < now.date() + timedelta(days=60)
        fresh = bool(hit) and cache.is_fresh(hit[2], timedelta(days=1 if running_out else 7))
        if hit and (fresh or hit[0]["trade_date"].max() > now.date() + timedelta(days=3)):
            # 交易日历一年才变一次：旧的还够用就先用，新的在后台取，不让页面等
            _cal, _cal_meta = _build_calendar(hit[0], hit[1], hit[2], "hit" if fresh else "stale", now.date())
            if not fresh:
                refresh_in_background("calendar", _refresh_calendar)
        else:
            try:
                df = _fetch_calendar()
                _cal, _cal_meta = _build_calendar(df, "新浪财经", now, "miss", now.date())
            except DataUnavailable as e:
                if hit:
                    _cal, _cal_meta = _build_calendar(hit[0], hit[1], hit[2], "stale", now.date())
                elif _cal is None:
                    _cal = weekday_fallback_calendar(date(2000, 1, 1), date(now.year + 1, 12, 31))
                    _cal_meta = _meta("工作日近似（日历接口不可用）", now, "miss", "calendar", note=str(e))
        _cal_checked = now
        return _cal, _cal_meta


# ---------------------------------------------------------------------------
# 日 K 线（存储不复权 raw 与后复权 hfq；前复权由二者推导）
# ---------------------------------------------------------------------------
def _norm_sina(pdf: pd.DataFrame) -> pl.DataFrame:
    df = pl.from_pandas(pdf)
    return df.select(
        pl.col("date").cast(pl.Date),
        *[pl.col(c).cast(pl.Float64) for c in ("open", "high", "low", "close", "volume", "amount")],
        (pl.col("turnover").cast(pl.Float64) * 100).alias("turnover"),
    )


def _norm_em(pdf: pd.DataFrame) -> pl.DataFrame:
    df = pl.from_pandas(pdf)
    return df.select(
        pl.col("日期").cast(pl.Date).alias("date"),
        pl.col("开盘").cast(pl.Float64).alias("open"),
        pl.col("最高").cast(pl.Float64).alias("high"),
        pl.col("最低").cast(pl.Float64).alias("low"),
        pl.col("收盘").cast(pl.Float64).alias("close"),
        (pl.col("成交量").cast(pl.Float64) * 100).alias("volume"),   # 东方财富单位为“手”
        pl.col("成交额").cast(pl.Float64).alias("amount"),
        pl.col("换手率").cast(pl.Float64).alias("turnover"),
    )


def _norm_tx(pdf: pd.DataFrame) -> pl.DataFrame:
    df = pl.from_pandas(pdf)
    cols = df.columns
    return df.select(
        pl.col("date").cast(pl.Date),
        *[pl.col(c).cast(pl.Float64) for c in ("open", "high", "low", "close")],
        (pl.col("volume").cast(pl.Float64) * (100 if "amount" not in cols else 1)).alias("volume"),
        (pl.col("amount").cast(pl.Float64) if "amount" in cols else pl.lit(None, pl.Float64)).alias("amount"),
        ((pl.col("turnover").cast(pl.Float64) * 100) if "turnover" in cols else pl.lit(None, pl.Float64)).alias("turnover"),
    )


_sina_http = httpx.Client(timeout=12, limits=httpx.Limits(keepalive_expiry=60),
                          headers={"User-Agent": "Mozilla/5.0 (A-Share-Quant-AI; research)", "Referer": "https://finance.sina.com.cn/"})
_pair_memo: dict[str, tuple[float, pl.DataFrame, pl.DataFrame]] = {}


def _sina_text(url: str) -> str | None:
    r = _sina_http.get(url)
    if r.status_code == 404:
        return None
    r.raise_for_status()
    return r.text


def _sina_pair(code: str) -> tuple[pl.DataFrame, pl.DataFrame] | None:
    """一次取齐不复权和后复权日线：原始日线、股本、复权因子三个文件并行下载。
    AKShare 的函数每次只给一种，取两种要依次发 5 个请求（日线和股本各下载两遍），第一次打开一只股票要等 10 秒以上。
    地址、解码脚本和计算方法都沿用 AKShare 的（tests/test_network.py 会拿两边的结果逐行核对），只是后复权价多留几位小数：
    四舍五入到分会让低价股的复权因子每天都抖动。新浪没有这只股票时返回 None，不算数据源故障。"""
    import ast

    from akshare.stock import cons
    from py_mini_racer import MiniRacer

    hit = _pair_memo.get(code)
    if hit and time.monotonic() - hit[0] < 60:
        return hit[1], hit[2]
    sym = full_symbol(code)
    with ThreadPoolExecutor(3) as pool:
        bars_t, share_t, factor_t = pool.map(_sina_text, (
            cons.zh_sina_a_stock_hist_url.format(sym), cons.zh_sina_a_stock_amount_url.format(sym, sym), cons.zh_sina_a_stock_hfq_url.format(sym)))
    if not bars_t or not factor_t:
        return None
    with _JS_LOCK:
        js = MiniRacer()
        js.eval(cons.hk_js_decode)
        rows = js.call("d", bars_t.split("=")[1].split(";")[0].replace('"', ""))
    cols = ("open", "high", "low", "close", "volume", "amount")
    bars = pl.DataFrame({"date": [str(r["date"])[:10] for r in rows], **{c: [None if r.get(c) is None else float(r[c]) for r in rows] for c in cols}},
                        schema={"date": pl.String, **{c: pl.Float64 for c in cols}})
    bars = bars.with_columns(pl.col("date").str.to_date()).unique("date", keep="first").sort("date")
    # 股本按变动日记录（万股），换手率 = 成交量 ÷ 当时的流通股
    shares = re.findall(r'date"?\s*:\s*"(\d{4}-\d{2}-\d{2})[^}]*?amount"?\s*:\s*"?([\d.]+)', share_t or "")
    if shares:
        sh = pl.DataFrame({"date": [d for d, _ in shares], "shares": [float(v) * 10000 for _, v in shares]}).with_columns(pl.col("date").str.to_date())
        bars = bars.join_asof(sh.unique("date", keep="last").sort("date"), on="date", strategy="backward").drop_nulls()
        bars = bars.with_columns((pl.col("volume") / pl.col("shares") * 100).alias("turnover")).drop("shares")
    else:
        bars = bars.drop_nulls().with_columns(pl.lit(None, pl.Float64).alias("turnover"))   # 退市股没有股本数据
    data = ast.literal_eval(factor_t.split("=")[1].split("\n")[0])["data"]
    if bars.is_empty() or not data:
        return None
    fac = pl.DataFrame({"date": [str(r["d"])[:10] for r in data], "f": [float(r["f"]) for r in data]}).with_columns(pl.col("date").str.to_date())
    hfq = bars.join_asof(fac.unique("date", keep="last").sort("date"), on="date", strategy="backward").drop_nulls("f")
    px = ("open", "high", "low", "close")
    hfq = hfq.with_columns([(pl.col(c) * pl.col("f")).round(6) for c in px]).drop("f")
    raw = bars.with_columns([pl.col(c).round(2) for c in px])
    if len(_pair_memo) > 50:
        _pair_memo.clear()
    _pair_memo[code] = (time.monotonic(), raw, hfq)
    return raw, hfq


def _fetch_daily_from(source: str, code: str, adjust: str, start: str, end: str) -> pl.DataFrame:
    ak = _ak()
    if source == "新浪财经":
        if adjust in ("", "hfq"):
            try:
                pair = GUARDS["sina"].call(_sina_pair, code, _js=False)   # 解码那一步自己加锁，下载时不占着
            except DataUnavailable as e:
                log.info("新浪日线直连失败，改用 AKShare：%s", e)
            else:
                if pair is None:
                    raise DataUnavailable(f"新浪财经没有 {code} 的日线")
                lo, hi = (datetime.strptime(x, "%Y%m%d").date() for x in (start, end))
                return pair[adjust == "hfq"].filter(pl.col("date").is_between(lo, hi))
        try:
            pdf = GUARDS["sina"].call(ak.stock_zh_a_hist_sina, symbol=full_symbol(code), start_date=start, end_date=end, adjust=adjust)
        except DataUnavailable as e:
            if "Timeout" not in str(e):
                raise
            time.sleep(2)  # 新浪复权因子接口偶发超时，重试一次
            pdf = GUARDS["sina"].call(ak.stock_zh_a_hist_sina, symbol=full_symbol(code), start_date=start, end_date=end, adjust=adjust)
        return _norm_sina(pdf)
    if source == "东方财富":
        pdf = GUARDS["em_his"].call(ak.stock_zh_a_hist_em, symbol=code, period="daily", start_date=start, end_date=end, adjust=adjust)
        return _norm_em(pdf)
    if source == "腾讯财经":
        pdf = GUARDS["tx"].call(ak.stock_zh_a_hist_tx, symbol=full_symbol(code), start_date=start, end_date=end, adjust=adjust)
        return _norm_tx(pdf)
    raise ValueError(source)


def clean_bars(df: pl.DataFrame) -> tuple[pl.DataFrame, list[str]]:
    """入库前的数据质量处理：去重、剔除明显错误的行（价格 ≤0 或缺失、最高价 < 最低价），返回 (清洗后数据, 问题列表)。
    只剔除“不可能正确”的行；其余异常（OHLC 轻微不一致、极端涨跌）只记录，由 quality_report 展示，不做静默修改。"""
    issues = []
    n0 = len(df)
    df = df.unique("date", keep="last").sort("date")
    if len(df) < n0:
        issues.append(f"重复日期 {n0 - len(df)} 行（保留最后一条）")
    bad = df.filter(pl.any_horizontal([pl.col(c).is_null() | (pl.col(c) <= 0) for c in ("open", "high", "low", "close")])
                    | (pl.col("high") < pl.col("low")))
    if len(bad):
        issues.append(f"剔除价格缺失/非正/最高<最低的行 {len(bad)} 行：{', '.join(str(d) for d in bad['date'].head(5).to_list())}")
        df = df.join(bad.select("date"), on="date", how="anti")
    return df, issues


def quality_report(df: pl.DataFrame, cal: TradingCalendar, code: str, now: datetime | None = None) -> dict:
    """日线数据质量检查：OHLC 一致性、与交易日历比对的缺口（停牌也会形成缺口）、数据是否过期、极端涨跌。"""
    from ..quant.rules import limit_pct
    now = now or cache.now_cn()
    if df.is_empty():
        return {"rows": 0, "ok": False, "issues": ["无数据"]}
    ds = df["date"].to_list()
    expected = [d for d in cal.days if ds[0] <= d <= ds[-1]]
    have = set(ds)
    missing = [d for d in expected if d not in have]
    extra = [d for d in ds if not cal.is_trading_day(d)] if len(cal.days) > 1000 else []
    ohlc_bad = df.filter((pl.col("high") < pl.max_horizontal("open", "close") - 1e-6) | (pl.col("low") > pl.min_horizontal("open", "close") + 1e-6))
    ret = (df["close"] / df["close"].shift(1) - 1).to_numpy()
    lim = limit_pct(code, ds[-1])
    extreme = [str(ds[i]) for i in range(1, len(ds)) if abs(ret[i]) > lim + 0.012]
    stale_days = len([d for d in cal.days if ds[-1] < d <= cal.last_complete_bar_date(now)])
    issues = []
    if missing:
        issues.append(f"{len(missing)} 个交易日无数据（停牌或数据缺失），最近：{', '.join(str(d) for d in missing[-3:])}")
    if extra:
        issues.append(f"{len(extra)} 条记录不在交易日历中：{', '.join(str(d) for d in extra[:3])}")
    if len(ohlc_bad):
        issues.append(f"{len(ohlc_bad)} 行 OHLC 不一致（最高价低于开/收盘或最低价高于开/收盘）")
    if extreme:
        issues.append(f"{len(extreme)} 天涨跌幅超过当前涨跌停幅度（可能是除权日、新股上市初期或历史涨跌幅制度不同；不复权价格才有此现象）")
    if stale_days:
        issues.append(f"数据落后 {stale_days} 个交易日")
    return {"rows": len(df), "start": str(ds[0]), "end": str(ds[-1]), "missing_days": len(missing), "not_in_calendar": len(extra),
            "ohlc_inconsistent": len(ohlc_bad), "extreme_moves": extreme[-10:], "stale_trading_days": stale_days,
            "ok": not (extra or len(ohlc_bad) or stale_days), "issues": issues}


DAILY_SOURCES = ["新浪财经", "东方财富", "腾讯财经"]
HISTORY_START = "20050101"


def _refresh_daily(code: str, adjust: str, prefer: str | None = None, force_full: bool = False) -> tuple[pl.DataFrame, Meta]:
    """adjust: '' 不复权 或 'hfq' 后复权。增量更新必须沿用同一数据源（不同源的复权基准不同）。"""
    key = f"daily:{code}:{adjust or 'none'}"
    cal, _ = get_calendar()
    now = cache.now_cn()
    info = cache.fetch_info(key)
    cached = cache.read_kline(code, adjust or "none")
    need = cal.last_complete_bar_date(now)

    if info and not cached.is_empty() and not force_full:
        src, at = info
        last = cached["date"].max()
        if last >= need or cache.is_fresh(at, timedelta(minutes=10)):
            return cached, _meta(src, at, "hit", "daily")
        # 增量：从缓存最后日期前 5 天开始重抓，覆盖可能被修订的数据
        start = (last - timedelta(days=5)).strftime("%Y%m%d")
        try:
            new, _ = clean_bars(_fetch_daily_from(src, code, adjust, start, now.strftime("%Y%m%d")))
            cache.upsert_kline(code, adjust or "none", new)
            cache.log_fetch(key, src, len(new))
            return cache.read_kline(code, adjust or "none"), _meta(src, cache.now_cn(), "miss", "daily", "增量更新")
        except DataUnavailable as e:
            return cached, _meta(src, at, "stale", "daily", f"更新失败，展示缓存数据：{e}")

    errors = []
    order = ([prefer] if prefer else []) + [s for s in DAILY_SOURCES if s != prefer]
    for src in order:
        try:
            df = _fetch_daily_from(src, code, adjust, HISTORY_START, now.strftime("%Y%m%d"))
            if df.is_empty():
                errors.append(f"{src}: 返回空数据")
                continue
            df, issues = clean_bars(df)
            if issues:
                warnings.warn(f"{code} {adjust or 'none'} 数据质量：{'；'.join(issues)}")
            cache.upsert_kline(code, adjust or "none", df, replace_all=True)
            cache.log_fetch(key, src, len(df))
            return df, _meta(src, cache.now_cn(), "miss", "daily", ("备用源；首选源失败：" + "；".join(errors)) if errors else "")
        except DataUnavailable as e:
            errors.append(str(e))
    raise DataUnavailable(f"无法获取 {code} 日线：" + "；".join(errors))


_resync_at: dict[str, float] = {}


_code_locks: dict[str, threading.Lock] = {}


def _aligned_raw_hfq(code: str) -> tuple[pl.DataFrame, Meta]:
    """同一只股票同时只下载一次：个股页会并行请求好几个接口，都要用日线，后来的等前一个下完直接用缓存。"""
    with _code_locks.setdefault(code, threading.Lock()):
        return _load_raw_hfq(code)


def _load_raw_hfq(code: str) -> tuple[pl.DataFrame, Meta]:
    raw, m1 = _refresh_daily(code, "")
    hfq, m2 = _refresh_daily(code, "hfq")
    if m1.source != m2.source:  # 两个序列必须同源才能计算复权因子
        hfq, m2 = _refresh_daily(code, "hfq", prefer=m1.source, force_full=True)
        if m1.source != m2.source:
            raw, m1 = _refresh_daily(code, "", prefer=m2.source, force_full=True)
    df = _join_adjust(raw, hfq)
    if not factor_is_valid(df["adj_factor"], df["hfq_close"]) and m1.source != "新浪财经" and time.monotonic() - _resync_at.get(code, -1e9) > 3600:
        # 腾讯等源的“复权”是加减法复权，因子每天都变，会扭曲收益率 → 改用新浪重抓（失败后 1 小时内不再重试）
        _resync_at[code] = time.monotonic()
        try:
            raw, m1 = _refresh_daily(code, "", prefer="新浪财经", force_full=True)
            hfq, m2 = _refresh_daily(code, "hfq", prefer="新浪财经", force_full=True)
            df = _join_adjust(raw, hfq)
        except DataUnavailable:
            pass
    if not factor_is_valid(df["adj_factor"], df["hfq_close"]):
        df = _join_adjust(raw, raw)
        m1.note = (m1.note + "；" if m1.note else "") + (f"{m1.source}复权数据非等比复权（会扭曲收益率），已退回不复权价格：除权除息日会出现非真实跌幅，分红收益未计入")
    meta = m1
    meta.cache = "hit" if (m1.cache == "hit" and m2.cache == "hit") else ("stale" if "stale" in (m1.cache, m2.cache) else "miss")
    return df.sort("date"), meta


def _join_adjust(raw: pl.DataFrame, hfq: pl.DataFrame) -> pl.DataFrame:
    return raw.join(
        hfq.select("date", pl.col("close").alias("hfq_close"), pl.col("open").alias("hfq_open"),
                   pl.col("high").alias("hfq_high"), pl.col("low").alias("hfq_low")),
        on="date", how="inner",
    ).with_columns((pl.col("hfq_close") / pl.col("close")).alias("adj_factor"))


def factor_is_valid(factor: pl.Series, hfq_close: pl.Series | None = None, max_change_ratio: float = 0.03) -> bool:
    """等比复权的因子应当是“分段常数”：只在除权除息日变化（一年 1–3 次）。
    若超过 3% 的交易日因子都在变，说明数据源用的是加减法复权或数据有误。
    hfq_close 用来扣除舍入误差：数据源把后复权价四舍五入到分，价格越低，因子的正常抖动越大。"""
    df = pl.DataFrame({"f": factor, "p": hfq_close if hfq_close is not None else factor}).drop_nulls()
    if len(df) < 20:
        return True
    slack = pl.lit(1e-4) if hfq_close is None else 1e-4 + 0.005 / pl.col("p") + 0.005 / pl.col("p").shift(1)
    changes = df.select(((pl.col("f") / pl.col("f").shift(1) - 1).abs() > slack).sum()).item()
    return changes / len(df) <= max_change_ratio


def get_daily_bars(code: str) -> tuple[pl.DataFrame, Meta]:
    """回测专用：同时包含不复权价格（判断涨跌停、计算股数）与后复权因子（处理分红送转）。"""
    return _aligned_raw_hfq(normalize_symbol(code))


def resample(df: pl.DataFrame, period: str) -> pl.DataFrame:
    """日线聚合为周线/月线：开=首日开盘，高=期间最高，低=期间最低，收=末日收盘，量额求和。"""
    if period == "daily":
        return df
    every = {"weekly": "1w", "monthly": "1mo"}[period]
    return (
        df.sort("date")
        .group_by_dynamic("date", every=every, label="left", start_by="monday" if period == "weekly" else "window")
        .agg(
            pl.col("date").last().alias("bar_date"),
            pl.col("open").first(), pl.col("high").max(), pl.col("low").min(), pl.col("close").last(),
            pl.col("volume").sum(), pl.col("amount").sum(), pl.col("turnover").sum(),
        )
        .drop("date").rename({"bar_date": "date"})
    )


def get_kline(symbol: str, period: str = "daily", adjust: str = "qfq", live: bool | str = True) -> tuple[pl.DataFrame, Meta]:
    """展示用 K 线。adjust: qfq 前复权 / hfq 后复权 / none 不复权。
    live：True 盘中也接上实时 K 线（标 partial）；"closed" 只在当天收盘后接上（此时价格已确定）；False 只用正式日线。

    前复权推导：qfq_t = hfq_t × (raw_T / hfq_T)，T 为最新交易日。
    这与交易软件前复权的数学定义一致，且无需额外请求。
    """
    code = normalize_symbol(symbol)
    df, meta = _aligned_raw_hfq(code)
    if adjust == "hfq":
        out = df.select("date", pl.col("hfq_open").alias("open"), pl.col("hfq_high").alias("high"),
                        pl.col("hfq_low").alias("low"), pl.col("hfq_close").alias("close"), "volume", "amount", "turnover")
    elif adjust == "qfq":
        k = df["close"][-1] / df["hfq_close"][-1]
        out = df.select("date", (pl.col("hfq_open") * k).round(3).alias("open"), (pl.col("hfq_high") * k).round(3).alias("high"),
                        (pl.col("hfq_low") * k).round(3).alias("low"), (pl.col("hfq_close") * k).round(3).alias("close"),
                        "volume", "amount", "turnover")
    else:
        out = df.select("date", "open", "high", "low", "close", "volume", "amount", "turnover")
    out = out.with_columns(pl.lit(False).alias("partial"))

    if live:
        out, note = _append_live_bar(code, out, df, adjust, only_closed=live == "closed")
        if note:
            meta.note = (meta.note + "；" if meta.note else "") + note
    return resample(out, period) if period != "daily" else out, meta


def _append_live_bar(code: str, out: pl.DataFrame, base: pl.DataFrame, adjust: str, only_closed: bool = False) -> tuple[pl.DataFrame, str]:
    cal, _ = get_calendar()
    now = cache.now_cn()
    today = now.date()
    closed = cal.is_closed_for_day(now)
    if not cal.is_trading_day(today) or out["date"].max() >= today or now.time() < datetime.strptime("09:25", "%H:%M").time():
        return out, ""
    if only_closed and not closed:
        return out, ""
    try:
        q = get_quotes([code])[0].get(code)
    except DataUnavailable:
        return out, ""
    if not q or not q.get("price") or q.get("date") != today.isoformat() or q.get("suspended"):
        return out, ""
    # 除权除息日：报价里的“昨收”是除权参考价，和昨天的实际收盘价不同。不处理会在图上出现一根假的大跌。
    ratio = 1.0
    prev_raw = base["close"][-1]
    if q.get("prev_close") and prev_raw and base["date"][-1] == cal.prev_trading_day(today):
        ratio = q["prev_close"] / prev_raw
        if abs(ratio - 1) < 1e-4:
            ratio = 1.0
    k = 1.0
    if adjust == "hfq":
        k = base["adj_factor"][-1] / ratio
    elif adjust == "qfq" and ratio != 1.0:
        out = out.with_columns([(pl.col(c) * ratio).round(3) for c in ("open", "high", "low", "close")])
    bar = pl.DataFrame({
        "date": [today], "open": [q["open"] * k], "high": [q["high"] * k], "low": [q["low"] * k], "close": [q["price"] * k],
        "volume": [q["volume"]], "amount": [q["amount"]], "turnover": [q.get("turnover_rate")], "partial": [not closed],
    }, schema=out.schema)
    note = "最后一根取自当天收盘报价，正式日线稍后更新" if closed else "最后一根为盘中实时临时 K 线（未收盘）"
    return pl.concat([out, bar]), note + ("；今天是除权除息日，已按除权参考价衔接" if ratio != 1.0 else "")


# ---------------------------------------------------------------------------
# 指数
# ---------------------------------------------------------------------------
def get_index_daily(symbol: str = "sh000300") -> tuple[pl.DataFrame, Meta]:
    key = f"index:{symbol}"
    cal, _ = get_calendar()
    hit = cache.get_frame_any_age(key)
    if hit:
        df, src, at = hit
        if df["date"].max() >= cal.last_complete_bar_date(cache.now_cn()) or cache.is_fresh(at, timedelta(minutes=10)):
            return df, _meta(src, at, "hit", "daily", "价格指数（不含分红）")
    try:
        pdf = GUARDS["sina"].call(_ak().index_zh_daily_sina, symbol=symbol)
        df = pl.from_pandas(pdf).select(pl.col("date").cast(pl.Date), *[pl.col(c).cast(pl.Float64) for c in ("open", "high", "low", "close", "volume")])
        src = "新浪财经"
    except DataUnavailable as e1:
        try:
            pdf = GUARDS["tx"].call(_ak().index_zh_daily_tx, symbol=symbol, start_date=HISTORY_START, end_date=cache.now_cn().strftime("%Y%m%d"))
            df = pl.from_pandas(pdf).select(pl.col("date").cast(pl.Date), *[pl.col(c).cast(pl.Float64) for c in ("open", "high", "low", "close", "volume")])
            src = "腾讯财经"
        except DataUnavailable as e2:
            if hit:
                return hit[0], _meta(hit[1], hit[2], "stale", "daily", f"更新失败：{e1}")
            raise DataUnavailable(f"指数 {symbol} 获取失败：{e1}；{e2}") from e2
    df = df.sort("date")
    cache.put_frame(key, df, src)
    return df, _meta(src, cache.now_cn(), "miss", "daily", "价格指数（不含分红）")


def get_benchmark_daily(tr_code: str = "H00300", price_symbol: str = "sh000300") -> tuple[pl.DataFrame, Meta]:
    """回测基准：优先使用中证指数公司的【全收益指数】（成分股分红再投资），与“分红再投资”的回测口径一致；
    取不到时退回价格指数，并在 note 中说明基准被低估（约少计每年 1–2.5% 的股息）。"""
    key = f"index_tr:{tr_code}"
    cal, _ = get_calendar()
    hit = cache.get_frame_any_age(key)
    if hit and (hit[0]["date"].max() >= cal.last_complete_bar_date(cache.now_cn()) or cache.is_fresh(hit[2], timedelta(hours=2))):
        return hit[0], _meta(hit[1], hit[2], "hit", "daily", "沪深300全收益指数（含分红再投资）")
    try:
        pdf = GUARDS["csindex"].call(_ak().index_hist_csindex, symbol=tr_code, start_date=HISTORY_START,
                                     end_date=cache.now_cn().strftime("%Y%m%d"))
        df = (pl.from_pandas(pdf[["日期", "收盘"]].astype({"收盘": float}))
              .select(pl.col("日期").cast(pl.Date).alias("date"), pl.col("收盘").alias("close"))
              .drop_nulls().filter(pl.col("close") > 0).unique("date").sort("date"))
        # 中证官网数据含非交易日（如 1 月 1 日的基日），只保留交易日
        df = df.filter(pl.col("date").is_in(cal.days)) if len(cal.days) > 1000 else df
        if len(df) < 1000:
            raise DataUnavailable(f"全收益指数数据不完整（{len(df)} 行）")
        cache.put_frame(key, df, "中证指数公司")
        return df, _meta("中证指数公司", cache.now_cn(), "miss", "daily", "沪深300全收益指数（含分红再投资）")
    except DataUnavailable as e:
        if hit:
            return hit[0], _meta(hit[1], hit[2], "stale", "daily", f"沪深300全收益指数（更新失败，使用缓存：{e}）")
        df, m = get_index_daily(price_symbol)
        m.note = f"全收益指数不可用（{e}），退回沪深300价格指数：不含分红，基准每年约被低估 1–2.5%，策略超额收益会被高估"
        return df, m


# ---------------------------------------------------------------------------
# 实时报价（腾讯 qt.gtimg.cn，批量、轻量；新浪 hq.sinajs.cn 作为回退）
# ---------------------------------------------------------------------------
_http = httpx.Client(timeout=8, limits=httpx.Limits(keepalive_expiry=60), headers={"User-Agent": "Mozilla/5.0 (A-Share-Quant-AI; research)"})


def _f(x: str) -> float | None:
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _parse_tx_quote(line: str) -> dict | None:
    m = re.match(r'v_(\w+)="(.*)";?', line.strip())
    if not m or not m.group(2):
        return None
    p = m.group(2).split("~")
    if len(p) < 50:
        return None
    ts = p[30]
    try:
        dt = datetime.strptime(ts, "%Y%m%d%H%M%S").replace(tzinfo=CN_TZ)
    except ValueError:
        dt = None
    # 成交量单位：科创板为“股”，其余板块为“手”（2026-12-25 用全市场成交额 ÷ 成交量 ≈ 股价逐只核对）
    raw_vol = _f(p[36]) or 0.0
    volume = raw_vol if p[2].startswith(("688", "689")) else raw_vol * 100

    def at(i: int) -> float | None:
        return _f(p[i]) if len(p) > i else None
    # 开盘前所有股票的成交量和开盘价都是 0，这时还看不出谁停牌；9:35 以后仍然是 0 才算
    early = dt is not None and dt.time() < dtime(9, 35)
    return {
        "symbol": p[2], "name": p[1].strip(), "price": _f(p[3]), "prev_close": _f(p[4]), "open": _f(p[5]),
        "volume": volume, "amount": (_f(p[37]) or 0) * 1e4, "change": _f(p[31]), "pct_chg": _f(p[32]),
        "high": _f(p[33]), "low": _f(p[34]), "turnover_rate": _f(p[38]), "pe_ttm": _f(p[39]),
        "amplitude": _f(p[43]), "float_mv": (_f(p[44]) or 0) * 1e8, "total_mv": (_f(p[45]) or 0) * 1e8, "pb": _f(p[46]),
        "limit_up": _f(p[47]), "limit_down": _f(p[48]), "volume_ratio": _f(p[49]),
        "bid1": _f(p[9]), "ask1": _f(p[19]),
        "chg_ytd": at(62), "chg_5d": at(63), "dividend_yield": at(64), "high_52w": at(67), "low_52w": at(68),
        "chg_20d": at(70), "chg_60d": at(71),
        "time": dt.isoformat() if dt else None, "date": dt.date().isoformat() if dt else None,
        "suspended": raw_vol == 0 and (_f(p[5]) or 0) == 0 and not early,
    }


def _tx_quotes(codes: list[str], size: int = 60) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for i in range(0, len(codes), size):
        chunk = codes[i:i + size]
        q = ",".join(c if c.startswith(("sh", "sz", "bj")) else full_symbol(c) for c in chunk)
        r = GUARDS["tx"].call(_http.get, f"https://qt.gtimg.cn/q={q}")
        r.raise_for_status()
        for line in r.content.decode("gbk", errors="ignore").split(";"):
            d = _parse_tx_quote(line + ";")
            if d:
                out[d["symbol"]] = d
    return out


def get_quotes(symbols: list[str], index: bool = False) -> tuple[dict[str, dict], Meta]:
    """批量实时报价。index=True 时 symbols 需带市场前缀（如 sh000300）。"""
    codes = symbols if index else [normalize_symbol(s) for s in symbols]
    if not codes:
        return {}, _meta("腾讯财经", cache.now_cn(), "miss", "quote")
    try:
        data = _tx_quotes(codes)
        if index:
            data = {k: v for k, v in data.items()}
        return data, _meta("腾讯财经", cache.now_cn(), "miss", "quote")
    except Exception as e:  # noqa: BLE001
        raise DataUnavailable(f"实时报价获取失败：{e}") from e


INDEX_LIST = [("sh000001", "上证指数"), ("sz399001", "深证成指"), ("sz399006", "创业板指"),
              ("sh000300", "沪深300"), ("sh000905", "中证500"), ("sh000852", "中证1000"), ("sh000688", "科创50"), ("bj899050", "北证50")]


def get_index_quotes(wait: bool = False) -> tuple[list[dict], Meta]:
    def fetch():
        data, _ = get_quotes([c for c, _ in INDEX_LIST], index=True)
        rows = [{**data[c[2:]], "symbol": c, "name": n} for c, n in INDEX_LIST if data.get(c[2:])]
        if not rows:
            raise DataUnavailable("指数报价返回空")
        return pl.DataFrame(rows, infer_schema_length=None), "腾讯财经"
    df, meta = _serve("indices", "quote", fetch, _market_fresh(timedelta(seconds=15)), wait)
    return df.to_dicts(), meta


# ---------------------------------------------------------------------------
# 全市场快照（选股、情绪分析用）
# ---------------------------------------------------------------------------
SPOT_SCHEMA = ["symbol", "name", "price", "pct_chg", "change", "volume", "amount", "turnover_rate", "volume_ratio",
               "pe_ttm", "pb", "total_mv", "float_mv", "chg_5d", "chg_20d", "chg_60d", "chg_ytd", "main_net_inflow", "amplitude",
               "dividend_yield", "high_52w", "low_52w", "limit_up", "limit_down"]


def _to_spot_schema(df: pl.DataFrame) -> pl.DataFrame:
    """补齐缺少的列（填空值，不编造），并按统一顺序输出。"""
    miss = [pl.lit(None, pl.Float64).alias(c) for c in SPOT_SCHEMA if c not in df.columns]
    return df.with_columns(miss).select(SPOT_SCHEMA)


def _num(col: str) -> pl.Expr:
    return pl.col(col).cast(pl.Utf8).str.replace_all(",", "").cast(pl.Float64, strict=False)


def _spot_em() -> pl.DataFrame:
    pdf = GUARDS["em"].call(_ak().stock_zh_a_spot_em)
    df = pl.from_pandas(pdf)
    m = {"代码": "symbol", "名称": "name", "最新价": "price", "涨跌幅": "pct_chg", "涨跌额": "change", "成交量": "volume",
         "成交额": "amount", "换手率": "turnover_rate", "量比": "volume_ratio", "市盈率-动态": "pe_ttm", "市净率": "pb",
         "总市值": "total_mv", "流通市值": "float_mv", "5分钟涨跌": "_", "60日涨跌幅": "chg_60d", "年初至今涨跌幅": "chg_ytd", "振幅": "amplitude"}
    df = df.rename({k: v for k, v in m.items() if k in df.columns and v != "_"})
    exprs = []
    for c in SPOT_SCHEMA:
        if c in ("symbol", "name"):
            exprs.append(pl.col(c).cast(pl.Utf8))
        elif c in df.columns:
            exprs.append(_num(c).alias(c))
        else:
            exprs.append(pl.lit(None, pl.Float64).alias(c))
    return df.select(exprs).with_columns((pl.col("volume") * 100).alias("volume"))


def _spot_tx() -> pl.DataFrame:
    pdf = GUARDS["tx"].call(_ak().stock_zh_a_spot_tx)
    df = pl.from_pandas(pdf.astype(str))
    return df.select(
        pl.col("code").str.slice(2).alias("symbol"), pl.col("name"),
        _num("zxj").alias("price"), _num("zdf").alias("pct_chg"), _num("zd").alias("change"),
        (_num("volume") * 100).alias("volume"), (_num("turnover") * 1e4).alias("amount"),
        _num("hsl").alias("turnover_rate"), _num("lb").alias("volume_ratio"), _num("pe_ttm").alias("pe_ttm"),
        _num("pn").alias("pb"), (_num("zsz") * 1e8).alias("total_mv"), (_num("ltsz") * 1e8).alias("float_mv"),
        _num("zdf_d5").alias("chg_5d"), _num("zdf_d20").alias("chg_20d"), _num("zdf_d60").alias("chg_60d"),
        _num("zdf_y").alias("chg_ytd"), (_num("zljlr") * 1e4).alias("main_net_inflow"), _num("zf").alias("amplitude"),
    ).filter(pl.col("symbol").str.len_chars() == 6).pipe(_to_spot_schema)


LIST_MAX_AGE = timedelta(days=4)       # 股票名单每个交易日收盘后更新一次；太旧会漏掉新股
SPOT_CHUNK = 700


def _spot_batch() -> pl.DataFrame:
    """按已知的股票名单批量取报价：约 15 秒，比逐页翻排行榜（约 55 秒）快，且带交易所给出的涨跌停价和报价日期。"""
    lst = cache.get_frame("stock_list", LIST_MAX_AGE)
    if not lst:
        raise DataUnavailable("还没有可用的股票名单")
    codes = [c for c in lst[0]["symbol"].to_list() if c.startswith(_A_SHARE)]
    got: dict[str, dict] = {}
    for i in range(0, len(codes), SPOT_CHUNK):
        chunk = codes[i:i + SPOT_CHUNK]
        try:
            got.update(_tx_quotes(chunk, SPOT_CHUNK))
        except (DataUnavailable, httpx.HTTPError):
            time.sleep(1.5)
            got.update(_tx_quotes(chunk, SPOT_CHUNK))      # 单批失败重试一次，仍失败则放弃整份快照
    if len(got) < 0.98 * len(codes):
        raise DataUnavailable(f"腾讯批量报价不完整（{len(got)}/{len(codes)}）")
    df = pl.DataFrame(list(got.values()), infer_schema_length=None)
    dates = df.filter(~pl.col("suspended"))["date"].drop_nulls().mode()
    df = _to_spot_schema(df.with_columns(pl.col("price").replace(0.0, None)))
    return df.with_columns(pl.lit(dates[0] if len(dates) else None, pl.Utf8).alias("quote_date"))


def _spot_sina() -> pl.DataFrame:
    pdf = GUARDS["sina"].call(_ak().stock_zh_a_spot_sina, _js=False)  # 不用 JS 且耗时近 2 分钟，不占锁
    df = pl.from_pandas(pdf)
    out = df.select(
        pl.col("代码").str.slice(2).alias("symbol"), pl.col("名称").alias("name"),
        _num("最新价").alias("price"), _num("涨跌幅").alias("pct_chg"), _num("涨跌额").alias("change"),
        _num("成交量").alias("volume"), _num("成交额").alias("amount"),
    )
    return _to_spot_schema(out)


def _fetch_spot() -> tuple[pl.DataFrame, str]:
    errors = []
    started = cache.now_cn()
    for src, fn in (("腾讯财经", _spot_batch), ("东方财富", _spot_em), ("腾讯财经", _spot_tx), ("新浪财经", _spot_sina)):
        try:
            df = fn()
            full_list = fn is not _spot_batch
        except (DataUnavailable, httpx.HTTPError) as e:
            errors.append(f"{src}: {str(e)[:120]}")
            continue
        if len(df) < 1000:
            errors.append(f"{src}: 数据不完整({len(df)}行)")
            continue
        if df.filter(pl.col("volume").fill_null(0) > 0).height < 0.2 * len(df):
            raise DataUnavailable("今天还没有开盘，行情源已清零，9:30 之后会有数据")   # 不能用一堆 0 覆盖上一个交易日的行情
        if "quote_date" not in df.columns:
            df = df.with_columns(pl.lit(str(get_calendar()[0].quote_date(started))).alias("quote_date"))
        df = df.unique("symbol").sort("symbol")
        if full_list:
            _save_universe(df, src, started)
        return _join_main_flow(df), src
    raise DataUnavailable("全市场快照获取失败：" + "；".join(errors))


def _save_universe(df: pl.DataFrame, src: str, started: datetime) -> None:
    cache.put_frame("stock_list", df.select("symbol", "name"), src, at=started)
    if df["main_net_inflow"].null_count() < len(df):
        cache.put_frame("main_flow", df.select("symbol", "main_net_inflow", "quote_date"), src, at=started)


def _join_main_flow(df: pl.DataFrame) -> pl.DataFrame:
    """主力净流入只有逐页接口才有（每天收盘后更新一次）。只有和快照是同一个交易日时才合并，否则留空。"""
    if df["main_net_inflow"].null_count() < len(df):
        return df
    flow = cache.get_frame_any_age("main_flow")
    if not flow or flow[0].is_empty() or flow[0]["quote_date"][0] != df["quote_date"][0]:
        return df
    cols = df.columns
    return df.drop("main_net_inflow").join(flow[0].select("symbol", "main_net_inflow"), on="symbol", how="left").select(cols)


def refresh_universe() -> int:
    """每个交易日收盘后跑一次：更新股票名单（含当天上市的新股）和主力资金流。约 1 分钟，只在后台运行。"""
    cal, _ = get_calendar()
    now = cache.now_cn()
    flow = cache.get_frame_any_age("main_flow")
    if flow and cal.is_current(flow[2], now, timedelta(hours=12)):
        return 0
    df = _spot_tx().unique("symbol").sort("symbol")
    if len(df) < 1000:
        raise DataUnavailable(f"股票名单不完整（{len(df)} 行）")
    _save_universe(df.with_columns(pl.lit(str(cal.quote_date(now))).alias("quote_date")), "腾讯财经", now)
    spot = cache.get_frame_any_age("spot")
    if spot and "quote_date" in spot[0].columns:            # 把刚拿到的资金流补进当前快照
        cache.put_frame("spot", _join_main_flow(spot[0]), spot[1], at=spot[2])
    return len(df)


def _spot_fresh(at: datetime) -> bool:
    return _market_fresh(timedelta(minutes=3))(at)


def get_spot(wait: bool = False) -> tuple[pl.DataFrame, Meta]:
    """全市场快照。交易时段 3 分钟内有效；收盘后必须是收盘之后抓的才算有效。

    meta.extra：date 行情所属交易日；settled 是否为已收盘的最终价格。"""
    df, meta = _serve("spot", "spot", _fetch_spot, _spot_fresh, wait)
    if "quote_date" not in df.columns:                      # 旧版本缓存
        df = _to_spot_schema(df).with_columns(pl.lit(None, pl.Utf8).alias("quote_date"))
    at = datetime.fromisoformat(meta.fetched_at)
    cal, _ = get_calendar()
    qd = df["quote_date"][0] or str(cal.quote_date(at))
    from .calendar import CLOSE_SETTLED
    settled = at >= datetime.combine(date.fromisoformat(qd), CLOSE_SETTLED, tzinfo=CN_TZ)
    meta.extra.update(date=qd, settled=settled)
    return df, meta


# ---------------------------------------------------------------------------
# 股票搜索
# ---------------------------------------------------------------------------
def search_stocks(q: str, limit: int = 15) -> list[dict]:
    q = q.strip()
    if not q:
        return []
    hit = cache.get_frame_any_age("stock_list")
    if hit:
        df = hit[0]
        plain_name = pl.col("name").str.replace_all(r"\s", "").str.to_uppercase()
        key = re.sub(r"\s", "", q).upper()
        res = (df.filter(pl.col("symbol").str.starts_with(q) | plain_name.str.contains(key, literal=True))
               .with_columns(((pl.col("symbol") != q).cast(pl.Int8) + (~plain_name.str.starts_with(key)).cast(pl.Int8)).alias("_o"))
               .sort("_o", "symbol", maintain_order=True).drop("_o").head(limit))
        if len(res):
            return res.to_dicts()
    # 腾讯 smartbox 搜索（公开接口）
    try:
        r = GUARDS["tx"].call(_http.get, "https://smartbox.gtimg.cn/s3/", params={"v": 2, "q": q, "t": "gp"})
        text = r.text
        m = re.search(r'v_hint="(.*)"', text)
        out = []
        if m and m.group(1) != "N":
            for item in m.group(1).split("^"):
                f = item.split("~")
                if len(f) >= 3 and f[0] in ("sh", "sz", "bj") and f[1].isdigit() and len(f[1]) == 6:
                    name = f[2].encode("utf-8").decode("unicode_escape") if "\\u" in f[2] else f[2]
                    # 只保留 A 股（排除 B 股 900/200、基金、债券等）
                    if f[1].startswith(("60", "68", "00", "30", "8", "4", "92")) and "GP-B" not in item:
                        out.append({"symbol": f[1], "name": name})
        return out[:limit]
    except Exception:  # noqa: BLE001
        return []


_SPLIT = re.compile(r"[\s,，;；、|/]+")
_A_SHARE = ("600", "601", "603", "605", "688", "689", "000", "001", "002", "003", "300", "301", "302", "4", "8", "920")


def resolve_stocks(text: str, max_items: int = 200) -> tuple[list[dict], list[dict]]:
    """把一段自由文本（代码/名称，空格、逗号、换行等分隔）解析为股票。

    返回 (resolved, unresolved)。resolved 为 [{"token","symbol","name"}]（已去重）；
    unresolved 为 [{"token","reason","candidates"}]。名称只接受精确匹配或唯一的包含匹配，
    有多个可能时列出候选而不猜测；代码必须存在于全市场股票列表中。
    """
    tokens = [t for t in _SPLIT.split(text or "") if t]
    if len(tokens) > max_items:
        raise ValueError(f"一次最多导入 {max_items} 只，当前 {len(tokens)} 项")
    hit = cache.get_frame_any_age("stock_list")
    if not hit:
        get_spot(wait=True)             # 首次使用：抓一次全市场快照以建立股票列表
        hit = cache.get_frame_any_age("stock_list")
    if not hit:
        raise DataUnavailable("股票列表不可用，无法核对代码")
    lst = hit[0]
    by_code = dict(zip(lst["symbol"].to_list(), lst["name"].to_list()))
    norm = lambda x: re.sub(r"[\s*＊]", "", x).upper()
    by_name: dict[str, list[str]] = {}
    for c, n in by_code.items():
        by_name.setdefault(norm(n or ""), []).append(c)
    resolved, unresolved, seen = [], [], set()
    for tok in tokens:
        digits = re.findall(r"(?<!\d)\d{6}(?!\d)", tok)
        if digits:
            code = digits[0]
            if code in by_code and code.startswith(_A_SHARE):
                hit_code = code
            else:
                unresolved.append({"token": tok, "reason": "代码不存在或不是 A 股", "candidates": []})
                continue
        else:
            key = norm(tok)
            exact = by_name.get(key, [])
            if len(exact) == 1:
                hit_code = exact[0]
            else:
                part = [c for n, cs in by_name.items() if key and key in n for c in cs]
                if len(part) == 1:
                    hit_code = part[0]
                elif part:
                    unresolved.append({"token": tok, "reason": f"有 {len(part)} 只股票名称包含它，请写全称或代码",
                                       "candidates": [{"symbol": c, "name": by_code[c]} for c in sorted(part)[:6]]})
                    continue
                else:
                    unresolved.append({"token": tok, "reason": "找不到这个名称", "candidates": []})
                    continue
        if hit_code not in seen:
            seen.add(hit_code)
            resolved.append({"token": tok, "symbol": hit_code, "name": by_code[hit_code]})
    return resolved, unresolved


# ---------------------------------------------------------------------------
# 财务、公告、资金流、公司概况
# ---------------------------------------------------------------------------
KEY_FIN = ["营业总收入", "归母净利润", "扣非净利润", "净资产收益率(ROE)", "毛利率", "销售净利率", "资产负债率",
           "基本每股收益", "每股净资产", "每股经营现金流", "营业总收入增长率", "归属母公司净利润增长率", "流动比率"]


def get_financials(symbol: str) -> tuple[dict, Meta]:
    code = normalize_symbol(symbol)
    key = f"fin:{code}"
    hit = cache.get_frame(key, timedelta(days=1))
    if hit:
        df, src, at = hit
        meta = _meta(src, at, "hit", "fin")
    else:
        try:
            pdf = GUARDS["sina"].call(_ak().stock_financial_abstract, symbol=code)
        except DataUnavailable as e:
            stale = cache.get_frame_any_age(key)
            if not stale:
                raise
            df, src, at = stale
            meta = _meta(src, at, "stale", "fin", str(e))
        else:
            pdf.columns = [str(c) for c in pdf.columns]
            df = pl.from_pandas(pdf.astype(str))
            cache.put_frame(key, df, "新浪财经")
            meta = _meta("新浪财经", cache.now_cn(), "miss", "fin")
    periods = [c for c in df.columns if re.fullmatch(r"\d{8}", c)][:16]
    rows = []
    seen = set()
    for r in df.iter_rows(named=True):
        name = r["指标"]
        if name in seen:
            continue
        seen.add(name)
        rows.append({"indicator": name, "group": r.get("选项"), "key": name in KEY_FIN,
                     "values": [_f(r[p]) if r[p] not in ("nan", "None", "") else None for p in periods]})
    rows.sort(key=lambda x: (not x["key"], KEY_FIN.index(x["indicator"]) if x["key"] else 0))
    return {"periods": periods, "rows": rows,
            "pit_note": ("报告期 ≠ 可用日期：例如 2025 年年报通常在 2026 年 3–4 月才公布。本表按报告期排列，仅供阅读；"
                         "“时点正确”的序列见“财务时点”表（按巨潮资讯实际公告日对齐）。基本面因子不参与历史回测。")}, meta


def get_notices(symbol: str, days: int = 180) -> tuple[list[dict], Meta]:
    code = normalize_symbol(symbol)
    key = f"notice:{code}:{days}"
    hit = cache.get_frame(key, timedelta(hours=2))
    if hit:
        return hit[0].to_dicts(), _meta(hit[1], hit[2], "hit", "notice")
    end = cache.now_cn().date()
    start = end - timedelta(days=days)
    try:
        pdf = GUARDS["cninfo"].call(_ak().stock_zh_a_disclosure_report_cninfo, symbol=code, market="沪深京",
                                    start_date=start.strftime("%Y%m%d"), end_date=end.strftime("%Y%m%d"))
    except DataUnavailable:
        stale = cache.get_frame_any_age(key)
        if stale:
            return stale[0].to_dicts(), _meta(stale[1], stale[2], "stale", "notice")
        raise
    df = pl.from_pandas(pdf.astype(str)).rename({"公告标题": "title", "公告时间": "date", "公告链接": "url"}).select("date", "title", "url")
    cache.put_frame(key, df, "巨潮资讯")
    return df.to_dicts(), _meta("巨潮资讯", cache.now_cn(), "miss", "notice")


def get_fund_flow(symbol: str) -> tuple[list[dict], Meta]:
    """个股主力资金流（东方财富，按日）。东方财富不可用时返回快照中的当日主力净流入。"""
    code = normalize_symbol(symbol)
    key = f"flow:{code}"
    hit = cache.get_frame(key, timedelta(minutes=30))
    if hit:
        return hit[0].to_dicts(), _meta(hit[1], hit[2], "hit", "board")
    try:
        pdf = GUARDS["em_his"].call(_ak().stock_fund_flow_individual_hist_em, symbol=code, market=market_prefix(code))
        df = pl.from_pandas(pdf.astype(str))
        rename = {c: c for c in df.columns}
        df = df.rename(rename)
        keep = [c for c in df.columns if c in ("日期", "收盘价", "涨跌幅", "主力净流入-净额", "主力净流入-净占比",
                                                "超大单净流入-净额", "大单净流入-净额", "中单净流入-净额", "小单净流入-净额")]
        df = df.select(keep).tail(120)
        cache.put_frame(key, df, "东方财富")
        return df.to_dicts(), _meta("东方财富", cache.now_cn(), "miss", "board")
    except DataUnavailable as e:
        stale = cache.get_frame_any_age(key)
        if stale:
            return stale[0].to_dicts(), _meta(stale[1], stale[2], "stale", "board", str(e))
        raise


def get_profile(symbol: str) -> tuple[dict, Meta]:
    code = normalize_symbol(symbol)
    key = f"profile:{code}"
    hit = cache.get_frame(key, timedelta(days=30))
    if hit:
        return hit[0].to_dicts()[0], _meta(hit[1], hit[2], "hit", "fin")
    pdf = GUARDS["cninfo"].call(_ak().stock_profile_cninfo, symbol=code)
    df = pl.from_pandas(pdf.astype(str)).head(1)
    cache.put_frame(key, df, "巨潮资讯")
    return df.to_dicts()[0], _meta("巨潮资讯", cache.now_cn(), "miss", "fin")


def get_industry_of(symbol: str) -> str | None:
    try:
        p, _ = get_profile(symbol)
        return p.get("所属行业") or None
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------------------
# 市场：涨跌停池、板块、热度
# ---------------------------------------------------------------------------
def _pool(kind: str, d: date, wait: bool = False) -> tuple[pl.DataFrame, Meta]:
    fn = {"zt": "stock_zt_pool_em", "dt": "stock_zt_pool_dtgc_em", "zb": "stock_zt_pool_zbgc_em"}[kind]
    cal, _ = get_calendar()
    now = cache.now_cn()
    from .calendar import CLOSE_SETTLED
    settled = datetime.combine(d, CLOSE_SETTLED, tzinfo=CN_TZ)
    key = f"pool:{kind}:{d.isoformat()}"

    def fresh(at: datetime) -> bool:
        if at >= settled:            # 收盘后抓的才是当天终值，永久有效；但结果为空可能是数据源还没准备好，6 小时后再确认一次
            hit = cache.get_frame_any_age(key)
            return not (hit and hit[0].is_empty()) or cache.is_fresh(at, timedelta(hours=6))
        return d == now.date() and cal.is_current(at, now, timedelta(minutes=2))

    def fetch():
        pdf = GUARDS["em_pool"].call(getattr(_ak(), fn), date=d.strftime("%Y%m%d"))
        df = pl.from_pandas(pdf) if len(pdf) else pl.DataFrame()
        if not df.is_empty():
            df = df.with_columns([pl.col(c).cast(pl.Utf8) for c in df.columns if df[c].dtype == pl.Object])
        return df, "东方财富"
    return _serve(key, "pool", fetch, fresh, wait)


def get_limit_pools(d: date | None = None, wait: bool = False) -> tuple[dict[str, pl.DataFrame], Meta]:
    if d is None:
        cal, _ = get_calendar()
        now = cache.now_cn()
        opened = cal.is_trading_day(now.date()) and now.time() >= datetime.strptime("09:30", "%H:%M").time()
        d = now.date() if opened else cal.prev_trading_day(now.date())
    out, metas = {}, []
    for k in ("zt", "dt", "zb"):
        try:
            out[k], m = _pool(k, d, wait)
            metas.append(m)
        except DataUnavailable:
            out[k] = None
    if not metas:
        raise DataUnavailable("涨跌停池获取失败（东方财富可能限流）")
    meta = metas[-1]
    meta.extra = {"date": d.isoformat(), "refreshing": any(m.extra.get("refreshing") for m in metas)}
    return out, meta


def get_industry_summary(wait: bool = False) -> tuple[pl.DataFrame, Meta]:
    def fetch():
        pdf = GUARDS["ths"].call(_ak().stock_board_industry_summary_ths)
        df = pl.from_pandas(pdf).rename({"板块": "name", "涨跌幅": "pct_chg", "总成交额": "amount_yi", "净流入": "net_inflow_yi",
                                          "上涨家数": "up", "下跌家数": "down", "领涨股": "leader", "领涨股-涨跌幅": "leader_pct"})
        return df.select([c for c in ("name", "pct_chg", "amount_yi", "net_inflow_yi", "up", "down", "leader", "leader_pct") if c in df.columns]), "同花顺"
    return _serve("industry:summary", "board", fetch, _market_fresh(timedelta(minutes=3)), wait)


def get_industry_rank(horizon: str, wait: bool = False) -> tuple[pl.DataFrame, Meta]:
    """horizon: 3日排行 / 5日排行 / 10日排行 / 20日排行"""
    def fetch():
        pdf = GUARDS["ths"].call(_ak().stock_fund_flow_industry_ths, symbol=horizon)
        return pl.from_pandas(pdf.astype(str)).select(
            pl.col("行业").alias("name"),
            pl.col("阶段涨跌幅").str.replace("%", "").cast(pl.Float64, strict=False).alias("pct_chg"),
            pl.col("净额").cast(pl.Float64, strict=False).alias("net_inflow_yi"),
            pl.col("公司家数").cast(pl.Int64, strict=False).alias("count"),
        ), "同花顺"
    return _serve(f"industry:rank:{horizon}", "board", fetch, _market_fresh(timedelta(minutes=10)), wait)


def get_industry_history(name: str, days: int = 250) -> tuple[pl.DataFrame, Meta]:
    key = f"industry:hist:{name}"
    hit = cache.get_frame(key, timedelta(hours=6))
    if hit:
        return hit[0], _meta(hit[1], hit[2], "hit", "board")
    end = cache.now_cn().date()
    start = end - timedelta(days=int(days * 1.6))
    pdf = GUARDS["ths"].call(_ak().stock_board_industry_index_ths, symbol=name,
                             start_date=start.strftime("%Y%m%d"), end_date=end.strftime("%Y%m%d"))
    df = pl.from_pandas(pdf).select(pl.col("日期").cast(pl.Date).alias("date"), pl.col("收盘价").cast(pl.Float64).alias("close"),
                                    pl.col("成交额").cast(pl.Float64).alias("amount"))
    cache.put_frame(key, df, "同花顺")
    return df, _meta("同花顺", cache.now_cn(), "miss", "board")


BAIDU_HOT_URL = "https://finance.pae.baidu.com/selfselect/listsugrecomm"
HOT_SCHEMA = {"rank": pl.Utf8, "symbol": pl.Utf8, "name": pl.Utf8, "pct_chg": pl.Utf8, "heat": pl.Int64}


def _baidu_hot_raw(day: date, hour: int, n: int = 30) -> list[dict]:
    r = GUARDS["baidu"].call(_http.get, BAIDU_HOT_URL, params={
        "bizType": "wisexmlnew", "dsp": "iphone", "product": "search", "style": "tablelist", "market": "ab", "type": "今日",
        "day": day.strftime("%Y%m%d"), "hour": hour, "pn": 0, "rn": n, "finClientType": "pc"})
    try:
        r.raise_for_status()
        body = r.json()["Result"]["list"]["body"]
        return [{"symbol": str(x["code"]), "name": str(x["name"]).strip(), "exchange": str(x.get("exchange") or ""),
                 "pct_chg": str(x.get("pxChangeRate") or "").replace("%", ""), "heat": int(float(x.get("heat") or 0))} for x in body]
    except (httpx.HTTPError, KeyError, TypeError, ValueError) as e:
        raise DataUnavailable(f"百度热搜格式异常：{type(e).__name__}") from e


def _baidu_placeholder() -> set[tuple[str, int]]:
    """百度热搜在没有数据的日期（以及每天上午数据生成前）会返回一份固定的榜单，看起来和真的一样。
    取一个不可能有数据的老日期作为对照，内容和它相同的一律当作“没有数据”。"""
    key = "hot:placeholder"
    hit = cache.get_frame(key, timedelta(days=7))
    if not hit:
        rows = _baidu_hot_raw(date(2020, 1, 1), 12)
        df = pl.DataFrame({"symbol": [r["symbol"] for r in rows], "heat": [r["heat"] for r in rows]}, schema={"symbol": pl.Utf8, "heat": pl.Int64})
        cache.put_frame(key, df, "百度股市通（对照样本）")
        hit = (df, "", cache.now_cn())
    return set(zip(hit[0]["symbol"].to_list(), hit[0]["heat"].to_list()))


def baidu_hot(day: date, hour: int) -> list[dict]:
    """某天某小时的热搜榜（只保留沪深北 A 股）。没有真实数据时返回空列表。"""
    rows = _baidu_hot_raw(day, hour)
    fake = _baidu_placeholder()
    if rows and sum((r["symbol"], r["heat"]) in fake for r in rows) >= len(rows) / 2:
        return []
    rows = [r for r in rows if r["exchange"] in ("SH", "SZ", "BJ") and len(r["symbol"]) == 6 and r["symbol"].startswith(_A_SHARE)]
    return [{"rank": str(i), **{k: r[k] for k in ("symbol", "name", "pct_chg", "heat")}} for i, r in enumerate(rows, 1)]


def _hot_from_em() -> tuple[pl.DataFrame, str]:
    pdf = GUARDS["em_hot"].call(_ak().stock_hot_rank_em)
    df = pl.from_pandas(pdf.astype(str)).select(
        pl.col("当前排名").alias("rank"), pl.col("代码").str.slice(-6).alias("symbol"), pl.col("股票名称").alias("name"),
        pl.col("涨跌幅").alias("pct_chg"), pl.lit(None, pl.Int64).alias("heat"))
    if df.is_empty():
        raise DataUnavailable("东方财富人气榜返回空")
    return df, "东方财富人气榜"


def _hot_from_baidu() -> tuple[pl.DataFrame, str]:
    now = cache.now_cn()
    tries = [(now.date(), h) for h in range(now.hour, max(now.hour - 3, -1), -1)] + [(now.date() - timedelta(days=i), 23) for i in range(1, 4)]
    for d, h in tries:
        rows = baidu_hot(d, h)
        if rows:
            return pl.DataFrame(rows, schema=HOT_SCHEMA), f"百度股市通热搜（{d.month} 月 {d.day} 日 {h} 点）"
    raise DataUnavailable("百度热搜最近几天都没有真实数据")


def _hot_from_activity() -> tuple[pl.DataFrame, str]:
    """人气榜都取不到时的替代：按换手率排的“成交活跃榜”（成交额 ≥ 1 亿），名称里如实写明口径。"""
    spot, m = get_spot(wait=True)
    act = (spot.filter((pl.col("amount") >= 1e8) & ~pl.col("name").str.contains("ST"))
           .sort("turnover_rate", descending=True, nulls_last=True).head(50).with_row_index("rank", offset=1))
    return act.select(pl.col("rank").cast(pl.Utf8), "symbol", "name", pl.col("pct_chg").cast(pl.Utf8), pl.lit(None, pl.Int64).alias("heat")), \
        f"成交活跃榜（人气榜暂不可用，由{m.source}行情按换手率计算）"


def _fetch_hot() -> tuple[pl.DataFrame, str]:
    errors = []
    for fn in (_hot_from_em, _hot_from_baidu, _hot_from_activity):
        try:
            return fn()
        except (DataUnavailable, httpx.HTTPError) as e:
            errors.append(str(e)[:120])
    raise DataUnavailable("热度榜获取失败：" + "；".join(errors))


def get_hot_list(wait: bool = False) -> tuple[list[dict], Meta]:
    df, meta = _serve("hot:list", "board", _fetch_hot, lambda at: cache.is_fresh(at, timedelta(minutes=15)), wait)
    return df.to_dicts(), meta


def get_delisted() -> tuple[pl.DataFrame, Meta]:
    """退市股票清单（用于提示幸存者偏差）。"""
    key = "delisted"
    hit = cache.get_frame(key, timedelta(days=7))
    if hit:
        return hit[0], _meta(hit[1], hit[2], "hit", "fin")
    pdf = GUARDS["sina"].call(_ak().stock_info_sh_delist)
    df = pl.from_pandas(pdf.astype(str)).select(pl.col("公司代码").alias("symbol"), pl.col("公司简称").alias("name"),
                                                pl.col("暂停上市日期").alias("delist_date"))
    cache.put_frame(key, df, "上交所(经AKShare)")
    return df, _meta("上交所(经AKShare)", cache.now_cn(), "miss", "fin")


def get_index_constituents(index_code: str = "000300") -> tuple[list[str], Meta]:
    key = f"cons:{index_code}"
    hit = cache.get_frame(key, timedelta(days=3))
    if hit:
        return hit[0]["symbol"].to_list(), _meta(hit[1], hit[2], "hit", "fin")
    pdf = GUARDS["sina"].call(_ak().index_stock_cons_csindex, symbol=index_code)
    df = pl.from_pandas(pdf.astype(str)).select(pl.col("成分券代码").alias("symbol"), pl.col("成分券名称").alias("name"))
    cache.put_frame(key, df, "中证指数公司")
    return df["symbol"].to_list(), _meta("中证指数公司", cache.now_cn(), "miss", "fin", "当前成分股（非历史时点成分）")


def safe_call(fn: Callable[..., Any], *args, **kwargs):
    """API 层统一使用：把 DataUnavailable 转成 (None, 错误信息)。"""
    try:
        return fn(*args, **kwargs), None
    except DataUnavailable as e:
        return None, str(e)


def warm_cache() -> dict:
    """后台预热：把首页需要的慢接口提前准备好，打开页面时直接用。
    每项都有各自的有效期，仍有效时不会重复请求，所以频繁调用也不会给数据源增加压力。"""
    done, errs = [], []
    for name, fn in (("指数", lambda: get_index_quotes(wait=True)), ("全市场行情", lambda: get_spot(wait=True)),
                     ("涨跌停", lambda: get_limit_pools(wait=True)), ("热搜", lambda: get_hot_list(wait=True)),
                     ("行业", lambda: get_industry_summary(wait=True)), ("行业5日", lambda: get_industry_rank("5日排行", wait=True)),
                     ("行业10日", lambda: get_industry_rank("10日排行", wait=True)), ("行业20日", lambda: get_industry_rank("20日排行", wait=True)),
                     ("沪深300", lambda: get_index_daily("sh000300"))):
        try:
            _, meta = fn()
            (errs if meta.cache == "stale" else done).append(name if meta.cache != "stale" else f"{name}：{meta.note[:120]}")
        except Exception as e:  # noqa: BLE001
            errs.append(f"{name}：{str(e)[:120]}")
    return {"done": done, "errors": errs}
