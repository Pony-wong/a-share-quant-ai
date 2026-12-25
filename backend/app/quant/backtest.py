"""事件驱动日频回测引擎（支持单股与多股组合）。

时间线（每个交易日 t）：
  1. 除权除息：持仓股数 × 复权因子_t / 复权因子_{t−1}（相当于分红再投资）
  2. 以 t 日开盘价执行 t−1 日收盘后生成的目标仓位（信号 → 次日开盘成交，杜绝未来函数）
     - 停牌（无成交）不能交易；开盘即涨停不能买；开盘即跌停不能卖
     - T+1：当日买入的股份当日不能卖出
     - 买入按 100 股整手，费用含佣金(最低 5 元)、过户费、卖出印花税；成交价含滑点
  3. 以 t 日收盘价估值

策略函数只接收指标 DataFrame，返回与之等长的目标仓位序列：
  值 ∈ [0,1] 表示目标持仓占总资产比例；NaN 表示“当日不调整”。
所有内置策略都只用因果指标（滚动窗口/指数平滑），测试中验证了“截断未来数据不改变过去信号”。
"""
from __future__ import annotations

import bisect
import itertools
import math
from dataclasses import dataclass, field
from datetime import date
from typing import Callable

import numpy as np
import polars as pl

from ..config import SETTINGS
from . import metrics as M
from .indicators import add_all
from .rules import ipo_no_limit, limit_pct, limit_prices, round_lot, round_price, round_sell_lot, slipped_price, trade_fees
from .signals import RULES, evaluate_rules


# ---------------------------------------------------------------------------
# 策略库
# ---------------------------------------------------------------------------
def _state_machine(enter: np.ndarray, exit_: np.ndarray) -> np.ndarray:
    """入场条件触发后持有，直到出场条件触发。"""
    pos = np.zeros(len(enter))
    holding = False
    for i in range(len(enter)):
        if not holding and enter[i]:
            holding = True
        elif holding and exit_[i]:
            holding = False
        pos[i] = 1.0 if holding else 0.0
    return pos


def strat_buy_hold(df: pl.DataFrame, p: dict) -> np.ndarray:
    return np.ones(len(df))


def strat_ma_cross(df: pl.DataFrame, p: dict) -> np.ndarray:
    f, s = int(p.get("fast", 5)), int(p.get("slow", 20))
    x = df.select(pl.col("close").rolling_mean(f).alias("f"), pl.col("close").rolling_mean(s).alias("s"))
    w = (x["f"] > x["s"]).fill_null(False).to_numpy().astype(float)
    return w


def strat_macd(df: pl.DataFrame, p: dict) -> np.ndarray:
    fast, slow, sig = int(p.get("fast", 12)), int(p.get("slow", 26)), int(p.get("signal", 9))
    dif = df.select((pl.col("close").ewm_mean(span=fast, adjust=False) - pl.col("close").ewm_mean(span=slow, adjust=False)).alias("d"))["d"]
    dea = dif.ewm_mean(span=sig, adjust=False)
    w = (dif > dea).to_numpy().astype(float)
    w[: slow] = 0
    return w


def strat_rsi(df: pl.DataFrame, p: dict) -> np.ndarray:
    lo, hi, n = float(p.get("low", 30)), float(p.get("high", 70)), int(p.get("n", 14))
    from .indicators import add_rsi
    rsi = add_rsi(df.select("date", "close"), (n,))[f"rsi{n}"].to_numpy().astype(float)
    rsi = np.nan_to_num(rsi, nan=50.0)
    return _state_machine(rsi < lo, rsi > hi)


def strat_boll(df: pl.DataFrame, p: dict) -> np.ndarray:
    n, k = int(p.get("n", 20)), float(p.get("k", 2.0))
    x = df.select(pl.col("close"), pl.col("close").rolling_mean(n).alias("m"), pl.col("close").rolling_std(n, ddof=0).alias("sd"))
    c, m, sd = (x[c].to_numpy().astype(float) for c in ("close", "m", "sd"))
    enter = np.nan_to_num(c < m - k * sd, nan=False)
    exit_ = np.nan_to_num(c > m, nan=False)
    return _state_machine(enter.astype(bool), exit_.astype(bool))


def strat_breakout(df: pl.DataFrame, p: dict) -> np.ndarray:
    """唐奇安通道突破（海龟法则简化版）：突破 N 日最高买入，跌破 M 日最低卖出。"""
    n, m = int(p.get("entry", 20)), int(p.get("exit", 10))
    x = df.select(pl.col("close"), pl.col("high").shift(1).rolling_max(n).alias("hh"), pl.col("low").shift(1).rolling_min(m).alias("ll"))
    c, hh, ll = (x[k].to_numpy().astype(float) for k in ("close", "hh", "ll"))
    return _state_machine(np.nan_to_num(c > hh, nan=False).astype(bool), np.nan_to_num(c < ll, nan=False).astype(bool))


def strat_composite(df: pl.DataFrame, p: dict) -> np.ndarray:
    """综合信号策略：信号得分 ≥ 阈值买入，≤ −阈值 或 ATR 止损卖出。"""
    th = float(p.get("threshold", 1.5))
    ind = evaluate_rules(add_all(df.select("date", "open", "high", "low", "close", "volume", "amount")))
    score = np.zeros(len(ind))
    for r in RULES:
        if r.kind in ("buy", "sell", "trend"):
            score += r.weight * ind[f"sig_{r.id}"].to_numpy().astype(float)
    stop = ind["sig_atr_stop"].to_numpy().astype(bool)
    return _state_machine(score >= th, (score <= -th) | stop)


@dataclass
class StrategySpec:
    id: str
    name: str
    fn: Callable[[pl.DataFrame, dict], np.ndarray]
    defaults: dict
    grid: dict
    description: str


STRATEGIES: dict[str, StrategySpec] = {s.id: s for s in [
    StrategySpec("buy_hold", "买入持有", strat_buy_hold, {}, {}, "第一天买入一直持有，作为最朴素的对照组。"),
    StrategySpec("ma_cross", "双均线", strat_ma_cross, {"fast": 5, "slow": 20},
                 {"fast": [5, 10, 20], "slow": [30, 60, 120]}, "快线在慢线上方时满仓，否则空仓。"),
    StrategySpec("macd", "MACD 趋势", strat_macd, {"fast": 12, "slow": 26, "signal": 9},
                 {"fast": [8, 12], "slow": [26, 40], "signal": [9, 15]}, "DIF 在 DEA 上方时满仓。"),
    StrategySpec("rsi", "RSI 均值回归", strat_rsi, {"n": 14, "low": 30, "high": 70},
                 {"n": [6, 14], "low": [20, 30], "high": [60, 70, 80]}, "RSI 低于下限买入，高于上限卖出。"),
    StrategySpec("boll", "布林带回归", strat_boll, {"n": 20, "k": 2.0},
                 {"n": [20, 40], "k": [1.5, 2.0, 2.5]}, "跌破下轨买入，回到中轨卖出。"),
    StrategySpec("breakout", "通道突破", strat_breakout, {"entry": 20, "exit": 10},
                 {"entry": [20, 55], "exit": [10, 20]}, "突破 N 日新高买入，跌破 M 日新低卖出。"),
    StrategySpec("composite", "综合信号", strat_composite, {"threshold": 1.5},
                 {"threshold": [1.0, 1.5, 2.0]}, "使用信号系统的综合得分与 ATR 止损。"),
]}


# ---------------------------------------------------------------------------
# 引擎
# ---------------------------------------------------------------------------
@dataclass
class BacktestConfig:
    initial_cash: float = 1_000_000.0
    commission_rate: float = SETTINGS.fee.commission_rate
    min_commission: float = SETTINGS.fee.min_commission
    slippage_bps: float = SETTINGS.fee.slippage_bps
    max_weight: float = 0.98          # 预留现金支付费用
    rebalance_tolerance: float = 0.05  # 目标与实际仓位差小于 5% 时不调仓，避免无谓交易
    is_st: dict = field(default_factory=dict)
    listing: dict = field(default_factory=dict)   # code -> (上市日期, 全历史交易日列表)，用于新股无涨跌幅期


@dataclass
class Panel:
    """对齐到统一交易日历的面板数据。缺失（停牌/未上市/已退市）为 NaN。"""
    dates: list
    codes: list[str]
    open: np.ndarray       # [T, N] 不复权
    close: np.ndarray
    volume: np.ndarray
    adj: np.ndarray        # 后复权因子
    names: dict


def build_panel(bars: dict[str, pl.DataFrame], calendar_dates: list | None = None, names: dict | None = None) -> Panel:
    codes = list(bars)
    if calendar_dates is None:
        ds = set()
        for df in bars.values():
            ds.update(df["date"].to_list())
        calendar_dates = sorted(ds)
    idx = pl.DataFrame({"date": calendar_dates})
    T, N = len(calendar_dates), len(codes)
    arrs = {k: np.full((T, N), np.nan) for k in ("open", "close", "volume", "adj")}
    for j, c in enumerate(codes):
        df = idx.join(bars[c].select("date", "open", "close", "volume", "adj_factor"), on="date", how="left")
        arrs["open"][:, j] = df["open"].to_numpy().astype(float)
        arrs["close"][:, j] = df["close"].to_numpy().astype(float)
        arrs["volume"][:, j] = df["volume"].to_numpy().astype(float)
        arrs["adj"][:, j] = df["adj_factor"].to_numpy().astype(float)
    return Panel(calendar_dates, codes, arrs["open"], arrs["close"], arrs["volume"], arrs["adj"], names or {})


def run_engine(panel: Panel, targets: np.ndarray, cfg: BacktestConfig) -> dict:
    """targets[t, j]：t 日收盘后决定的、j 股票的目标权重（NaN=不调整）。"""
    from ..config import FeeConfig
    fee = FeeConfig(commission_rate=cfg.commission_rate, min_commission=cfg.min_commission)
    T, N = panel.close.shape
    cash = cfg.initial_cash
    shares = np.zeros(N)
    last_px = np.full(N, np.nan)
    last_adj = np.full(N, np.nan)
    bought_on = [None] * N
    equity = np.zeros(T)
    positions = np.zeros((T, N))
    trades: list[dict] = []
    events: list[dict] = []
    round_trips: list[dict] = []
    open_cost = np.zeros(N)
    open_date: list = [None] * N

    for t in range(T):
        d = panel.dates[t]
        dd = d if isinstance(d, date) else date.fromisoformat(str(d))
        # 1) 除权除息
        for j in range(N):
            a = panel.adj[t, j]
            if not np.isnan(a) and not np.isnan(last_adj[j]) and shares[j] > 0 and a != last_adj[j]:
                shares[j] *= a / last_adj[j]
        # 2) 执行订单
        if t > 0:
            tgt = targets[t - 1]
            opx = panel.open[t]
            est_equity = cash + np.nansum(shares * np.where(np.isnan(opx), last_px, opx))
            order_list = []
            for j in range(N):
                w = tgt[j]
                if np.isnan(w):
                    continue
                w = min(max(w, 0.0), cfg.max_weight)
                px = opx[j]
                tradable = not (np.isnan(px) or np.isnan(panel.volume[t, j]) or panel.volume[t, j] <= 0)
                cur_val = shares[j] * (px if tradable else (last_px[j] if not np.isnan(last_px[j]) else 0))
                diff = w * est_equity - cur_val
                if abs(diff) < cfg.rebalance_tolerance * est_equity and not (w == 0 and shares[j] > 0):
                    continue
                if not tradable:
                    if abs(diff) > 0:
                        events.append({"date": str(d), "symbol": panel.codes[j], "event": "停牌，订单未成交"})
                    continue
                order_list.append((j, diff, w))
            order_list.sort(key=lambda x: x[1])  # 先卖后买，释放资金
            for j, diff, w in order_list:
                code = panel.codes[j]
                px = opx[j]
                # 除权参考价：前收盘 × 因子_{t−1}/因子_t
                prev_close = panel.close[t - 1, j]
                lst = cfg.listing.get(code)
                ipo_free = False
                if lst:
                    ipo_free = ipo_no_limit(code, lst[0], dd, bisect.bisect_left(lst[1], dd))
                if ipo_free:
                    up, dn = math.inf, -math.inf
                elif not np.isnan(prev_close) and not np.isnan(panel.adj[t - 1, j]):
                    # 交易所公布的除权参考价本身精确到分，先取整再算涨跌停
                    ref = round_price(prev_close * panel.adj[t - 1, j] / panel.adj[t, j])
                    up, dn = limit_prices(ref, limit_pct(code, dd, cfg.is_st.get(code, False)), code)
                else:
                    up, dn = math.inf, -math.inf  # 新股/复牌首日等无法计算时不限制
                if diff < 0:  # 卖出
                    if px <= dn + 1e-6:
                        events.append({"date": str(d), "symbol": code, "event": f"开盘跌停({px:.2f})，无法卖出"})
                        continue
                    if bought_on[j] == d:
                        events.append({"date": str(d), "symbol": code, "event": "T+1 限制，当日买入不可卖出"})
                        continue
                    sp = slipped_price(px, "sell", cfg.slippage_bps)
                    qty = shares[j] if w == 0 else round_sell_lot(-diff / sp, shares[j], code)
                    if qty <= 0:
                        continue
                    amt = qty * sp
                    f = trade_fees(amt, "sell", dd, fee, code, qty)
                    cash += amt - f.total
                    shares[j] -= qty
                    open_cost[j] -= 0  # 成本在平仓时结算
                    trades.append({"date": str(d), "symbol": code, "side": "卖出", "price": round(sp, 3), "shares": round(qty, 2),
                                   "amount": round(amt, 2), "fees": round(f.total, 2), "stamp_tax": f.stamp_tax})
                    if open_date[j] is not None:
                        open_cost[j] -= amt - f.total
                        if shares[j] < 1e-6:
                            shares[j] = 0
                            pnl = -open_cost[j]
                            days = panel.dates.index(d) - panel.dates.index(open_date[j])
                            round_trips.append({"symbol": code, "entry": str(open_date[j]), "exit": str(d), "pnl": pnl, "days": days})
                            open_cost[j], open_date[j] = 0.0, None
                else:  # 买入
                    if px >= up - 1e-6:
                        events.append({"date": str(d), "symbol": code, "event": f"开盘涨停({px:.2f})，无法买入"})
                        continue
                    bp = slipped_price(px, "buy", cfg.slippage_bps)
                    budget = min(diff, cash - max(fee.min_commission, cash * 0.0004))
                    qty = round_lot(budget / (bp * (1 + fee.commission_rate + 0.00002)), code)
                    if qty <= 0:
                        continue
                    amt = qty * bp
                    f = trade_fees(amt, "buy", dd, fee, code, qty)
                    if amt + f.total > cash:
                        continue
                    cash -= amt + f.total
                    if shares[j] == 0:
                        open_date[j] = d
                    shares[j] += qty
                    open_cost[j] += amt + f.total
                    bought_on[j] = d
                    trades.append({"date": str(d), "symbol": code, "side": "买入", "price": round(bp, 3), "shares": qty,
                                   "amount": round(amt, 2), "fees": round(f.total, 2), "stamp_tax": 0.0})
        # 3) 收盘估值
        cpx = panel.close[t]
        for j in range(N):
            if not np.isnan(cpx[j]):
                last_px[j] = cpx[j]
            if not np.isnan(panel.adj[t, j]):
                last_adj[j] = panel.adj[t, j]
        mv = shares * np.nan_to_num(last_px)
        equity[t] = cash + mv.sum()
        positions[t] = mv / equity[t] if equity[t] > 0 else 0

    # 未平仓按最后价格计入（标注为浮动盈亏，不计入胜率）
    open_positions = []
    for j in range(N):
        if shares[j] > 0 and open_date[j] is not None:
            open_positions.append({"symbol": panel.codes[j], "entry": str(open_date[j]), "shares": round(shares[j], 2),
                                   "unrealized_pnl": float(shares[j] * last_px[j] - open_cost[j])})
    return {"equity": equity, "positions": positions, "trades": trades, "events": events,
            "round_trips": round_trips, "open_positions": open_positions, "cash": cash}


# ---------------------------------------------------------------------------
# 高层接口
# ---------------------------------------------------------------------------
def _bench_equity(dates: list, bench: pl.DataFrame | None) -> np.ndarray | None:
    if bench is None or bench.is_empty():
        return None
    s = pl.DataFrame({"date": dates}).join(bench.select("date", "close"), on="date", how="left")["close"]
    s = s.fill_null(strategy="forward").fill_null(strategy="backward").to_numpy().astype(float)
    return s / s[0]


def listing_info(bars: pl.DataFrame) -> tuple[date, list] | None:
    """若数据起点晚于历史数据起始日（2005 年初），视为该股的上市日期（新浪等数据源从上市首日开始提供）。"""
    ds = bars["date"].to_list()
    if not ds or ds[0] <= date(2005, 1, 10):
        return None
    return ds[0], ds


def strategy_targets(bars: pl.DataFrame, strategy: str, params: dict) -> np.ndarray:
    spec = STRATEGIES[strategy]
    p = {**spec.defaults, **(params or {})}
    # 策略用后复权价格计算指标（价格连续、不含未来信息）
    hdf = bars.select("date", pl.col("hfq_open").alias("open"), pl.col("hfq_high").alias("high"),
                      pl.col("hfq_low").alias("low"), pl.col("hfq_close").alias("close"), "volume", "amount")
    return spec.fn(hdf, p).astype(float)


def backtest_single(bars: pl.DataFrame, code: str, strategy: str, params: dict | None = None,
                    start: date | None = None, end: date | None = None, bench: pl.DataFrame | None = None,
                    cfg: BacktestConfig | None = None, name: str = "") -> dict:
    """单只股票策略回测。指标在全历史上计算（保证预热期充足），交易只在 [start, end] 内发生。"""
    cfg = cfg or BacktestConfig()
    bars = bars.sort("date")
    w = strategy_targets(bars, strategy, params or {})
    mask = np.ones(len(bars), dtype=bool)
    ds = bars["date"].to_list()
    if start:
        mask &= np.array([d >= start for d in ds])
    if end:
        mask &= np.array([d <= end for d in ds])
    sub = bars.filter(pl.Series(mask))
    w = w[mask]
    cfg.is_st = {code: "ST" in name}
    li = listing_info(bars)
    if li:
        cfg.listing = {code: li}
    panel = build_panel({code: sub}, names={code: name})
    res = run_engine(panel, w.reshape(-1, 1), cfg)
    return _finalize(res, panel, bench, cfg, extra={"strategy": strategy, "params": {**STRATEGIES[strategy].defaults, **(params or {})}})


def _finalize(res: dict, panel: Panel, bench: pl.DataFrame | None, cfg: BacktestConfig, extra: dict) -> dict:
    eq = res["equity"]
    be = _bench_equity(panel.dates, bench)
    perf = M.performance(eq, panel.dates, be, res["trades"], res["round_trips"])
    perf["blocked_orders"] = len(res["events"])
    dd = M.drawdown_series(eq)
    return M.clean({
        **extra,
        "metrics": perf,
        "curve": {"dates": [str(d) for d in panel.dates], "equity": (eq / cfg.initial_cash).tolist(),
                  "benchmark": be.tolist() if be is not None else None, "drawdown": dd.tolist(),
                  "exposure": res["positions"].sum(axis=1).tolist()},
        "trades": res["trades"][-500:], "events": res["events"][-300:], "round_trips": res["round_trips"],
        "open_positions": res["open_positions"],
        "assumptions": {
            "execution": "信号于 T 日收盘产生，T+1 日开盘价成交", "slippage_bps": cfg.slippage_bps,
            "commission": f"{cfg.commission_rate*1e4:.1f}‱，最低 {cfg.min_commission} 元",
            "stamp_tax": "按成交日历史税率：2008-09-19 起仅卖出 0.1%，2023-08-28 起 0.05%；更早双边（2007-05-30~2008-04-23 为 0.3%）",
            "transfer_fee": "2022-04-29 起 0.001%；2015-08-01 起 0.002%；更早仅沪市按股数收取",
            "lot": "主板/创业板 100 股整数倍；科创板 200 股起、北交所 100 股起，以 1 股递增；零股一次性卖出",
            "limit": "开盘涨停不买、开盘跌停不卖；停牌不交易；T+1；注册制新股上市前 5 日不设涨跌幅",
            "dividends": "按后复权因子调整持股数，相当于分红【税前】全额再投资；未扣红利税（持有不足 1 年会略为高估）",
            "st": "ST 状态按当前名称判断并应用于全部历史（免费数据源无历史 ST 记录）",
            "benchmark": (extra.get("benchmark_note") or ""),
        },
    })


def param_scan(bars: pl.DataFrame, code: str, strategy: str, bench: pl.DataFrame | None = None,
               start: date | None = None, end: date | None = None, cfg: BacktestConfig | None = None, name: str = "") -> dict:
    """参数网格扫描 + 紧缩夏普比率(DSR)，量化“挑最优参数”带来的过拟合风险。
    每组参数都用同一套交易成本完整回测；DSR 使用所有尝试的（日频）夏普的离散程度估计“运气上限”。"""
    spec = STRATEGIES[strategy]
    keys = list(spec.grid)
    combos = [dict(zip(keys, v)) for v in itertools.product(*[spec.grid[k] for k in keys])] or [{}]
    base = cfg or BacktestConfig()
    results = []
    for p in combos:
        c = BacktestConfig(initial_cash=base.initial_cash, commission_rate=base.commission_rate,
                           min_commission=base.min_commission, slippage_bps=base.slippage_bps)
        r = backtest_single(bars, code, strategy, p, start, end, bench, c, name)
        results.append({"params": p, "sharpe": r["metrics"]["sharpe"], "total_return": r["metrics"]["total_return"],
                        "max_drawdown": r["metrics"]["max_drawdown"], "_eq": r["curve"]["equity"]})
    best = max(results, key=lambda x: -1e9 if x["sharpe"] is None else x["sharpe"])
    r_best = M.returns_from_equity(np.array(best["_eq"]))
    trial_srs = [(x["sharpe"] if x["sharpe"] is not None else float("nan")) / math.sqrt(SETTINGS.trading_days_per_year) for x in results]
    dsr = M.deflated_sharpe(r_best, trial_srs)
    for x in results:
        x.pop("_eq")
    return M.clean({"strategy": strategy, "results": results, "best": best, "deflated": dsr,
                    "interpretation": ("DSR ≥ 0.95：在考虑多重测试后最优参数仍较显著；"
                                       "DSR < 0.5：最优结果很可能只是从众多参数中“挑”出来的运气（过拟合）。")})


def walk_forward(bars: pl.DataFrame, code: str, strategy: str, bench: pl.DataFrame | None = None,
                 folds: int = 5, min_train_days: int = 500, name: str = "", cfg: BacktestConfig | None = None) -> dict:
    """滚动前进（Walk-Forward）验证：每一折只用此前数据选参数，在下一段样本外数据上检验。

    口径一致性：样本内与样本外夏普都来自同一个含交易成本的回测引擎——
    先对每组参数在全历史上运行引擎（策略信号是因果的，所以 t 日的收益只依赖 ≤t 的数据），
    训练期用 [预热结束, 折起点) 的收益选参，测试期把各折选中的参数拼接后再完整回测一次。"""
    spec = STRATEGIES[strategy]
    bars = bars.sort("date")
    n = len(bars)
    if n < min_train_days + folds * 60:
        return {"error": f"历史数据不足（{n} 天），至少需要 {min_train_days + folds * 60} 天"}
    base = cfg or BacktestConfig()
    mk = lambda: BacktestConfig(initial_cash=base.initial_cash, commission_rate=base.commission_rate,  # noqa: E731
                                min_commission=base.min_commission, slippage_bps=base.slippage_bps,
                                is_st={code: "ST" in name}, listing=({code: listing_info(bars)} if listing_info(bars) else {}))
    keys = list(spec.grid)
    combos = [dict(zip(keys, v)) for v in itertools.product(*[spec.grid[k] for k in keys])] or [{}]
    full_panel = build_panel({code: bars})
    warm = 130   # 指标预热期，不计入训练夏普
    cand = []
    for p in combos:
        w = strategy_targets(bars, strategy, p)
        res = run_engine(full_panel, w.reshape(-1, 1), mk())
        r = np.concatenate([[0.0], M.returns_from_equity(res["equity"])])   # r[t]：第 t 日的含成本收益
        cand.append((p, w, r))
    test_len = (n - min_train_days) // folds
    stitched = np.full(n, np.nan)
    fold_info = []
    for k in range(folds):
        s = min_train_days + k * test_len
        e = n if k == folds - 1 else s + test_len
        train_sr = [M.sharpe(r[warm:s]) for _, _, r in cand]
        bi = int(np.nanargmax(train_sr))
        p, w, _ = cand[bi]
        stitched[s:e] = w[s:e]
        fold_info.append({"fold": k + 1, "train_start": str(bars["date"][warm]), "train_end": str(bars["date"][s - 1]),
                          "test_start": str(bars["date"][s]), "test_end": str(bars["date"][e - 1]), "params": p,
                          "train_sharpe": train_sr[bi], "_s": s, "_e": e})
    # 测试期：从第一折起点开始，按各折选中的参数（因果信号）连续回测
    stitched[min_train_days - 1] = stitched[min_train_days]   # 第一折首日的仓位由前一日收盘信号决定
    sub = bars[min_train_days - 1:]
    w = stitched[min_train_days - 1:]
    panel = build_panel({code: sub})
    c = mk()
    res = run_engine(panel, w.reshape(-1, 1), c)
    out = _finalize(res, panel, bench, c, extra={"strategy": strategy, "mode": "walk_forward"})
    r_oos = np.concatenate([[0.0], M.returns_from_equity(res["equity"])])
    off = min_train_days - 1
    # 逐折测试夏普：在同一条含成本的样本外净值曲线上按折切片
    for f in fold_info:
        f["test_sharpe"] = M.sharpe(r_oos[f.pop("_s") - off: f.pop("_e") - off])
    is_sr = float(np.nanmean([f["train_sharpe"] for f in fold_info]))
    oos_sr = out["metrics"]["sharpe"]
    out["folds"] = M.clean(fold_info)
    out["degradation"] = M.clean({"in_sample_sharpe": is_sr, "out_of_sample_sharpe": oos_sr,
                                  "ratio": (oos_sr / is_sr) if is_sr and oos_sr is not None and is_sr > 0 else None,
                                  "note": "样本内、样本外均为含佣金/印花税/过户费/滑点的引擎回测夏普，口径一致"})
    return out


# ---------------------------------------------------------------------------
# 多股票轮动（横截面动量）
# ---------------------------------------------------------------------------
def rotation_targets(panel: Panel, lookback: int = 120, skip: int = 20, top_n: int = 5, rebalance_every: int = 20,
                     max_total: float = 0.95) -> np.ndarray:
    """每 rebalance_every 个交易日，按过去 lookback 日（跳过最近 skip 日）的复权动量选前 top_n 等权持有。"""
    T, N = panel.close.shape
    adj_close = panel.close * panel.adj
    targets = np.full((T, N), np.nan)
    for t in range(lookback + skip, T, rebalance_every):
        past = adj_close[t - skip]
        base = adj_close[t - lookback - skip]
        mom = past / base - 1
        valid = ~np.isnan(mom) & ~np.isnan(adj_close[t])  # 当日必须有行情（停牌/退市不选）
        w = np.zeros(N)
        if valid.sum() > 0:
            order = np.argsort(-np.where(valid, mom, -np.inf))[: min(top_n, int(valid.sum()))]
            w[order] = max_total / len(order)
        targets[t] = w
    return targets


def backtest_rotation(bars: dict[str, pl.DataFrame], bench: pl.DataFrame | None, start: date | None = None,
                      lookback: int = 120, skip: int = 20, top_n: int = 5, rebalance_every: int = 20,
                      universe_note: str = "") -> dict:
    cal = bench["date"].to_list() if bench is not None else None
    panel = build_panel(bars, cal)
    tg = rotation_targets(panel, lookback, skip, top_n, rebalance_every)
    if start:
        k = next((i for i, d in enumerate(panel.dates) if d >= start), 0)
        panel = Panel(panel.dates[k:], panel.codes, panel.open[k:], panel.close[k:], panel.volume[k:], panel.adj[k:], panel.names)
        tg = tg[k:]
    cfg = BacktestConfig(rebalance_tolerance=0.01,
                         listing={c: li for c, b in bars.items() if (li := listing_info(b))})
    res = run_engine(panel, tg, cfg)
    out = _finalize(res, panel, bench, cfg, extra={"strategy": "rotation",
                                                   "params": {"lookback": lookback, "skip": skip, "top_n": top_n, "rebalance_every": rebalance_every}})
    out["universe_note"] = universe_note
    return out
