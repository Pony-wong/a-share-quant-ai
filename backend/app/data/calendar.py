"""交易日历与交易时段判断（北京时间）。"""
from __future__ import annotations

import bisect
from datetime import date, datetime, time, timedelta

from ..config import CN_TZ

MORNING = (time(9, 30), time(11, 30))
AFTERNOON = (time(13, 0), time(15, 0))
DAILY_BAR_READY = time(15, 30)   # 收盘后约半小时，免费数据源的日 K 基本完成更新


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
        return self.days[min(i, len(self.days) - 1)]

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

    def last_complete_bar_date(self, now: datetime) -> date:
        """当前时刻“应当已经存在”的最新完整日 K 日期。"""
        now = now.astimezone(CN_TZ)
        today = now.date()
        if self.is_trading_day(today) and now.time() >= DAILY_BAR_READY:
            return today
        return self.prev_trading_day(today)


def weekday_fallback_calendar(start: date, end: date) -> TradingCalendar:
    """仅当日历接口不可用时的降级方案：工作日近似（会把节假日误判为交易日）。"""
    days, d = [], start
    while d <= end:
        if d.weekday() < 5:
            days.append(d)
        d += timedelta(days=1)
    return TradingCalendar(days)
