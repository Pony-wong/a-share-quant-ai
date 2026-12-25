"""热搜成绩单：昨天大家都在搜的股票，后来怎么样了？

- 每个交易日收盘时（15 点）的热搜前 10 存进 hot_daily，漏掉的日子从百度热搜的历史榜补；
- 数据源没有数据的日期会返回一份固定的假榜，provider.baidu_hot 已识别并返回空，这里跳过，不补、不编；
- 结果只用真实成交价计算，期间有分红送转的按复权因子折算。
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import date, datetime, timedelta
from datetime import time as clock

import polars as pl

from ..config import CN_TZ
from ..data import cache, provider
from ..data.cache import now_cn
from ..db import get_db
from ..quant.rules import is_new_no_limit, limit_pct, limit_prices, round_price

log = logging.getLogger("hot")

LOOKBACK = 12              # 往回补最近多少个交易日（更早的历史榜数据源已经没有了）
TOP_N = 10
LIST_HOUR = 15             # 用收盘时的榜单：看到它之后，最早只能第二天开盘买
LIST_FINAL = clock(16, 0)  # 15 点这一档的榜单到 16 点才不再变化，当天的要等到这时才存
BARS_FINAL = clock(18, 0)  # 傍晚还没有当天的日线，就是停牌（刚收盘那会儿可能只是数据源还没更新）
PAUSE_S = 1.0              # 相邻两次榜单请求的间隔，太快会被对方断开连接
MAX_BARS_PER_RUN = 40      # 一次最多下载多少只的日线，剩下的下次继续
LATE_STOP = 3              # 连着几只都没有最新一天的日线，就当作数据源还没更新
ENOUGH_N, ENOUGH_DAYS = 30, 10
MAX_UNKNOWN = 0.2          # 缺日线的超过两成，就先不公布成绩
RETRY_IDLE_S = 1800        # 上一次更新毫无进展时，半小时内不再自动重试
GOOD_SOURCE = "新浪财经"   # 只有它的复权是等比的；其他源用加减法复权，会把涨跌幅算歪，不拿来算成绩
_NODATA = "hot:nodata"     # 已确认数据源没有真实榜单的日期，不再反复去问
LOG_KEY = "hot:daily"      # 上一次更新成绩单的时间
_run_lock = threading.Lock()
_last_run: dict = {"at": None, "progress": 0}


# ---------------------------------------------------------------------------
# 补记榜单、准备日线（后台任务）
# ---------------------------------------------------------------------------
def _closed_days(cal, now: datetime, n: int) -> list[date]:
    today = now.date()
    end = today if cal.is_closed_for_day(now) else cal.prev_trading_day(today)
    return cal.recent(n, end)


def _recorded_days() -> set[date]:
    return {r[0] for r in get_db().execute("SELECT DISTINCT date FROM hot_daily")}


def _nodata_days() -> set[date]:
    hit = cache.get_frame_any_age(_NODATA)
    return set(hit[0]["date"].to_list()) if hit else set()


def _missing_days(cal, now: datetime) -> list[date]:
    skip = _recorded_days() | _nodata_days()
    if now.time() < LIST_FINAL:
        skip.add(now.date())
    return [d for d in _closed_days(cal, now, LOOKBACK) if d not in skip]


def _exit_day(cal, d: date) -> date:
    return cal.next_trading_day(cal.next_trading_day(d))


def _bars_state(symbols: list[str]) -> dict[str, tuple[date | None, datetime]]:
    """已经下载好、可以拿来算成绩的股票 → (日线的最后一天, 最后一次下载的时刻)。"""
    if not symbols:
        return {}
    marks = ",".join("?" * len(symbols))
    last = dict(get_db().execute(
        f"SELECT symbol, max(date) FROM kline WHERE period = 'daily' AND adjust = 'hfq' AND symbol IN ({marks}) GROUP BY symbol", symbols))
    rows = get_db().execute(f"SELECT key, fetched_at FROM fetch_log WHERE source = ? AND key IN ({marks})",
                            [GOOD_SOURCE, *(f"daily:{s}:hfq" for s in symbols)])
    return {s: (last.get(s), at) for s, at in ((k.split(":")[1], at) for k, at in rows)}


def _covers(state: tuple[date | None, datetime] | None, d: date) -> bool:
    """手头的日线够不够判断 d 这天：已经有 d 或更晚的数据，或者是 d 当天傍晚以后下载的（那时还没有就是停牌）。"""
    if state is None:
        return False
    last, at = state
    return (last is not None and last >= d) or at.astimezone(CN_TZ) >= datetime.combine(d, BARS_FINAL, tzinfo=CN_TZ)


def _bars_needed(cal, now: datetime) -> dict[str, date]:
    """算成绩还缺日线的股票 → 需要到哪一天。"""
    last_bar = cal.last_complete_bar_date(now)
    need: dict[str, date] = {}
    for d, sym in get_db().execute("SELECT date, symbol FROM hot_daily ORDER BY date DESC, rank"):
        if cal.next_trading_day(d) <= last_bar:
            need[sym] = max(need.get(sym, d), min(_exit_day(cal, d), last_bar))
    state = _bars_state(list(need))
    return {s: until for s, until in need.items() if not _covers(state.get(s), until)}


def needs_update() -> bool:
    """有没有可以补的榜单或日线。上次更新毫无进展时先歇半小时，避免打开页面就反复请求。"""
    if _last_run["at"] is not None and _last_run["progress"] == 0 and time.monotonic() - _last_run["at"] < RETRY_IDLE_S:
        return False
    cal, _ = provider.get_calendar()
    now = now_cn()
    return bool(_missing_days(cal, now) or _bars_needed(cal, now))


def _save_day(d: date, rows: list[dict]) -> None:
    with get_db().transaction() as tx:
        for i, r in enumerate(rows[:TOP_N], 1):
            tx.execute("INSERT OR IGNORE INTO hot_daily VALUES (?, ?, ?, ?, ?)", [d, i, r["symbol"], r["name"], "百度股市通热搜（15 点）"])


def daily_update() -> dict:
    """补记最近缺的热搜榜，再为算成绩准备日线。可以重复调用：已有的不会重复下载，一次没做完下次继续。"""
    if not _run_lock.acquire(blocking=False):
        return {"skipped": "上一次更新还没结束"}
    try:
        cal, _ = provider.get_calendar()
        now = now_cn()
        recorded, no_data, failed, bad = [], [], [], 0
        for d in reversed(_missing_days(cal, now)):          # 从最近的一天开始
            try:
                rows = provider.baidu_hot(d, LIST_HOUR)
            except Exception as e:  # noqa: BLE001
                failed.append(f"{d} 榜单：{str(e)[:80]}")
                bad += 1
                if bad >= 2:                                 # 连着两次失败多半是接口出了问题，剩下的下次再补
                    break
                time.sleep(PAUSE_S * 3)
                continue
            bad = 0
            if rows:
                _save_day(d, rows)
                recorded.append(d)
            else:
                no_data.append(d)
            time.sleep(PAUSE_S)
        settled = [d for d in no_data if (now.date() - d).days >= 2]      # 刚过去的一两天可能只是还没生成，以后再问一次
        if settled:
            days = sorted(_nodata_days() | set(settled))[-60:]
            cache.put_frame(_NODATA, pl.DataFrame({"date": days}, schema={"date": pl.Date}), "百度股市通")
        todo = _bars_needed(cal, now)
        have = _bars_state(list(todo))
        prev, prepared, late = cal.prev_trading_day(cal.last_complete_bar_date(now)), 0, 0
        for sym in list(todo)[:MAX_BARS_PER_RUN]:
            if late >= LATE_STOP and sym in have and (have[sym][0] or date.min) >= prev:
                continue                                     # 只差最新一天，而数据源还没更新这一天：不白跑一趟
            try:
                _, meta = provider.get_daily_bars(sym)
                if meta.cache == "stale":
                    raise provider.DataUnavailable(meta.note)
            except Exception as e:  # noqa: BLE001  单只失败不影响其他
                failed.append(f"{sym} 日线：{str(e)[:80]}")
                continue
            ready = _covers(_bars_state([sym]).get(sym), todo[sym])
            prepared, late = prepared + ready, 0 if ready else late + 1
        left = len(_bars_needed(cal, now))
        try:
            provider.get_index_daily("sh000300")             # 用来对比：同样的买卖时间，大盘涨跌多少
        except Exception as e:  # noqa: BLE001
            failed.append(f"沪深300 日线：{str(e)[:80]}")
        cache.log_fetch(LOG_KEY, "百度股市通热搜", len(recorded))
        _last_run.update(at=time.monotonic(), progress=len(recorded) + prepared)
        if failed:
            log.warning("热搜成绩单有 %d 项没更新成功：%s", len(failed), "；".join(failed[:5]))
        msg = f"补记 {len(recorded)} 天热搜，准备好 {prepared} 只股票的日线" + (f"，还差 {left} 只" if left else "") + \
              ("（数据源还没更新最新一天的，晚点再补）" if late >= LATE_STOP else "（下次继续）" if left else "") + \
              (f"；{len(failed)} 项没成功：{failed[0]}" if failed else "")
        return {"ok": not failed or _last_run["progress"] > 0, "message": msg, "recorded": [str(d) for d in sorted(recorded)],
                "no_data": [str(d) for d in sorted(no_data)], "prepared": prepared, "failed": failed[:10], "left": left}
    finally:
        _run_lock.release()


# ---------------------------------------------------------------------------
# 算成绩（只读缓存，不联网）
# ---------------------------------------------------------------------------
def _load_bars(symbols: list[str], start: date) -> dict[str, dict[date, dict]]:
    """{代码: {日期: {o, c 真实的开盘/收盘价, hc 后复权收盘价, v 成交量}}}"""
    if not symbols:
        return {}
    marks = ",".join("?" * len(symbols))
    rows = get_db().execute(
        f"SELECT r.symbol, r.date, r.open, r.close, h.close, r.volume FROM kline r JOIN kline h "
        f"ON h.symbol = r.symbol AND h.date = r.date AND h.period = 'daily' AND h.adjust = 'hfq' "
        f"WHERE r.period = 'daily' AND r.adjust = 'none' AND r.date >= ? AND r.symbol IN ({marks})", [start, *symbols])
    out: dict[str, dict[date, dict]] = {}
    for s, d, o, c, hc, v in rows:
        out.setdefault(s, {})[d] = {"o": o, "c": c, "hc": hc, "v": v}
    return out


def _traded(bar: dict | None) -> bool:
    return bool(bar) and all(bar[k] for k in ("o", "c", "hc", "v"))


def _bar_before(bars: dict[date, dict], day: date) -> dict | None:
    """day 之前最近一个有成交的交易日。"""
    k = max((x for x in bars if x < day and _traded(bars[x])), default=None)
    return bars[k] if k else None


def _factor_jump(a: dict, b: dict) -> float:
    """从 a 到 b 复权因子变成了几倍，只有除权除息才会变。
    后复权价只有两位小数，低价股光取整就有零点几个百分点的误差；变化小到取整就能解释时当作没变，直接用真实成交价算。"""
    k = (b["hc"] / b["c"]) / (a["hc"] / a["c"])
    return 1.0 if abs(k - 1) <= 0.006 * (1 / a["hc"] + 1 / b["hc"]) else k


def _limits(code: str, name: str, on: date, prev: dict, bar: dict) -> tuple[float, float] | None:
    """on 这天的涨停价、跌停价；上市头几天不设涨跌幅时返回 None。"""
    if is_new_no_limit(name):
        return None
    ref = round_price(prev["c"] / _factor_jump(prev, bar))       # 前收盘价；遇到除权日就是除权参考价
    return limit_prices(ref, limit_pct(code, on, name=name), code)


def _snapshot_changes(day: date) -> dict[str, tuple[float | None, bool]]:
    """收盘后的全市场快照正好是 day 这天的，就直接用交易所口径的涨跌幅，不必等 15:30 之后的正式日线。"""
    if cache.get_frame_any_age("spot") is None:
        return {}
    try:
        spot, meta = provider.get_spot()
    except provider.DataUnavailable:
        return {}
    if meta.extra.get("date") != str(day) or not meta.extra.get("settled"):
        return {}
    return {r[0]: (r[1], bool(r[2])) for r in spot.select("symbol", "pct_chg", pl.col("volume").fill_null(0)).rows()}


def _latest(cal, now: datetime, lists: dict[date, list[dict]], bars: dict) -> dict | None:
    """最近一份已经有结果的榜单：榜单日收盘 → 下一个交易日收盘。"""
    done = _closed_days(cal, now, 1)[-1]
    for d in sorted(lists, reverse=True):
        r = cal.next_trading_day(d)
        if r > done:
            continue
        snap = _snapshot_changes(r)
        rows, chg = [], []
        for x in lists[d]:
            pct = None
            if x["symbol"] in snap:
                pct = snap[x["symbol"]][0] if snap[x["symbol"]][1] else None
            else:
                mine = bars.get(x["symbol"], {})
                a, b = _bar_before(mine, r), mine.get(r)
                if a and _traded(b):
                    pct = (b["c"] * _factor_jump(a, b) / a["c"] - 1) * 100
            rows.append({"rank": x["rank"], "symbol": x["symbol"], "name": x["name"], "pct_chg": None if pct is None else round(pct, 2)})
            if pct is not None:
                chg.append(round(pct, 2))
        if not chg:
            continue
        return {"list_date": str(d), "result_date": str(r), "n": len(chg), "up": sum(c > 0 for c in chg), "down": sum(c < 0 for c in chg),
                "flat": sum(c == 0 for c in chg), "missing": len(rows) - len(chg), "avg": sum(chg) / len(chg) / 100, "rows": rows}
    return None


def _bench_returns(pairs: list[tuple[date, date]]) -> float | None:
    """同样的买卖时间，沪深300 平均涨跌多少。用来分清是大盘跌，还是热搜股本身跌。"""
    hit = cache.get_frame_any_age("index:sh000300")
    if not hit:
        return None
    px = {r[0]: (r[1], r[2]) for r in hit[0].select("date", "open", "close").tail(80).rows()}
    vals = [px[x][1] / px[e][0] - 1 for e, x in pairs if e in px and x in px and px[e][0]]
    return sum(vals) / len(vals) if vals and len(vals) == len(pairs) else None


def _follow(cal, now: datetime, lists: dict[date, list[dict]], bars: dict, state: dict) -> dict | None:
    last_bar = cal.last_complete_bar_date(now)
    by_day, rets, pairs = [], [], []
    cannot_buy = halted = no_bars = stuck = 0
    for d in sorted(lists):
        entry = cal.next_trading_day(d)
        exit_ = cal.next_trading_day(entry)
        if exit_ > last_bar or (exit_ == now.date() and not any(exit_ in bars.get(x["symbol"], {}) for x in lists[d])):
            continue                                         # 还没到卖出那天，或者当天的日线还没出来：晚点再算
        day = []
        for x in lists[d]:
            b = bars.get(x["symbol"], {})
            e, q = b.get(entry), b.get(exit_)
            if not _traded(e) or not _traded(q):
                if _covers(state.get(x["symbol"]), exit_):
                    halted += 1
                else:
                    no_bars += 1
                continue
            before = _bar_before(b, entry)
            lim = _limits(x["symbol"], x["name"], entry, before, e) if before else None
            if lim and e["o"] >= lim[0] - 0.005:
                cannot_buy += 1
                continue
            lim2 = _limits(x["symbol"], x["name"], exit_, e, q)
            if lim2 and q["c"] <= lim2[1] + 0.005:
                stuck += 1
            day.append(q["c"] * _factor_jump(e, q) / e["o"] - 1)
        if day:
            by_day.append({"date": str(d), "n": len(day), "win": sum(v > 0 for v in day), "avg": sum(day) / len(day)})
            rets += day
            pairs += [(entry, exit_)] * len(day)
    if not rets or no_bars > MAX_UNKNOWN * (len(rets) + no_bars):      # 大半价格还没下载好时先不给结果，免得拿一小部分当全部
        return None
    n, days, win, avg = len(rets), len(by_day), sum(v > 0 for v in rets), sum(rets) / len(rets)
    enough = n >= ENOUGH_N and days >= ENOUGH_DAYS
    bench = _bench_returns(pairs)
    word = f"平均{'赚' if avg > 0 else '亏'} {abs(avg):.1%}" if abs(avg) >= 0.0005 else "平均不赚不亏"
    text = f"最近有记录的 {days} 天里，如果每天都跟着热搜前 {TOP_N} 名去买，{n} 次里有 {win} 次赚、{n - win} 次没赚到，{word}（还没扣手续费）。"
    if bench is not None:
        text += f"同样的买卖时间，沪深300 平均{'涨' if bench >= 0 else '跌'} {abs(bench):.1%}。"
    text += "过去的结果不代表以后。" if enough else f"只有 {days} 天、{n} 次，样本太少，只能看个热闹，不能当成规律。"
    skipped = [f"{k} 次{why}" for k, why in ((cannot_buy, "开盘就涨停买不进"), (halted, "停牌没有交易"), (no_bars, "历史价格还没拿到")) if k]
    rule = (f"算法：每个交易日 15 点的热搜前 {TOP_N} 名，下一个交易日开盘买，再下一个交易日收盘卖（A 股当天买的最早隔天才能卖）。"
            "价格已处理分红送转，没有扣佣金和印花税，同一只股票连续上榜会算几次。")
    if skipped:
        rule += f"没算进去的：{'、'.join(skipped)}。"
    if stuck:
        rule += f"其中 {stuck} 次卖出那天收盘跌停，实际很可能卖不掉，真实结果会更差。"
    return {"days": days, "n": n, "win": win, "lose": n - win, "avg": avg, "enough": enough, "text": text, "rule": rule, "by_day": by_day,
            "bench_avg": bench, "skipped": {"limit_up": cannot_buy, "halted": halted, "no_bars": no_bars}, "limit_down_exit": stuck}


def report() -> dict:
    """成绩单。只用已经存下来的榜单和日线，不联网。"""
    cal, _ = provider.get_calendar()
    now = now_cn()
    since = cal.recent(40, now.date())[0]
    lists: dict[date, list[dict]] = {}
    for r in get_db().query_dicts("SELECT date, rank, symbol, name FROM hot_daily WHERE date >= ? ORDER BY date, rank", [since]):
        lists.setdefault(r["date"], []).append(r)
    if not lists:
        return {"latest": None, "follow": None}
    state = _bars_state(sorted({x["symbol"] for v in lists.values() for x in v}))
    bars = _load_bars(sorted(state), min(lists) - timedelta(days=30))       # 多取一个月：停牌很久的股票也能找到停牌前的价格
    return {"latest": _latest(cal, now, lists, bars), "follow": _follow(cal, now, lists, bars, state)}
