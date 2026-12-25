"""多因子选股。

流程：
  1. 全市场快照 → 剔除 ST / 停牌 / 北交所（可选）/ 价格缺失
  2. 条件筛选（估值、市值、成交量、趋势……任意 field op value 组合）
  3. 因子打分：去极值（1%/99% 缩尾）→ 横截面 z-score → 按方向与权重加总
  4. （可选）对前 K 名拉取日 K，计算技术面条件（均线多头、RSI 区间、MACD 状态）二次筛选
"""
from __future__ import annotations

import numpy as np
import polars as pl

FACTOR_DEFS = {
    # id: (中文名, 分组, 默认方向 +1 越大越好 / −1 越小越好, 说明)
    "pe_ttm": ("市盈率", "估值", -1, "价格 / 每股收益；越低越便宜（剔除负值）。口径随数据源：东方财富为“动态市盈率”（最新报告期年化），腾讯/新浪为 TTM"),
    "pb": ("市净率", "估值", -1, "价格 / 每股净资产；越低越便宜"),
    "ep": ("盈利收益率 E/P", "估值", 1, "1/PE，可处理亏损股，越高越便宜"),
    "total_mv": ("总市值", "规模", -1, "A 股长期存在小市值效应，但近年波动大"),
    "chg_20d": ("20 日涨幅", "趋势", 1, "短期动量"),
    "chg_60d": ("60 日涨幅", "趋势", 1, "中期动量"),
    "chg_5d": ("5 日涨幅", "趋势", -1, "短期反转：A 股周度反转效应较明显"),
    "turnover_rate": ("换手率", "成交量", -1, "高换手往往意味着过度交易，后续收益偏低（换手率异象）"),
    "volume_ratio": ("量比", "成交量", 1, "今日成交量相对过去 5 日均量"),
    "amount": ("成交额", "成交量", 1, "流动性"),
    "main_net_inflow": ("主力净流入", "资金", 1, "大单净买入额（数据源口径，仅供参考）"),
    "pct_chg": ("今日涨跌幅", "趋势", 1, ""),
    # 基本面（最近一个已基本披露完毕的报告期；仅用于当前选股，不参与历史回测）
    "roe": ("ROE(%)", "基本面", 1, "净资产收益率（报告期累计，未年化；同一报告期内可横向比较）"),
    "roa": ("ROA(%)", "基本面", 1, "净利润 ÷ 平均总资产（年初与期末平均；报告期累计，未年化）"),
    "revenue_yoy": ("营收同比(%)", "基本面", 1, "营业总收入同比增长率"),
    "profit_yoy": ("净利润同比(%)", "基本面", 1, "归母净利润同比增长率"),
    "debt_ratio": ("资产负债率(%)", "基本面", -1, "总负债 ÷ 总资产（银行、券商天然较高，跨行业比较需谨慎）"),
    "ocf_ps": ("每股经营现金流", "基本面", 1, "经营活动现金流量净额 ÷ 总股本"),
    "ocf_to_eps": ("现金流/每股收益", "基本面", 1, "每股经营现金流 ÷ 每股收益，>1 表示利润有现金支撑"),
    "gross_margin": ("毛利率(%)", "基本面", 1, "销售毛利率"),
}
FUNDAMENTAL_FIELDS = ["roe", "roa", "revenue_yoy", "profit_yoy", "debt_ratio", "ocf_ps", "ocf_to_eps", "gross_margin"]

OPS = {">": lambda c, v: c > v, ">=": lambda c, v: c >= v, "<": lambda c, v: c < v, "<=": lambda c, v: c <= v,
       "between": lambda c, v: c.is_between(v[0], v[1])}

PRESETS = {
    "value": {"name": "低估值价值", "filters": [{"field": "pe_ttm", "op": "between", "value": [0, 20]}, {"field": "pb", "op": "between", "value": [0, 2]},
                                               {"field": "total_mv", "op": ">=", "value": 5e9}],
              "weights": {"ep": 1.0, "pb": 1.0, "turnover_rate": 0.5}},
    "momentum": {"name": "趋势动量", "filters": [{"field": "chg_60d", "op": ">", "value": 0}, {"field": "amount", "op": ">=", "value": 1e8}],
                 "weights": {"chg_60d": 1.0, "chg_20d": 0.5, "chg_5d": 0.3, "turnover_rate": 0.3}},
    "quality_small": {"name": "小盘低换手", "filters": [{"field": "pe_ttm", "op": "between", "value": [0, 40]}, {"field": "total_mv", "op": "between", "value": [3e9, 3e10]}],
                      "weights": {"total_mv": 1.0, "turnover_rate": 1.0, "ep": 0.5}},
    "quality_growth": {"name": "质量成长（基本面）", "filters": [{"field": "roe", "op": ">=", "value": 8}, {"field": "debt_ratio", "op": "<=", "value": 60},
                                                           {"field": "ocf_to_eps", "op": ">=", "value": 0.8}, {"field": "pe_ttm", "op": "between", "value": [0, 40]}],
                       "weights": {"roe": 1.0, "profit_yoy": 0.5, "revenue_yoy": 0.5, "ep": 0.5}},
    "active": {"name": "放量活跃", "filters": [{"field": "volume_ratio", "op": ">=", "value": 1.5}, {"field": "pct_chg", "op": "between", "value": [1, 7]}],
               "weights": {"volume_ratio": 1.0, "main_net_inflow": 1.0}},
}


def prepare(spot: pl.DataFrame, exclude_st: bool = True, exclude_bj: bool = False, main_board_only: bool = False) -> pl.DataFrame:
    """main_board_only：只保留沪深主板。创业板、科创板、北交所都要求 24 个月交易经验和资产门槛，新开户投资者无法买入。"""
    df = spot.filter(pl.col("price").is_not_null() & (pl.col("price") > 0) & (pl.col("volume").fill_null(0) > 0))
    if exclude_st:
        df = df.filter(~pl.col("name").str.contains("ST") & ~pl.col("name").str.contains("退"))
    if exclude_bj:
        df = df.filter(~pl.col("symbol").str.starts_with("8") & ~pl.col("symbol").str.starts_with("4") & ~pl.col("symbol").str.starts_with("920"))
    if main_board_only:
        from .rules import board_of
        df = df.filter(pl.col("symbol").map_elements(board_of, return_dtype=pl.String) == "主板")
    return df.with_columns(pl.when(pl.col("pe_ttm").is_not_null() & (pl.col("pe_ttm") != 0)).then(1 / pl.col("pe_ttm")).otherwise(None).alias("ep"))


def apply_filters(df: pl.DataFrame, filters: list[dict]) -> pl.DataFrame:
    for f in filters or []:
        field, op, v = f["field"], f["op"], f["value"]
        if field not in df.columns or op not in OPS:
            continue
        df = df.filter(OPS[op](pl.col(field), v).fill_null(False))
    return df


def zscore_winsor(s: pl.Expr, lo: float = 0.01, hi: float = 0.99) -> pl.Expr:
    """去极值后标准化：x' = clip(x, q1%, q99%)，z = (x' − mean) / std"""
    w = s.clip(s.quantile(lo), s.quantile(hi))
    return (w - w.mean()) / w.std()


def score(df: pl.DataFrame, weights: dict[str, float], directions: dict[str, int] | None = None) -> pl.DataFrame:
    directions = directions or {}
    parts = []
    for f, w in weights.items():
        if f not in df.columns or w == 0:
            continue
        d = directions.get(f, FACTOR_DEFS.get(f, ("", "", 1, ""))[2])
        col = pl.col(f)
        if f in ("pe_ttm", "pb"):
            col = pl.when(col > 0).then(col).otherwise(None)  # 负 PE/PB 无意义
        parts.append((zscore_winsor(col) * d * w).fill_null(-1.0 * abs(w)).alias(f"z_{f}"))  # 缺失按偏差处理
    if not parts:
        return df.with_columns(pl.lit(0.0).alias("score"))
    df = df.with_columns(parts)
    total_w = sum(abs(w) for f, w in weights.items() if f in df.columns) or 1
    return df.with_columns((pl.sum_horizontal([pl.col(f"z_{f}") for f in weights if f"z_{f}" in df.columns]) / total_w).alias("score")).sort("score", descending=True)


def technical_check(bars: pl.DataFrame, cond: dict) -> dict:
    """对单只股票做技术面条件检查，返回是否通过及取值。"""
    from .indicators import add_all
    df = add_all(bars)
    last = df.row(len(df) - 1, named=True)
    res = {"rsi14": last["rsi14"], "macd_above": (last["dif"] or 0) > (last["dea"] or 0),
           "ma_bull": all(last.get(k) is not None for k in ("ma5", "ma20", "ma60")) and last["close"] > last["ma20"] > last["ma60"],
           "above_ma20": last["ma20"] is not None and last["close"] > last["ma20"],
           "vol_20": float(np.nanstd(df["ret1"].tail(20).to_numpy()) * np.sqrt(252))}
    ok = True
    if cond.get("ma_bull") and not res["ma_bull"]:
        ok = False
    if cond.get("macd_above") and not res["macd_above"]:
        ok = False
    if cond.get("above_ma20") and not res["above_ma20"]:
        ok = False
    if cond.get("rsi_min") is not None and (res["rsi14"] is None or res["rsi14"] < cond["rsi_min"]):
        ok = False
    if cond.get("rsi_max") is not None and (res["rsi14"] is None or res["rsi14"] > cond["rsi_max"]):
        ok = False
    if cond.get("max_vol") is not None and res["vol_20"] > cond["max_vol"]:
        ok = False
    res["pass"] = ok
    return res
