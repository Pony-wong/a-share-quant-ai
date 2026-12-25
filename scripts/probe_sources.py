"""真实连接测试：逐一调用平台用到的所有免费数据源，记录耗时、行数、数据最新日期与跨源一致性。

用法（项目根目录）：
    .env/bin/python scripts/probe_sources.py            # 结果写入 docs/data_source_probe.json
    .env/bin/python scripts/probe_sources.py --quick    # 跳过最慢的全市场财务接口
    .env/bin/python scripts/probe_sources.py --only 热搜  # 只试名称里带“热搜”的接口，结果只显示，不写文件

不读写平台数据库（使用临时库），不会影响正在运行的服务。每个接口单独限时，超时记为失败。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import warnings
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FTimeout
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.environ["ASQ_DB_PATH"] = str(Path(tempfile.mkdtemp()) / "probe.duckdb")
sys.path.insert(0, str(ROOT / "backend"))
warnings.filterwarnings("ignore")

import akshare as ak  # noqa: E402
import numpy as np  # noqa: E402

from app.data import provider as P  # noqa: E402

QUICK = "--quick" in sys.argv
ONLY = sys.argv[sys.argv.index("--only") + 1] if "--only" in sys.argv[:-1] else ""
TODAY = datetime.now(P.CN_TZ).date()
pool = ThreadPoolExecutor(max_workers=1)


def latest_date(obj):
    try:
        import pandas as pd
        if isinstance(obj, pd.DataFrame):
            for c in ("date", "日期", "trade_date", "公告时间", "最新公告日期"):
                if c in obj.columns and len(obj):
                    return str(pd.to_datetime(obj[c].astype(str).str.slice(0, 10), errors="coerce").max().date())
        if hasattr(obj, "columns") and "date" in obj.columns and len(obj):
            return str(obj["date"].max())
    except Exception:  # noqa: BLE001
        pass
    return None


def probe(name, source, fn, timeout=90, check=None):
    if ONLY not in name:
        return None
    t = time.time()
    rec = {"name": name, "source": source}
    try:
        res = pool.submit(fn).result(timeout=timeout)
        rec["seconds"] = round(time.time() - t, 2)
        rec["rows"] = len(res) if hasattr(res, "__len__") else None
        rec["latest"] = latest_date(res)
        rec["ok"] = bool(rec["rows"])
        if check:
            rec["check"] = check(res)
    except FTimeout:
        rec.update(ok=False, seconds=timeout, error=f"超时（>{timeout}s）")
    except Exception as e:  # noqa: BLE001
        rec.update(ok=False, seconds=round(time.time() - t, 2), error=f"{type(e).__name__}: {str(e)[:160]}")
    print(f"{'✓' if rec['ok'] else '✗'} {name:28s} {rec['seconds']:>6}s rows={rec.get('rows')} latest={rec.get('latest')} {rec.get('error', '')} {rec.get('check', '')}", flush=True)
    return rec


S = "20240101"
E = TODAY.strftime("%Y%m%d")
results = []
store = {}


def keep(key, fn):
    def run():
        store[key] = fn()
        return store[key]
    return run


def spot_with_list():
    """逐页取全市场，顺便把股票名单存进临时库，下面的批量报价要用。"""
    now = P.cache.now_cn()
    df = P._spot_tx().unique("symbol")
    P._save_universe(df.with_columns(P.pl.lit(str(P.get_calendar()[0].quote_date(now))).alias("quote_date")), "腾讯财经", now)
    return df


def sina_pair():
    raw, hfq = P.GUARDS["sina"].call(P._sina_pair, "600519", _js=False)
    return hfq if len(raw) == len(hfq) else []


def baidu_hot():
    """最近几天里第一份真实的热搜榜。没有数据的日期，百度会返回一份假榜单，P.baidu_hot 会识别出来。"""
    now = P.cache.now_cn()
    tries = [(now.date(), h) for h in range(now.hour, max(now.hour - 3, -1), -1)] + [(now.date() - timedelta(days=i), 23) for i in range(1, 4)]
    return next((rows for d, h in tries if (rows := P.baidu_hot(d, h))), [])


results += [
    probe("交易日历", "新浪财经", lambda: ak.calendar_trade_date_hist_sina()),
    probe("日线-不复权 600519", "新浪财经", keep("sina_raw", lambda: P._fetch_daily_from("新浪财经", "600519", "", S, E))),
    probe("日线-后复权 600519", "新浪财经", keep("sina_hfq", lambda: P._fetch_daily_from("新浪财经", "600519", "hfq", S, E))),
    probe("日线-两种一起取 600519", "新浪财经", sina_pair),
    probe("日线-不复权 600519", "东方财富", keep("em_raw", lambda: P._fetch_daily_from("东方财富", "600519", "", S, E))),
    probe("日线-后复权 600519", "东方财富", keep("em_hfq", lambda: P._fetch_daily_from("东方财富", "600519", "hfq", S, E))),
    probe("日线-不复权 600519", "腾讯财经", keep("tx_raw", lambda: P._fetch_daily_from("腾讯财经", "600519", "", S, E))),
    probe("实时报价（5只）", "腾讯财经", lambda: P._tx_quotes(["sh600519", "sz000001", "sz300750", "sh688981", "bj920819"])),
    probe("全市场快照", "东方财富", P._spot_em, timeout=120),
    probe("全市场快照（逐页）", "腾讯财经", spot_with_list, timeout=150),
    probe("全市场快照（批量报价）", "腾讯财经", P._spot_batch, timeout=120),
    probe("全市场快照", "新浪财经", P._spot_sina, timeout=180),
    probe("沪深300 价格指数", "新浪财经", lambda: ak.index_zh_daily_sina(symbol="sh000300")),
    probe("沪深300 全收益指数", "中证指数公司", lambda: ak.index_hist_csindex(symbol="H00300", start_date=S, end_date=E)),
    probe("公告列表 600519", "巨潮资讯", lambda: ak.stock_zh_a_disclosure_report_cninfo(symbol="600519", market="沪深京", start_date="20260601", end_date=E)),
    probe("公司概况 600519", "巨潮资讯", lambda: ak.stock_profile_cninfo(symbol="600519")),
    probe("个股资金流 600519", "东方财富", lambda: ak.stock_fund_flow_individual_hist_em(symbol="600519", market="sh")),
    probe("涨停池（最近交易日）", "东方财富", lambda: ak.stock_zt_pool_em(date=(store.get("sina_raw")["date"].max() if store.get("sina_raw") is not None else TODAY).strftime("%Y%m%d"))),
    probe("人气榜", "东方财富", lambda: ak.stock_hot_rank_em()),
    probe("热搜榜", "百度股市通", baidu_hot),
    probe("行业一览", "同花顺", lambda: ak.stock_board_industry_summary_ths()),
    probe("行业资金流 5日", "同花顺", lambda: ak.stock_fund_flow_industry_ths(symbol="5日排行")),
    probe("财务摘要 600519", "新浪财经", lambda: ak.stock_financial_abstract(symbol="600519")),
    probe("财务指标 600519", "新浪财经", lambda: ak.stock_financial_analysis_indicator(symbol="600519", start_year="2024")),
    probe("上交所退市股票", "上交所", lambda: ak.stock_info_sh_delist()),
    probe("沪深300 成分股", "中证指数公司", lambda: ak.index_stock_cons_csindex(symbol="000300")),
]
if not QUICK:
    results += [
        probe("业绩报表（全市场）", "东方财富", lambda: ak.stock_yjbb_em(date="20260930"), timeout=240),
        probe("资产负债表（全市场）", "东方财富", lambda: ak.stock_zcfz_em(date="20260930"), timeout=240),
    ]

results = [r for r in results if r]
if ONLY:
    print(f"\n{sum(r['ok'] for r in results)}/{len(results)} 个接口可用（只试了名称里带“{ONLY}”的，没有写文件）")
    os._exit(0)

# 跨源一致性：同一只股票、同一天的不复权收盘价
cross = {}
import polars as pl  # noqa: E402
raw = {k: store[k] for k in ("sina_raw", "em_raw", "tx_raw") if k in store}
names = list(raw)
for i in range(len(names)):
    for k in names[i + 1:]:
        a, b = names[i], k
        j = raw[a].select("date", pl.col("close").alias("x")).join(raw[b].select("date", pl.col("close").alias("y")), on="date")
        d = np.abs(j["x"].to_numpy() - j["y"].to_numpy())
        cross[f"close_raw {a} vs {b}"] = {"days": len(j), "max_abs_diff": float(d.max()), "days_diff_gt_0.01": int((d > 0.011).sum()),
                                          "dates_only_in_" + a: len(raw[a]) - len(j), "dates_only_in_" + b: len(raw[b]) - len(j)}
if "sina_hfq" in store and "em_hfq" in store:
    j = store["sina_hfq"].select("date", pl.col("close").alias("a")).join(store["em_hfq"].select("date", pl.col("close").alias("b")), on="date")
    r = j["a"].to_numpy() / j["b"].to_numpy()
    cross["hfq_ratio_sina_over_em"] = {"days": len(j), "min": float(r.min()), "max": float(r.max()),
                                       "note": "不同数据源的后复权基准不同，比值恒定即可；比值漂移说明复权因子不一致"}
if "sina_raw" in store and "sina_hfq" in store:
    f = (store["sina_hfq"]["close"] / store["sina_raw"]["close"]).to_numpy()
    rel = np.abs(np.diff(f) / f[:-1])
    jumps = [str(d) for d, r in zip(store["sina_raw"]["date"].to_list()[1:], rel) if r > 1e-3]
    cross["sina_adj_factor_steps"] = {"jumps_gt_0.1pct": jumps, "max_daily_noise": float(np.sort(rel)[-len(jumps) - 1]) if len(rel) > len(jumps) else None,
                                      "note": "复权因子只应在除权除息日跳变；其余日的变化来自价格四舍五入（应 < 1e-5）"}
print("跨源一致性：", json.dumps(cross, ensure_ascii=False))

ok = sum(r["ok"] for r in results)
out = {"run_at": datetime.now(P.CN_TZ).isoformat(timespec="seconds"), "ok": ok, "total": len(results), "results": results, "cross_source": cross}
(ROOT / "docs" / "data_source_probe.json").write_text(json.dumps(out, ensure_ascii=False, indent=1, default=str))
print(f"\n{ok}/{len(results)} 个接口可用；结果已写入 docs/data_source_probe.json")
os._exit(0)
