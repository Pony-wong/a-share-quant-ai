"""模拟交易（虚拟资金，仅修改本地数据库，不连接任何券商）。

撮合规则：
- 交易时段内：市价单按实时报价 ± 滑点立即成交；限价单在价格满足时成交；
- 非交易时段下的委托为“预埋单”，在下一个交易日开盘后撮合；
- 委托当日有效：生效交易日收盘仍未成交的委托自动作废（与交易所规则一致）；
- 涨停价不能买入、跌停价不能卖出（排队无法成交），停牌、报价过期（超过 10 分钟未更新）不成交；
- T+1：当日买入的股份（批次 buy_date = 今天）不能卖出；
- 买入：主板/创业板 100 股整数倍；科创板 200 股起、北交所 100 股起，均以 1 股递增；
- 卖出：同上，余额不足最小申报数量的零股须一次性卖出；
- 费用：佣金（最低 5 元）+ 过户费 + 卖出印花税；
- 每笔成交在一个数据库事务内完成，并在事务内复核委托仍为“待成交”，杜绝重复成交；
- 尚未处理：分红送转不会自动调整模拟持仓（免费数据源无法实时获取除权事件）。
"""
from __future__ import annotations

import threading
from datetime import date, datetime, timedelta

from ..config import SETTINGS
from ..data import provider
from ..data.cache import now_cn
from ..db import get_db
from ..quant.rules import lot_size, slipped_price, trade_fees, valid_buy_qty, valid_sell_qty

DEFAULT_ACCOUNT = 1
QUOTE_MAX_AGE = timedelta(minutes=10)
_lock = threading.Lock()   # 进程内串行化所有模拟交易写操作（API 线程与后台撮合线程）


def ensure_account(initial_cash: float = 1_000_000.0) -> dict:
    db = get_db()
    rows = db.query_dicts("SELECT * FROM paper_account WHERE id = ?", [DEFAULT_ACCOUNT])
    if not rows:
        db.execute("INSERT INTO paper_account (id, name, initial_cash, cash) VALUES (?, ?, ?, ?)",
                   [DEFAULT_ACCOUNT, "默认模拟账户", initial_cash, initial_cash])
        rows = db.query_dicts("SELECT * FROM paper_account WHERE id = ?", [DEFAULT_ACCOUNT])
    return rows[0]


def reset_account(initial_cash: float) -> dict:
    with _lock:
        db = get_db()
        with db.transaction() as tx:
            for t in ("paper_lot", "paper_order", "paper_trade", "paper_equity"):
                tx.execute(f"DELETE FROM {t} WHERE account_id = ?", [DEFAULT_ACCOUNT])
            tx.execute("DELETE FROM paper_account WHERE id = ?", [DEFAULT_ACCOUNT])
        return ensure_account(initial_cash)


def holdings(today: date | None = None) -> list[dict]:
    today = today or now_cn().date()
    return get_db().query_dicts(
        "SELECT symbol, any_value(name) AS name, sum(shares) AS shares, sum(shares*cost_price)/sum(shares) AS cost_price, "
        "sum(CASE WHEN buy_date < ? THEN shares ELSE 0 END) AS sellable FROM paper_lot WHERE account_id = ? AND shares > 1e-9 "
        "GROUP BY symbol ORDER BY symbol", [today, DEFAULT_ACCOUNT])


def _quote_problem(q: dict | None, now: datetime) -> str | None:
    if not q or not q.get("price"):
        return "无报价"
    if q.get("suspended"):
        return "停牌"
    if q.get("date") != now.date().isoformat():
        return f"报价日期 {q.get('date')} 不是今天，暂不撮合"
    try:
        qt = datetime.fromisoformat(q["time"])
        if now - qt > QUOTE_MAX_AGE:
            return f"报价超过 {int(QUOTE_MAX_AGE.total_seconds() // 60)} 分钟未更新（{qt:%H:%M:%S}），暂不撮合"
    except (TypeError, ValueError, KeyError):
        return "报价时间无法解析"
    return None


def _fill(order_id: int, q: dict | None, now: datetime) -> tuple[bool, str]:
    """尝试撮合一笔委托（事务内完成）。返回 (是否成交, 原因)。调用方须持有 _lock。"""
    today = now.date()
    problem = _quote_problem(q, now)
    if problem:
        return False, problem
    price = q["price"]
    db = get_db()
    with db.transaction() as tx:
        rows = tx.query_dicts("SELECT * FROM paper_order WHERE id=? AND status='pending'", [order_id])
        if not rows:
            return False, "委托已不是待成交状态"
        order = rows[0]
        sym, side, qty = order["symbol"], order["side"], float(order["shares"])
        if side == "buy" and q.get("limit_up") and price >= q["limit_up"] - 1e-6:
            return False, f"已涨停({q['limit_up']})，买单排队无法成交"
        if side == "sell" and q.get("limit_down") and price <= q["limit_down"] + 1e-6:
            return False, f"已跌停({q['limit_down']})，卖单排队无法成交"
        if order["order_type"] == "limit":
            lp = order["limit_price"]
            if (side == "buy" and price > lp) or (side == "sell" and price < lp):
                return False, f"现价 {price} 未达到限价 {lp}"
        exec_px = slipped_price(price, side, SETTINGS.fee.slippage_bps)
        if order["order_type"] == "limit":
            exec_px = min(exec_px, order["limit_price"]) if side == "buy" else max(exec_px, order["limit_price"])
        if q.get("limit_up"):
            exec_px = min(exec_px, q["limit_up"])
        if q.get("limit_down"):
            exec_px = max(exec_px, q["limit_down"])
        exec_px = round(exec_px, 2)
        amount = exec_px * qty
        fees = trade_fees(amount, side, today, code=sym, shares=qty)
        acct = tx.query_dicts("SELECT * FROM paper_account WHERE id=?", [DEFAULT_ACCOUNT])[0]
        realized = 0.0
        if side == "buy":
            if amount + fees.total > acct["cash"] + 1e-9:
                return False, f"可用资金不足（需 {amount + fees.total:,.2f}，可用 {acct['cash']:,.2f}）"
            tx.execute("UPDATE paper_account SET cash = cash - ? WHERE id = ?", [amount + fees.total, DEFAULT_ACCOUNT])
            tx.execute("INSERT INTO paper_lot (account_id, symbol, name, shares, cost_price, buy_date) VALUES (?,?,?,?,?,?)",
                       [DEFAULT_ACCOUNT, sym, q.get("name"), qty, (amount + fees.total) / qty, today])
        else:
            lots = tx.query_dicts("SELECT id, shares, cost_price, buy_date FROM paper_lot WHERE account_id=? AND symbol=? AND shares>1e-9 "
                                  "ORDER BY buy_date, id", [DEFAULT_ACCOUNT, sym])
            holding = sum(l["shares"] for l in lots)
            sellable = [l for l in lots if l["buy_date"] < today]
            avail = sum(l["shares"] for l in sellable)
            if avail + 1e-9 < qty:
                return False, f"可卖数量不足（T+1 可卖 {avail:.0f} 股）"
            if not valid_sell_qty(qty, holding, sym):
                return False, f"卖出数量不合规：须为整手（最少 {lot_size(sym)} 股），零股须一次性全部卖出"
            remain, cost = qty, 0.0
            for l in sellable:  # 先进先出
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
                   [f"成交价 {exec_px}（含滑点 {SETTINGS.fee.slippage_bps}bp）", now, order_id])
    return True, "成交"


def _active_date(now: datetime) -> date:
    """委托的生效交易日：交易日收盘前下的单当天生效，否则顺延到下一交易日。"""
    cal, _ = provider.get_calendar()
    d = now.date()
    if cal.is_trading_day(d) and now.time() <= datetime.strptime("15:00", "%H:%M").time():
        return d
    return cal.next_trading_day(d)


def place_order(symbol: str, side: str, shares: float, order_type: str = "market", limit_price: float | None = None) -> dict:
    ensure_account()
    sym = provider.normalize_symbol(symbol)
    if side not in ("buy", "sell"):
        raise ValueError("side 必须是 buy 或 sell")
    if order_type not in ("market", "limit"):
        raise ValueError("order_type 必须是 market 或 limit")
    if shares <= 0:
        raise ValueError("数量必须为正")
    if side == "buy" and not valid_buy_qty(shares, sym):
        raise ValueError(f"买入数量不合规：{'科创板 200 股起、北交所 100 股起，以 1 股递增' if lot_size(sym) == 200 or sym.startswith(('4', '8', '920')) else '必须是 100 股的整数倍'}")
    if order_type == "limit" and (not limit_price or limit_price <= 0):
        raise ValueError("限价单需要填写正的限价")
    q, _ = provider.get_quotes([sym])
    quote = q.get(sym)
    if not quote:
        raise ValueError(f"找不到 {sym} 的报价，请确认代码")
    with _lock:
        db = get_db()
        now = now_cn()
        oid = db.execute(
            "INSERT INTO paper_order (account_id, symbol, name, side, shares, order_type, limit_price, status, reason, updated_at, active_date) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?) RETURNING id",
            [DEFAULT_ACCOUNT, sym, quote.get("name"), side, shares, order_type, limit_price, "pending", "", now, _active_date(now)])[0][0]
        cal, _ = provider.get_calendar()
        if not cal.is_trading_time(now):
            db.execute("UPDATE paper_order SET reason=? WHERE id=?",
                       [f"当前{cal.session_state(now)}，为预埋单，将在 {_active_date(now)} 交易时段按实时价撮合（当日有效）", oid])
        else:
            ok, reason = _fill(oid, quote, now)
            if not ok:
                _mark_unfilled(oid, reason, now)
    return get_db().query_dicts("SELECT * FROM paper_order WHERE id = ?", [oid])[0]


def _mark_unfilled(oid: int, reason: str, now: datetime) -> None:
    # 资金/持仓不足、数量不合规属于无效委托，直接拒绝；涨跌停、限价未到、报价问题则继续挂单
    status = "rejected" if ("不足" in reason or "不合规" in reason) else "pending"
    get_db().execute("UPDATE paper_order SET status=?, reason=?, updated_at=? WHERE id=? AND status='pending'",
                     [status, reason, now, oid])


def expire_orders(now: datetime | None = None) -> int:
    """作废生效日已过（或生效日已收盘）仍未成交的委托。"""
    now = now or now_cn()
    cal, _ = provider.get_calendar()
    closed_today = cal.is_trading_day(now.date()) and now.time() > datetime.strptime("15:00", "%H:%M").time()
    cutoff = now.date()
    rows = get_db().execute(
        "UPDATE paper_order SET status='expired', reason='当日有效委托，收盘未成交已自动撤销', updated_at=? "
        "WHERE account_id=? AND status='pending' AND active_date IS NOT NULL AND "
        "(active_date < ? OR (active_date = ? AND ?)) RETURNING id",
        [now, DEFAULT_ACCOUNT, cutoff, cutoff, closed_today])
    return len(rows)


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
            ok, reason = _fill(o["id"], q.get(o["symbol"]), now)
            if ok:
                n += 1
            else:
                _mark_unfilled(o["id"], reason, now)
        return n


def cancel_order(order_id: int) -> bool:
    with _lock:
        rows = get_db().execute("UPDATE paper_order SET status='cancelled', reason='用户撤单', updated_at=? WHERE id=? AND status='pending' RETURNING id",
                                [now_cn(), order_id])
    return bool(rows)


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


def daily_close(now: datetime | None = None) -> dict:
    """收盘后任务：作废当日未成交委托，并按收盘价记录当日净值（只在交易日记录）。"""
    now = now or now_cn()
    cal, _ = provider.get_calendar()
    with _lock:
        expired = expire_orders(now)
        d = cal.last_complete_bar_date(now) if not (cal.is_trading_day(now.date()) and now.time() >= datetime.strptime("15:00", "%H:%M").time()) else now.date()
        acct = ensure_account()
        hs, mv, _ = _valuation()
        equity = acct["cash"] + mv
        get_db().execute("INSERT OR REPLACE INTO paper_equity VALUES (?,?,?,?,?)", [DEFAULT_ACCOUNT, d, equity, acct["cash"], mv])
    return {"expired": expired, "date": str(d), "equity": equity}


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
        "holdings": hs, "orders": orders, "trades": trades, "curve": [{"date": str(c["date"]), "equity": c["equity"]} for c in curve],
        "quote_meta": meta,
        "rules": __doc__.split("撮合规则：")[1].strip(),
    }
