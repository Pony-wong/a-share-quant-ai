"""模拟交易（虚拟资金，只改本地数据库，不连接任何证券账户）。

- 每笔成交在一个数据库事务内完成，并在事务内确认委托仍然“等着成交”，同时到来的多次撮合也只会成交一次；
- 下单前的试算 preview() 和真正撮合用同一个计价函数 _deal()，两边的价格和费用不会不一样；
- 收盘结算 daily_close() 可以晚跑、补跑：缺哪天就按那天收盘时的持仓和收盘价补哪天。

撮合规则：
- 交易时间里：市价单按当时的报价马上成交（买入贵 0.05%、卖出便宜 0.05%，模拟真实买卖的价差）；限价单等价格合适了才成交；
- 不在交易时间下的委托先记着，等下一次开盘后按当时的价格成交；
- 委托只在当天有效：到收盘还没成交就自动撤销，和交易所的规则一样；
- 涨停时买不进、跌停时卖不出（排队的人太多）；停牌，或者报价超过 10 分钟没更新，也不成交；
- T+1：今天买的股票，下个交易日才能卖；
- 买入股数：主板、创业板是 100 股的整数倍；科创板一次至少 200 股、北交所一次至少 100 股，之后可以 1 股 1 股加；
- 卖出股数：和买入一样；剩下不够一手的零头，要一次全部卖掉；
- 手续费：佣金（每笔最低 5 元）、过户费，卖出时还有印花税；
- 还做不到：分红、送股不会自动算进模拟持仓（免费数据源没有实时的除权信息）。
"""
from __future__ import annotations

import math
import threading
from datetime import date, datetime, timedelta

import polars as pl

from ..config import CN_TZ, SETTINGS
from ..data import provider
from ..data.cache import now_cn
from ..data.calendar import AFTERNOON, MORNING, TradingCalendar
from ..db import get_db
from ..quant.rules import FeeBreakdown, board_of, lot_size, round_price, slipped_price, trade_fees, valid_buy_qty, valid_sell_qty

DEFAULT_ACCOUNT = 1
DEFAULT_CASH = 1_000_000.0
QUOTE_MAX_AGE = timedelta(minutes=10)
GIVE_UP_DAYS = 10          # 收盘价过了这么多天还取不到（多半是退市），就沿用最后一个收盘价
_lock = threading.Lock()   # 进程内串行化所有模拟交易写操作（API 线程与后台撮合线程）

STATUS_LABELS = {"pending": "等着成交", "filled": "已成交", "rejected": "没有成交", "cancelled": "已撤单",
                 "expired": "当天没成交，已自动撤销"}


# ---------------------------------------------------------------------------
# 账户
# ---------------------------------------------------------------------------
def _new_account(tx, initial_cash: float) -> None:
    tx.execute("INSERT INTO paper_account (id, name, initial_cash, cash, created_at) VALUES (?,?,?,?,?)",
               [DEFAULT_ACCOUNT, "默认模拟账户", initial_cash, initial_cash, now_cn()])


def ensure_account(initial_cash: float = DEFAULT_CASH) -> dict:
    db = get_db()
    rows = db.query_dicts("SELECT * FROM paper_account WHERE id = ?", [DEFAULT_ACCOUNT])
    if not rows:
        _new_account(db, initial_cash)
        rows = db.query_dicts("SELECT * FROM paper_account WHERE id = ?", [DEFAULT_ACCOUNT])
    return rows[0]


def reset_account(initial_cash: float) -> dict:
    """清空模拟账户重新开始。本金多少都行，几百元、几千元也可以，方便按自己的真实情况练习。"""
    cash = float(initial_cash)
    if not math.isfinite(cash) or cash <= 0:
        raise ValueError("本金要大于 0")
    with _lock:
        with get_db().transaction() as tx:
            for t in ("paper_lot", "paper_order", "paper_trade", "paper_equity"):
                tx.execute(f"DELETE FROM {t} WHERE account_id = ?", [DEFAULT_ACCOUNT])
            tx.execute("DELETE FROM paper_account WHERE id = ?", [DEFAULT_ACCOUNT])
            _new_account(tx, round(cash, 2))
        return ensure_account()


def holdings(today: date | None = None) -> list[dict]:
    today = today or now_cn().date()
    return get_db().query_dicts(
        "SELECT symbol, any_value(name) AS name, sum(shares) AS shares, sum(shares*cost_price)/sum(shares) AS cost_price, "
        "sum(CASE WHEN buy_date < ? THEN shares ELSE 0 END) AS sellable FROM paper_lot WHERE account_id = ? AND shares > 1e-9 "
        "GROUP BY symbol ORDER BY symbol", [today, DEFAULT_ACCOUNT])


def _lots(db, symbol: str) -> list[dict]:
    """还没卖完的买入批次，先买的在前。db 可以是数据库，也可以是事务。"""
    return db.query_dicts("SELECT id, shares, cost_price, buy_date FROM paper_lot WHERE account_id=? AND symbol=? AND shares>1e-9 "
                          "ORDER BY buy_date, id", [DEFAULT_ACCOUNT, symbol])


# ---------------------------------------------------------------------------
# 规则检查：能不能下、现在能不能成交
# ---------------------------------------------------------------------------
def _qty_problem(code: str, side: str, shares: float) -> str | None:
    """买入股数合不合规（卖出要看持仓，见 _sell_problem）。"""
    if not shares > 0:
        return "股数要大于 0"
    if side == "sell" or valid_buy_qty(shares, code):
        return None
    board = board_of(code)
    if board in ("科创板", "北交所"):
        return f"股数不对：{board}一次至少买 {lot_size(code)} 股，之后可以 1 股 1 股加"
    return "股数不对：要买 100 股的整数倍，比如 100、200、300 股"


def _sell_problem(code: str, shares: float, lots: list[dict], on: date) -> str | None:
    """on：成交那天的日期。当天买的不能卖（T+1），所以要看批次的买入日期。"""
    holding = sum(l["shares"] for l in lots)
    if holding <= 1e-9:
        return "你手上没有这只股票，卖不了"
    if holding + 1e-9 < shares:
        return f"可卖数量不足：你一共只有 {holding:.0f} 股"
    avail = sum(l["shares"] for l in lots if l["buy_date"] < on)
    if avail + 1e-9 < shares:
        return f"今天买的股票，下个交易日才能卖（T+1 规则）。现在能卖 {avail:.0f} 股"
    if not valid_sell_qty(shares, holding, code):
        lot = lot_size(code)
        rule = f"一次至少卖 {lot} 股" if board_of(code) in ("科创板", "北交所") else "要卖 100 股的整数倍"
        return f"股数不合规：{rule}；剩下不到 {lot} 股的零头，要一次全部卖掉"
    return None


def _cash_problem(total: float, cash: float) -> str | None:
    if total > cash + 1e-9:
        return f"可用资金不足：一共要 {total:,.2f} 元（含手续费），账户里只有 {cash:,.2f} 元"
    return None


def _limits(q: dict) -> tuple[float | None, float | None]:
    """涨停价、跌停价。新股上市头几天没有涨跌停，数据源给的是 -1，不能当成价格用。"""
    up, down = q.get("limit_up"), q.get("limit_down")
    return (up if up and up > 0 else None), (down if down and down > 0 else None)


def _wait_reason(q: dict | None, now: datetime, side: str, order_type: str, limit_price: float | None) -> tuple[str, str] | None:
    """交易时间里，现在为什么成交不了：返回 (原因, 什么时候能成交)。能成交时返回 None。"""
    if not q or not q.get("price"):
        return "暂时取不到报价，委托先留着", "取到报价后成交"
    if q.get("suspended"):
        return "这只股票停牌了，今天没有交易", "恢复交易后成交"
    if q.get("date") != now.date().isoformat():
        return f"报价还停在 {q.get('date')}，今天的价格出来之前先不成交", "今天的价格出来后成交"
    try:
        at = datetime.fromisoformat(q["time"])
    except (TypeError, ValueError, KeyError):
        return "报价没有带时间，没法确认是不是最新的，先不成交", "报价恢复正常后成交"
    if now - at > QUOTE_MAX_AGE:
        return f"报价超过 {int(QUOTE_MAX_AGE.total_seconds() // 60)} 分钟未更新（停在 {at:%H:%M}），先不成交", "报价更新后成交"
    price, (up, down) = q["price"], _limits(q)
    if side == "buy" and up and price >= up - 1e-6:
        return f"已经涨停（{up:.2f} 元），排队想买的人太多，现在买不进", "涨停打开后成交"
    if side == "sell" and down and price <= down + 1e-6:
        return f"已经跌停（{down:.2f} 元），排队想卖的人太多，现在卖不出", "跌停打开后成交"
    if order_type == "limit" and side == "buy" and price > limit_price:
        return f"现在 {price:.2f} 元，比你定的 {limit_price:.2f} 元高，先等一等", "价格降到你定的价以内时成交"
    if order_type == "limit" and side == "sell" and price < limit_price:
        return f"现在 {price:.2f} 元，比你定的 {limit_price:.2f} 元低，先等一等", "价格到了你定的价以上时成交"
    return None


def _deal(q: dict, code: str, side: str, shares: float, order_type: str, limit_price: float | None, on: date,
          same_day: bool = True) -> tuple[float, float, FeeBreakdown]:
    """按报价算出 (成交价, 成交金额, 费用)。试算和撮合都用它。
    same_day=False：报价和成交不是同一天（隔天开盘才成交），这时今天的涨跌停价不适用。"""
    px = slipped_price(q["price"], side, SETTINGS.fee.slippage_bps)
    if order_type == "limit":
        px = min(px, limit_price) if side == "buy" else max(px, limit_price)
    up, down = _limits(q) if same_day else (None, None)
    if up:
        px = min(px, up)
    if down:
        px = max(px, down)
    px = round_price(px)
    amount = round(px * shares, 2)
    return px, amount, trade_fees(amount, side, on, code=code, shares=shares)


def _active_date(now: datetime, cal: TradingCalendar | None = None) -> date:
    """委托的生效交易日：交易日收盘前下的单当天生效，否则顺延到下一交易日。"""
    cal = cal or provider.get_calendar()[0]
    d = now.date()
    return d if cal.is_trading_day(d) and now.time() <= AFTERNOON[1] else cal.next_trading_day(d)


def _when(now: datetime, on: date, cal: TradingCalendar) -> str:
    if cal.is_trading_time(now):
        return "现在成交"
    if on == now.date():
        return "今天开盘后成交" if now.time() < MORNING[0] else "下午开盘后成交"
    return "下个交易日开盘后成交"


def _check_type(side: str, order_type: str, limit_price: float | None) -> None:
    if side not in ("buy", "sell"):
        raise ValueError("只能选买入或卖出")
    if order_type not in ("market", "limit"):
        raise ValueError("只能选市价或限价")
    if order_type == "limit" and (not limit_price or limit_price <= 0):
        raise ValueError("用限价的话，要填一个大于 0 的价格")


def _quote_of(code: str) -> dict:
    q = provider.get_quotes([code])[0].get(code)
    if not q:
        raise ValueError(f"找不到 {code} 的报价，请看看代码是不是写错了")
    return q


# ---------------------------------------------------------------------------
# 下单前试算
# ---------------------------------------------------------------------------
def preview(symbol: str, side: str, shares: float, order_type: str = "market", limit_price: float | None = None) -> dict:
    """下单前先算一遍：能不能下、按什么价、手续费多少、之后还剩多少钱。只计算，不写委托。

    - ok=False：现在提交会直接被拒绝，problem 是原因（钱不够、T+1、股数不对）；
    - ok=True 而 problem 有内容：可以提交，但暂时成交不了（涨停、停牌、限价没到），when 写明等到什么时候；
    - total：买入是一共要付的钱，卖出是到手的钱。不在交易时间时按最近的价格估算，开盘后的价格会不一样。"""
    code = provider.normalize_symbol(symbol)
    _check_type(side, order_type, limit_price)
    acct, q = ensure_account(), _quote_of(code)
    now = now_cn()
    cal, _ = provider.get_calendar()
    on, trading = _active_date(now, cal), cal.is_trading_time(now)
    last = q.get("price") or q.get("prev_close")
    if not last:
        raise provider.DataUnavailable(f"暂时取不到 {q.get('name') or code} 的价格，过一会儿再试")
    px, amount, fees = _deal({**q, "price": last}, code, side, shares, order_type, limit_price, on, same_day=on == now.date())
    total = amount + fees.total if side == "buy" else amount - fees.total
    problem = _qty_problem(code, side, shares) or (
        _cash_problem(total, acct["cash"]) if side == "buy" else _sell_problem(code, shares, _lots(get_db(), code), on))
    ok, when = problem is None, _when(now, on, cal)
    if ok and trading:
        wait = _wait_reason(q, now, side, order_type, limit_price)
        if wait:
            problem, when = wait
    elif ok and q.get("suspended"):
        problem, when = "这只股票停牌了，恢复交易后才能成交", "恢复交易后成交"
    return {"ok": ok, "problem": problem, "symbol": code, "name": q.get("name"), "side": side, "price": px, "shares": shares, "amount": amount,
            "fees": {"commission": fees.commission, "stamp_tax": fees.stamp_tax, "transfer_fee": fees.transfer_fee, "total": round(fees.total, 2)},
            "total": round(total, 2), "cash_before": acct["cash"],
            "cash_after": round(acct["cash"] + (total if side == "sell" else -total), 2), "when": when, "estimated": not trading}


# ---------------------------------------------------------------------------
# 下单与撮合
# ---------------------------------------------------------------------------
def _fill(order_id: int, q: dict | None, now: datetime) -> tuple[str, str]:
    """尝试撮合一笔委托（事务内完成）。返回 (状态, 说明)：filled 成交；pending 继续等；rejected 拒绝；gone 委托已经不在了。
    调用方须持有 _lock。"""
    today = now.date()
    db = get_db()
    with db.transaction() as tx:
        rows = tx.query_dicts("SELECT * FROM paper_order WHERE id=? AND status='pending'", [order_id])
        if not rows:
            return "gone", "委托已经不是等着成交的状态"
        order = rows[0]
        sym, side, qty = order["symbol"], order["side"], float(order["shares"])
        wait = _wait_reason(q, now, side, order["order_type"], order["limit_price"])
        if wait:
            return "pending", wait[0]
        exec_px, amount, fees = _deal(q, sym, side, qty, order["order_type"], order["limit_price"], today)
        cash = tx.query_dicts("SELECT cash FROM paper_account WHERE id=?", [DEFAULT_ACCOUNT])[0]["cash"]
        realized = 0.0
        if side == "buy":
            problem = _cash_problem(amount + fees.total, cash)
            if problem:
                return "rejected", problem
            tx.execute("UPDATE paper_account SET cash = cash - ? WHERE id = ?", [amount + fees.total, DEFAULT_ACCOUNT])
            tx.execute("INSERT INTO paper_lot (account_id, symbol, name, shares, cost_price, buy_date) VALUES (?,?,?,?,?,?)",
                       [DEFAULT_ACCOUNT, sym, q.get("name"), qty, (amount + fees.total) / qty, today])
        else:
            lots = _lots(tx, sym)
            problem = _sell_problem(sym, qty, lots, today)
            if problem:
                return "rejected", problem
            remain, cost = qty, 0.0
            for l in (l for l in lots if l["buy_date"] < today):  # 先进先出
                take = min(remain, l["shares"])
                cost += take * l["cost_price"]
                tx.execute("UPDATE paper_lot SET shares = shares - ? WHERE id = ?", [take, l["id"]])
                remain -= take
                if remain <= 1e-9:
                    break
            realized = amount - fees.total - cost
            tx.execute("UPDATE paper_account SET cash = cash + ? WHERE id = ?", [amount - fees.total, DEFAULT_ACCOUNT])
        tx.execute(
            "INSERT INTO paper_trade (account_id, order_id, symbol, name, side, shares, price, amount, commission, stamp_tax, transfer_fee, realized_pnl, traded_at, price_source) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [DEFAULT_ACCOUNT, order_id, sym, q.get("name"), side, qty, exec_px, amount, fees.commission, fees.stamp_tax,
             fees.transfer_fee, realized, now, f"腾讯实时报价 {q.get('time')}"])
        tx.execute("UPDATE paper_order SET status='filled', reason=?, updated_at=? WHERE id=? AND status='pending'",
                   [f"按 {exec_px:.2f} 元成交（当时报价 {q['price']:.2f} 元，已算上买卖价差）", now, order_id])
    return "filled", "成交"


def _mark_unfilled(oid: int, status: str, reason: str, now: datetime) -> None:
    """钱不够、股数不对这类委托直接拒绝；涨跌停、限价没到、报价没更新则继续等。"""
    get_db().execute("UPDATE paper_order SET status=?, reason=?, updated_at=? WHERE id=? AND status='pending'",
                     ["rejected" if status == "rejected" else "pending", reason, now, oid])


def _queue_note(now: datetime, on: date, cal: TradingCalendar) -> str:
    state = {"休市": "今天不开市", "盘前": "还没开盘", "集合竞价": "还没开盘", "午间休市": "中午休市", "已收盘": "今天已经收盘"}
    noon = on == now.date() and now.time() > MORNING[1]
    return (f"{state.get(cal.session_state(now), '现在不是交易时间')}，先记下来，{on.month} 月 {on.day} 日（周{'一二三四五六日'[on.weekday()]}）"
            f"{'下午' if noon else ''}开盘后按当时的价格成交，只在那天有效")


def _with_label(order: dict) -> dict:
    return {**order, "status_label": STATUS_LABELS.get(order["status"], order["status"])}


def place_order(symbol: str, side: str, shares: float, order_type: str = "market", limit_price: float | None = None) -> dict:
    ensure_account()
    sym = provider.normalize_symbol(symbol)
    _check_type(side, order_type, limit_price)
    problem = _qty_problem(sym, side, shares)
    if problem:
        raise ValueError(problem)
    quote = _quote_of(sym)
    with _lock:
        db = get_db()
        now = now_cn()
        cal, _ = provider.get_calendar()
        on = _active_date(now, cal)
        oid = db.execute(
            "INSERT INTO paper_order (account_id, symbol, name, side, shares, order_type, limit_price, status, reason, created_at, updated_at, active_date) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?) RETURNING id",
            [DEFAULT_ACCOUNT, sym, quote.get("name"), side, shares, order_type, limit_price, "pending", "", now, now, on])[0][0]
        if cal.is_trading_time(now):
            status, reason = _fill(oid, quote, now)
        else:
            # 不在交易时间：先查一遍钱和持仓，注定成交不了的当场告诉用户，不用等到开盘
            status, reason = "pending", _queue_note(now, on, cal)
            last = quote.get("price") or quote.get("prev_close")
            if side == "sell":
                problem = _sell_problem(sym, shares, _lots(db, sym), on)
            elif last:
                _, amount, fees = _deal({**quote, "price": last}, sym, side, shares, order_type, limit_price, on, same_day=on == now.date())
                problem = _cash_problem(amount + fees.total, ensure_account()["cash"])
            if problem:
                status, reason = "rejected", problem
        if status in ("pending", "rejected"):
            _mark_unfilled(oid, status, reason, now)
    return _with_label(get_db().query_dicts("SELECT * FROM paper_order WHERE id = ?", [oid])[0])


def expire_orders(now: datetime | None = None) -> int:
    """作废生效日已过（或生效日已收盘）仍未成交的委托。"""
    now = now or now_cn()
    cal, _ = provider.get_calendar()
    rows = get_db().execute(
        "UPDATE paper_order SET status='expired', reason='到收盘还没成交，已自动撤销', updated_at=? "
        f"WHERE account_id=? AND {_EXPIRED} RETURNING id", [now, DEFAULT_ACCOUNT, *_expired_args(now, cal)])
    return len(rows)


_EXPIRED = "status='pending' AND active_date IS NOT NULL AND (active_date < ? OR (active_date = ? AND ?))"


def _expired_args(now: datetime, cal: TradingCalendar) -> list:
    return [now.date(), now.date(), cal.is_trading_day(now.date()) and now.time() > AFTERNOON[1]]


def match_pending() -> int:
    """后台任务：交易时段内撮合挂单。"""
    cal, _ = provider.get_calendar()
    now = now_cn()
    if not cal.is_trading_time(now):
        return 0
    with _lock:
        expire_orders(now)
        db = get_db()
        orders = db.query_dicts("SELECT * FROM paper_order WHERE account_id=? AND status='pending' AND (active_date IS NULL OR active_date <= ?) ORDER BY id",
                                [DEFAULT_ACCOUNT, now.date()])
        if not orders:
            return 0
        q, _ = provider.get_quotes(list({o["symbol"] for o in orders}))
        n = 0
        for o in orders:
            status, reason = _fill(o["id"], q.get(o["symbol"]), now)
            if status == "filled":
                n += 1
            elif status != "gone":
                _mark_unfilled(o["id"], status, reason, now)
        return n


def cancel_order(order_id: int) -> bool:
    with _lock:
        rows = get_db().execute("UPDATE paper_order SET status='cancelled', reason='你自己撤的单', updated_at=? WHERE id=? AND status='pending' RETURNING id",
                                [now_cn(), order_id])
    return bool(rows)


# ---------------------------------------------------------------------------
# 估值、收盘结算、汇总
# ---------------------------------------------------------------------------
def _valuation() -> tuple[list[dict], float, dict | None]:
    hs = holdings()
    quotes, meta = {}, None
    if hs:
        try:
            quotes, meta = provider.get_quotes([h["symbol"] for h in hs])
        except provider.DataUnavailable:
            quotes = {}
    mv = 0.0
    for h in hs:
        q = quotes.get(h["symbol"]) or {}
        h["price"] = q.get("price")
        h["pct_chg"] = q.get("pct_chg")
        h["price_missing"] = q.get("price") is None
        h["market_value"] = (q.get("price") or h["cost_price"]) * h["shares"]
        h["unrealized_pnl"] = h["market_value"] - h["cost_price"] * h["shares"]
        h["unrealized_pct"] = h["unrealized_pnl"] / (h["cost_price"] * h["shares"]) if h["shares"] else 0
        mv += h["market_value"]
    return hs, mv, (meta.dict() if meta else None)


def _unsettled_days(acct: dict, now: datetime, cal: TradingCalendar) -> list[date]:
    """还没有记录净值的交易日：从开户那天到最近一个已经收盘的交易日（最多往回补 400 个交易日）。"""
    last = now.date() if cal.is_closed_for_day(now) else cal.prev_trading_day(now.date())
    opened = acct["created_at"].astimezone(CN_TZ)
    first = opened.date() if opened.time() < AFTERNOON[1] else opened.date() + timedelta(days=1)
    have = {r[0] for r in get_db().execute("SELECT date FROM paper_equity WHERE account_id=?", [DEFAULT_ACCOUNT])}
    return [d for d in cal.recent(400, last) if d >= first and d not in have]


def close_due(now: datetime | None = None) -> bool:
    """还有没有收盘后该做的事：该撤销的委托、没记净值的交易日。"""
    now = now or now_cn()
    cal, _ = provider.get_calendar()
    stale = get_db().execute(f"SELECT count(*) FROM paper_order WHERE account_id=? AND {_EXPIRED}", [DEFAULT_ACCOUNT, *_expired_args(now, cal)])
    return bool(stale[0][0]) or bool(_unsettled_days(ensure_account(), now, cal))


def _state_at_close(d: date, cash: float, shares: dict[str, float], trades: list[dict]) -> tuple[float, dict[str, float]]:
    """倒推某天收盘时的现金和持仓：从现在的状态开始，把那天之后的成交一笔笔撤回去。"""
    pos = dict(shares)
    for t in trades:
        if t["traded_at"].astimezone(CN_TZ).date() <= d:
            continue
        sign = 1 if t["side"] == "buy" else -1
        cash += sign * t["amount"] + t["fee"]
        pos[t["symbol"]] = pos.get(t["symbol"], 0.0) - sign * t["shares"]
    return cash, {s: n for s, n in pos.items() if n > 1e-9}


class _ClosePrices:
    """某个交易日的收盘价。报价还停在那天时直接用；否则查不复权日线，那天停牌就沿用停牌前的收盘价。"""

    def __init__(self, symbols: list[str], now: datetime):
        self.now, self.bars = now, {}
        try:
            self.quotes = provider.get_quotes(symbols)[0] if symbols else {}
        except provider.DataUnavailable:
            self.quotes = {}

    def get(self, symbol: str, d: date) -> float:
        q = self.quotes.get(symbol) or {}
        if q.get("price") and q.get("date") == d.isoformat():
            return float(q["price"])
        if symbol not in self.bars:
            self.bars[symbol] = provider.get_kline(symbol, "daily", "none", live=False)[0]
        bars = self.bars[symbol]
        known = bars.filter(pl.col("date") <= d)
        covered = not bars.is_empty() and bars["date"].max() >= d       # 日线已经更新到那天之后，中间缺的就是停牌
        if known.is_empty() or not (covered or q.get("suspended") or (self.now.date() - d).days > GIVE_UP_DAYS):
            raise provider.DataUnavailable(f"{symbol} 在 {d} 的收盘价还没更新")
        return float(known["close"][-1])


def daily_close(now: datetime | None = None) -> dict:
    """收盘结算：撤销当天没成交的委托，记录每个交易日收盘时的净值。

    电脑睡眠或服务没开时，这个任务会晚跑甚至隔几天才跑。所以每次都检查缺了哪几天，用那天收盘时的现金、持仓和收盘价补上：
    日期和价格始终对应，不会把今天的盘中价记到昨天头上。收盘价还取不到的日子先不写，留到下次再补。"""
    now = now or now_cn()
    cal, _ = provider.get_calendar()
    db = get_db()
    with _lock:
        expired = expire_orders(now)
        acct = ensure_account()
        days = _unsettled_days(acct, now, cal)
        shares = {h["symbol"]: h["shares"] for h in holdings()}
        trades = db.query_dicts("SELECT symbol, side, shares, amount, commission+stamp_tax+transfer_fee AS fee, traded_at FROM paper_trade "
                                "WHERE account_id=? ORDER BY traded_at, id", [DEFAULT_ACCOUNT]) if days else []
    states = {d: _state_at_close(d, acct["cash"], shares, trades) for d in days}
    prices = _ClosePrices(sorted({s for _, pos in states.values() for s in pos}), now)
    done, errors = [], []
    for d, (cash, pos) in states.items():
        try:
            mv = sum(n * prices.get(s, d) for s, n in pos.items())
        except provider.DataUnavailable as e:
            errors.append(str(e))
            continue
        done.append([DEFAULT_ACCOUNT, d, cash + mv, cash, mv])
    with _lock:
        if ensure_account()["created_at"] == acct["created_at"]:      # 查价格期间用户可能刚好重置了账户
            for row in done:
                db.execute("INSERT OR REPLACE INTO paper_equity VALUES (?,?,?,?,?)", row)
        last = db.execute("SELECT date, equity FROM paper_equity WHERE account_id=? ORDER BY date DESC LIMIT 1", [DEFAULT_ACCOUNT])
    return {"expired": expired, "date": str(last[0][0]) if last else None, "equity": last[0][1] if last else None,
            "days": [str(r[1]) for r in done], "errors": errors}


def summary() -> dict:
    acct = ensure_account()
    db = get_db()
    hs, mv, meta = _valuation()
    equity = acct["cash"] + mv
    trades = db.query_dicts("SELECT * FROM paper_trade WHERE account_id=? ORDER BY traded_at DESC LIMIT 200", [DEFAULT_ACCOUNT])
    sells = db.query_dicts("SELECT realized_pnl FROM paper_trade WHERE account_id=? AND side='sell'", [DEFAULT_ACCOUNT])
    wins = [t for t in sells if t["realized_pnl"] > 0]
    fees = db.execute("SELECT coalesce(sum(commission+stamp_tax+transfer_fee),0), coalesce(sum(realized_pnl),0) FROM paper_trade WHERE account_id=?", [DEFAULT_ACCOUNT])[0]
    curve = db.query_dicts("SELECT date, equity FROM paper_equity WHERE account_id=? ORDER BY date", [DEFAULT_ACCOUNT])
    pts = [c["equity"] for c in curve] + [equity]
    peak, mdd = 0.0, 0.0
    for v in pts:
        peak = max(peak, v)
        mdd = max(mdd, 1 - v / peak if peak else 0)
    orders = db.query_dicts("SELECT * FROM paper_order WHERE account_id=? ORDER BY id DESC LIMIT 100", [DEFAULT_ACCOUNT])
    return {
        "account": acct, "equity": equity, "market_value": mv, "cash": acct["cash"],
        "total_return": equity / acct["initial_cash"] - 1, "realized_pnl": fees[1], "total_fees": fees[0],
        "win_rate": len(wins) / len(sells) if sells else None, "closed_trades": len(sells), "max_drawdown": mdd,
        "holdings": hs, "orders": [_with_label(o) for o in orders], "trades": trades,
        "curve": [{"date": str(c["date"]), "equity": c["equity"]} for c in curve],
        "quote_meta": meta,
        "rules": __doc__.split("撮合规则：")[1].strip(),
    }
