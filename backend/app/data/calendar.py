"""交易日历与交易时段判断（北京时间）。"""
from __future__ import annotations

import bisect
from datetime import date, datetime, time, timedelta

from ..config import CN_TZ

MORNING = (time(9, 30), time(11, 30))
AFTERNOON = (time(13, 0), time(15, 0))
DAILY_BAR_READY = time(15, 30)   # 收盘后约半小时，免费数据源的日 K 基本完成更新
CLOSE_SETTLED = time(15, 5)      # 收盘价在 15:00 确定，再留 5 分钟给行情源更新
# 一天里行情“定格”的时刻：午间休市、收盘、科创板/创业板盘后固定价格交易结束（影响成交量）
CHECKPOINTS = (time(11, 31), CLOSE_SETTLED, time(15, 35))

# 交易所提前公布的休市安排（含首尾，周末本来就休市）。
# 免费日历接口往往要到年底甚至次年年初才补上新一年，先用官方公告推算，避免 1 月初把每天都当成休市。
# 方法已用 2026 年检验：由官方公告推出的 242 个交易日与新浪日历完全一致。
OFFICIAL_CLOSURES: dict[int, list[tuple[date, date, str]]] = {
    2027: [
        (date(2027, 1, 1), date(2027, 1, 3), "元旦"),
        (date(2027, 2, 5), date(2027, 2, 13), "春节"),
        (date(2027, 4, 3), date(2027, 4, 5), "清明节"),
        (date(2027, 5, 1), date(2027, 5, 5), "劳动节"),
        (date(2027, 6, 9), date(2027, 6, 9), "端午节"),
        (date(2027, 9, 15), date(2027, 9, 15), "中秋节"),
        (date(2027, 10, 1), date(2027, 10, 7), "国庆节"),
    ],
}
OFFICIAL_SOURCE = {2027: "上交所 2026-12-23《关于2027年部分节假日休市安排的通知》"}


def _weekdays(start: date, end: date) -> list[date]:
    out, d = [], start
    while d <= end:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def days_from_closures(year: int, closures: list[tuple[date, date, str]]) -> list[date]:
    """由官方休市安排推出全年交易日。A 股周末一律休市，调休的周末上班日也不开市。"""
    return [d for d in _weekdays(date(year, 1, 1), date(year, 12, 31)) if not any(a <= d <= b for a, b, _ in closures)]


def extend_days(days: list[date], until: date) -> tuple[list[date], list[int], list[int]]:
    """把日历补到 until 所在年的年底。返回 (交易日, 按官方公告补的年份, 只能按工作日估算的年份)。

    只补数据源完全没有的年份；数据源已有的日期一律以数据源为准。"""
    days = sorted(set(days))
    if not days:
        return days, [], []
    official, approx = [], []
    for y in range(days[-1].year + (1 if days[-1] >= date(days[-1].year, 12, 25) else 0), until.year + 1):
        if y in OFFICIAL_CLOSURES:
            new, bucket = days_from_closures(y, OFFICIAL_CLOSURES[y]), official
        else:
            new, bucket = _weekdays(date(y, 1, 1), date(y, 12, 31)), approx
        new = [d for d in new if d > days[-1]]
        if new:
            bucket.append(y)
            days += new
    return days, official, approx


class TradingCalendar:
    def __init__(self, days: list[date]):
        self.days = sorted(set(days))

    def is_trading_day(self, d: date) -> bool:
        i = bisect.bisect_left(self.days, d)
        return i < len(self.days) and self.days[i] == d

    def prev_trading_day(self, d: date, inclusive: bool = False) -> date:
        i = bisect.bisect_right(self.days, d) if inclusive else bisect.bisect_left(self.days, d)
        return self.days[max(i - 1, 0)]

    def next_trading_day(self, d: date) -> date:
        i = bisect.bisect_right(self.days, d)
        if i < len(self.days):
            return self.days[i]
        n = d + timedelta(days=1)          # 超出日历范围：退而求其次取下一个工作日，绝不能返回过去的日期
        while n.weekday() >= 5:
            n += timedelta(days=1)
        return n

    def recent(self, n: int, end: date) -> list[date]:
        i = bisect.bisect_right(self.days, end)
        return self.days[max(0, i - n): i]

    def is_trading_time(self, now: datetime) -> bool:
        now = now.astimezone(CN_TZ)
        if not self.is_trading_day(now.date()):
            return False
        t = now.time()
        return MORNING[0] <= t <= MORNING[1] or AFTERNOON[0] <= t <= AFTERNOON[1]

    def session_state(self, now: datetime) -> str:
        now = now.astimezone(CN_TZ)
        if not self.is_trading_day(now.date()):
            return "休市"
        t = now.time()
        if t < time(9, 15):
            return "盘前"
        if t < MORNING[0]:
            return "集合竞价"
        if t <= MORNING[1]:
            return "交易中"
        if t < AFTERNOON[0]:
            return "午间休市"
        if t <= AFTERNOON[1]:
            return "交易中"
        return "已收盘"

    def last_checkpoint(self, now: datetime) -> datetime:
        """最近一次行情定格的时刻。非交易时段里，在它之后抓到的行情到下次开盘前都不会再变。"""
        now = now.astimezone(CN_TZ)
        today = now.date()
        if self.is_trading_day(today):
            for cp in reversed(CHECKPOINTS):
                if now.time() >= cp:
                    return datetime.combine(today, cp, tzinfo=CN_TZ)
        return datetime.combine(self.prev_trading_day(today), CHECKPOINTS[-1], tzinfo=CN_TZ)

    def is_current(self, fetched_from: datetime, now: datetime, live_ttl: timedelta) -> bool:
        """fetched_from（开始抓取的时刻）的行情现在还能不能直接用。
        交易时段看有没有超过 live_ttl；非交易时段看是不是在最近一次定格之后抓的。"""
        if self.is_trading_time(now):
            return now - fetched_from <= live_ttl
        return fetched_from >= self.last_checkpoint(now)

    def quote_date(self, now: datetime) -> date:
        """此刻的行情属于哪个交易日：开盘前（9:15 之前）看到的仍是上一个交易日的收盘行情。"""
        now = now.astimezone(CN_TZ)
        if self.is_trading_day(now.date()) and now.time() >= time(9, 15):
            return now.date()
        return self.prev_trading_day(now.date())

    def is_closed_for_day(self, now: datetime) -> bool:
        """今天是交易日，而且收盘价已经确定。"""
        now = now.astimezone(CN_TZ)
        return self.is_trading_day(now.date()) and now.time() >= CLOSE_SETTLED

    def last_complete_bar_date(self, now: datetime) -> date:
        """当前时刻“应当已经存在”的最新完整日 K 日期。"""
        now = now.astimezone(CN_TZ)
        today = now.date()
        if self.is_trading_day(today) and now.time() >= DAILY_BAR_READY:
            return today
        return self.prev_trading_day(today)


def weekday_fallback_calendar(start: date, end: date) -> TradingCalendar:
    """仅当日历接口不可用时的降级方案：工作日近似（会把节假日误判为交易日）。"""
    return TradingCalendar(_weekdays(start, end))
