"""机器学习走势概率预测。

问题定义：给定 t 日收盘时已知的信息，预测“T+1 开盘买入、持有到第 t+h 日收盘”的收益是否 > 0。

防泄漏措施：
1. 特征只用 ≤ t 的数据（滚动/指数平滑），并在测试中验证截断不变性；
2. 标签跨越 (t, t+h]，相邻样本标签重叠 → 训练集末尾 h 天被 purge（剔除），再空 embargo 天；
3. 扩展窗口滚动前进（walk-forward）：每折只用过去训练、在紧接着的未来一段测试；绝不随机打乱切分；
4. 标准化（StandardScaler）放在 Pipeline 里，只在训练折上 fit；
5. 特征重要性也在“训练段末尾已 purge”的模型上、用其后的样本外数据计算。

评估：
- 跨折拼接的样本外（OOS）预测上计算 Accuracy / Precision / Recall / F1 / ROC-AUC / Brier / LogLoss / 校准曲线；
- 与三个基线在完全相同的样本上比较：随机预测、历史平均概率（训练集上涨比例）、简单动量（20 日收益为正）；
- AUC 的分块 bootstrap 95% 置信区间：区间包含 0.5 → 没有可靠预测力；
- 最终概率由分块 bootstrap 训练的模型集成给出（均值 + 5%/95% 分位）。
"""
from __future__ import annotations

import math
import time

import numpy as np
import polars as pl
from sklearn.ensemble import HistGradientBoostingClassifier, RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (accuracy_score, brier_score_loss, f1_score, log_loss, precision_score, recall_score,
                             roc_auc_score)
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from .indicators import add_all
from .metrics import clean

FEATURES = {
    "ret_1": "当日收益率", "ret_5": "5 日收益率", "ret_20": "20 日收益率", "ret_60": "60 日收益率",
    "vol_20": "20 日波动率", "rsi14": "RSI14/100", "macd_n": "MACD 柱/价格", "kdj_j": "KDJ-J/100",
    "boll_pctb": "布林 %b", "dist_ma20": "收盘/MA20−1", "dist_ma60": "收盘/MA60−1", "vol_ratio": "log(量/20日均量)",
    "atr_pct": "ATR/价格", "dd_60": "距 60 日高点回撤", "turnover_z": "换手率相对一年均值",
    "mkt_ret_5": "沪深300 5 日收益", "mkt_ret_20": "沪深300 20 日收益",
}

MODELS = {
    "logistic": "逻辑回归（L2 正则）",
    "random_forest": "随机森林",
    "gbdt": "梯度提升树（scikit-learn HistGBDT）",
    "lightgbm": "LightGBM",
    "xgboost": "XGBoost",
}
BASELINES = {"random": "随机预测", "climatology": "历史平均概率", "momentum": "简单动量（20 日收益>0）"}


def available_models() -> dict[str, str]:
    out = {}
    for k, v in MODELS.items():
        try:
            _model(k, 0)
            out[k] = v
        except (ImportError, OSError, ValueError):   # 缺 libomp：LightGBM 抛 OSError，XGBoost 抛 XGBoostError（ValueError 子类）
            pass
    return out


def build_features(bars: pl.DataFrame, bench: pl.DataFrame | None = None, horizon: int = 5) -> pl.DataFrame:
    """bars：后复权价格（列 date/open/high/low/close/volume/amount/turnover）。"""
    df = add_all(bars.sort("date"))
    c = pl.col("close")
    df = df.with_columns(
        (c / c.shift(1)).log().alias("ret_1"), (c / c.shift(5)).log().alias("ret_5"),
        (c / c.shift(20)).log().alias("ret_20"), (c / c.shift(60)).log().alias("ret_60"),
        (c / c.shift(1)).log().rolling_std(20).alias("vol_20"),
        (pl.col("rsi14") / 100).alias("rsi14_n"), (pl.col("macd") / c).alias("macd_n"), (pl.col("kdj_j") / 100).alias("kdj_j_n"),
        (c / pl.col("ma20") - 1).alias("dist_ma20"), (c / pl.col("ma60") - 1).alias("dist_ma60"),
        (pl.col("volume") / pl.col("vol_ma20")).log().alias("vol_ratio"),
        (c / c.rolling_max(60) - 1).alias("dd_60"),
        (pl.col("turnover") / pl.col("turnover").rolling_mean(250, min_samples=60) - 1).alias("turnover_z"),
        # 标签：T+1 开盘买入，持有至 t+h 收盘
        (c.shift(-horizon) / pl.col("open").shift(-1) - 1).alias("fwd_ret"),
    ).drop("rsi14", "kdj_j").rename({"rsi14_n": "rsi14", "kdj_j_n": "kdj_j"})
    if bench is not None and not bench.is_empty():
        b = bench.select("date", pl.col("close").alias("bc")).sort("date").with_columns(
            (pl.col("bc") / pl.col("bc").shift(5)).log().alias("mkt_ret_5"),
            (pl.col("bc") / pl.col("bc").shift(20)).log().alias("mkt_ret_20"))
        df = df.join(b.select("date", "mkt_ret_5", "mkt_ret_20"), on="date", how="left")
    else:
        df = df.with_columns(pl.lit(0.0).alias("mkt_ret_5"), pl.lit(0.0).alias("mkt_ret_20"))
    return df


def _model(kind: str, seed: int = 0):
    if kind == "logistic":
        # 正则强度 α = 1/C = 10（较强的 L2 正则，抑制噪声数据上的过拟合）；兼容新旧版 scikit-learn
        import inspect
        kw = {"alpha": 10.0} if "alpha" in inspect.signature(LogisticRegression).parameters else {"C": 0.1}
        return make_pipeline(StandardScaler(), LogisticRegression(max_iter=500, **kw))
    if kind == "random_forest":
        return RandomForestClassifier(n_estimators=200, max_depth=4, min_samples_leaf=50, max_features="sqrt",
                                      n_jobs=1, random_state=seed)
    if kind == "gbdt":
        return HistGradientBoostingClassifier(max_depth=3, learning_rate=0.05, max_iter=150, l2_regularization=1.0,
                                              min_samples_leaf=40, random_state=seed)
    if kind == "lightgbm":
        import lightgbm as lgb
        return lgb.LGBMClassifier(n_estimators=150, learning_rate=0.05, num_leaves=7, max_depth=3, min_child_samples=40,
                                  reg_lambda=1.0, subsample=0.8, subsample_freq=1, colsample_bytree=0.8,
                                  random_state=seed, n_jobs=1, verbose=-1)
    if kind == "xgboost":
        import xgboost as xgb
        return xgb.XGBClassifier(n_estimators=150, learning_rate=0.05, max_depth=3, min_child_weight=20, reg_lambda=1.0,
                                 subsample=0.8, colsample_bytree=0.8, random_state=seed, n_jobs=1, eval_metric="logloss")
    raise ValueError(f"未知模型：{kind}")


def _block_bootstrap_idx(n: int, block: int, rng: np.random.Generator) -> np.ndarray:
    starts = rng.integers(0, max(n - block, 1), size=math.ceil(n / block))
    return np.concatenate([np.arange(s, min(s + block, n)) for s in starts])[:n]


def _auc_ci(y: np.ndarray, p: np.ndarray, rng: np.random.Generator, B: int = 300) -> list[float | None]:
    """分块 bootstrap（块长 20 日，保留时间相关性）的 AUC 95% 置信区间。"""
    vals = []
    n = len(y)
    for _ in range(B):
        idx = _block_bootstrap_idx(n, 20, rng)
        if len(np.unique(y[idx])) < 2:
            continue
        vals.append(roc_auc_score(y[idx], p[idx]))
    return [float(np.percentile(vals, 2.5)), float(np.percentile(vals, 97.5))] if vals else [None, None]


def _metrics(y: np.ndarray, p: np.ndarray, rng: np.random.Generator | None = None, base_rate: float | None = None) -> dict:
    yhat = (p > 0.5).astype(int)
    out = {
        "n": int(len(y)), "up_rate": float(y.mean()),
        "accuracy": float(accuracy_score(y, yhat)),
        "precision": float(precision_score(y, yhat, zero_division=0)),
        "recall": float(recall_score(y, yhat, zero_division=0)),
        "f1": float(f1_score(y, yhat, zero_division=0)),
        "auc": float(roc_auc_score(y, p)) if len(np.unique(y)) > 1 and len(np.unique(p)) > 1 else 0.5,
        "brier": float(brier_score_loss(y, p)),
        "log_loss": float(log_loss(y, np.clip(p, 1e-6, 1 - 1e-6), labels=[0, 1])),
        "predicted_up_share": float(yhat.mean()),
    }
    if rng is not None:
        out["auc_ci95"] = _auc_ci(y, p, rng) if len(np.unique(p)) > 1 else [0.5, 0.5]
    if base_rate is not None:
        clim = brier_score_loss(y, np.full_like(p, base_rate, dtype=float))
        out["brier_skill"] = float(1 - out["brier"] / clim) if clim > 0 else None
    return out


def _calibration(y: np.ndarray, p: np.ndarray) -> list[dict]:
    bins = np.linspace(0, 1, 11)
    out = []
    for i in range(10):
        msk = (p >= bins[i]) & (p < bins[i + 1]) if i < 9 else (p >= bins[i]) & (p <= 1)
        if msk.sum() >= 10:
            out.append({"bin": f"{bins[i]:.1f}-{bins[i+1]:.1f}", "predicted": float(p[msk].mean()), "actual": float(y[msk].mean()), "n": int(msk.sum())})
    return out


def _prepare(bars: pl.DataFrame, bench: pl.DataFrame | None, horizon: int):
    df = build_features(bars, bench, horizon)
    feats = list(FEATURES)
    df = df.drop_nulls(feats).filter(pl.all_horizontal([pl.col(f).is_finite() for f in feats]))
    labeled = df.filter(pl.col("fwd_ret").is_not_null())
    return df, labeled, feats


def _folds(n: int, folds: int, min_train: int, horizon: int, embargo: int) -> list[tuple[int, int, int]]:
    test_len = (n - min_train) // folds
    out = []
    for k in range(folds):
        s = min_train + k * test_len
        e = n if k == folds - 1 else s + test_len
        out.append((s - horizon - embargo, s, e))   # (训练截止[不含], 测试起点, 测试终点[不含])
    return out


def _walk_forward(X, y, mom, splits, kind: str, seed: int, rng) -> dict:
    """在给定折上训练一个模型，并同时给出三个基线的样本外预测（完全相同的样本）。"""
    preds = {kind: [], "random": [], "climatology": [], "momentum": []}
    ys, rows = [], []
    t0 = time.perf_counter()
    for k, (tr_end, s, e) in enumerate(splits):
        m = _model(kind, seed)
        m.fit(X[:tr_end], y[:tr_end])
        p = m.predict_proba(X[s:e])[:, 1]
        yt = y[s:e]
        base = float(y[:tr_end].mean())
        # 动量基线：训练集中“20 日收益为正/非正”两组各自的上涨比例，作为测试样本的概率
        pos = mom[:tr_end] > 0
        p_pos = float(y[:tr_end][pos].mean()) if pos.any() else base
        p_neg = float(y[:tr_end][~pos].mean()) if (~pos).any() else base
        preds[kind].append(p)
        preds["random"].append(rng.uniform(0, 1, len(yt)))
        preds["climatology"].append(np.full(len(yt), base))
        preds["momentum"].append(np.where(mom[s:e] > 0, p_pos, p_neg))
        ys.append(yt)
        rows.append({"fold": k + 1, "train_n": int(tr_end), "test_n": int(e - s),
                     "auc": float(roc_auc_score(yt, p)) if len(np.unique(yt)) > 1 else None,
                     "accuracy": float(accuracy_score(yt, p > 0.5)), "baseline_accuracy": float(max(yt.mean(), 1 - yt.mean())),
                     "brier": float(brier_score_loss(yt, p)), "brier_baseline": float(brier_score_loss(yt, np.full_like(p, base))),
                     "up_rate": float(yt.mean())})
    return {"preds": {k: np.concatenate(v) for k, v in preds.items()}, "y": np.concatenate(ys), "rows": rows,
            "seconds": time.perf_counter() - t0}


def predict(bars: pl.DataFrame, bench: pl.DataFrame | None = None, horizon: int = 5, model: str = "gbdt",
            folds: int = 6, min_train: int = 500, embargo: int = 5, n_ensemble: int = 25, seed: int = 42) -> dict:
    rng = np.random.default_rng(seed)
    df, labeled, feats = _prepare(bars, bench, horizon)
    if len(labeled) < min_train + folds * 40:
        return {"error": f"有效样本 {len(labeled)} 个，不足以进行滚动验证（至少需要 {min_train + folds * 40} 个）"}
    X = labeled.select(feats).to_numpy()
    y = (labeled["fwd_ret"].to_numpy() > 0).astype(int)
    mom = labeled["ret_20"].to_numpy()
    dates = labeled["date"].to_list()
    n = len(y)
    splits = _folds(n, folds, min_train, horizon, embargo)
    wf = _walk_forward(X, y, mom, splits, model, seed, rng)
    P, Y = wf["preds"][model], wf["y"]
    for row, (tr_end, s, e) in zip(wf["rows"], splits):
        row.update({"train_start": str(dates[0]), "train_end": str(dates[tr_end - 1]), "test_start": str(dates[s]), "test_end": str(dates[e - 1])})
    oos = _metrics(Y, P, rng, base_rate=float(np.mean([y[:t].mean() for t, _, _ in splits])))
    oos["baseline_accuracy"] = float(max(Y.mean(), 1 - Y.mean()))
    oos["brier_climatology"] = float(brier_score_loss(Y, wf["preds"]["climatology"]))
    oos["brier_skill"] = float(1 - oos["brier"] / oos["brier_climatology"]) if oos["brier_climatology"] > 0 else None
    baselines = {k: {"name": BASELINES[k], **_metrics(Y, wf["preds"][k])} for k in BASELINES}

    # 最终模型：分块 bootstrap 集成，给出概率分布（训练集为全部已知标签的样本，末尾留 embargo）
    last = df.tail(1)
    x_last = last.select(feats).to_numpy()
    train_end = n - embargo
    probs = []
    for b in range(n_ensemble):
        idx = _block_bootstrap_idx(train_end, 20, rng)
        if len(np.unique(y[idx])) < 2:
            continue
        m = _model(model, seed + b)
        m.fit(X[idx], y[idx])
        probs.append(float(m.predict_proba(x_last)[0, 1]))
    probs = np.array(probs)
    p_mean = float(probs.mean())
    near = np.abs(P - p_mean) < 0.05
    empirical = float(Y[near].mean()) if near.sum() >= 20 else None

    importance = _importance(model, X, y, feats, splits[-1], rng, seed)
    has_edge = oos["auc_ci95"][0] is not None and oos["auc_ci95"][0] > 0.5
    beats_baselines = has_edge and oos["brier"] < min(b["brier"] for b in baselines.values())
    verdict = (("样本外 AUC 的 95% 置信区间下限高于 0.5，且 Brier 分数优于所有基线：存在统计上可辨别但幅度有限的预测力。"
                if beats_baselines else
                "样本外 AUC 的 95% 置信区间下限高于 0.5，但概率质量（Brier）未全面优于基线：排序能力微弱，概率本身不可直接使用。")
               if has_edge else
               "样本外 AUC 的 95% 置信区间包含 0.5：模型没有可靠地优于随机猜测，请不要依据该概率做交易决策。")
    return clean({
        "as_of": str(last["date"][0]), "horizon": horizon, "model": model, "model_name": MODELS.get(model, model),
        "prediction": {"prob_up": p_mean, "p05": float(np.percentile(probs, 5)), "p95": float(np.percentile(probs, 95)),
                       "std": float(probs.std()), "ensemble_size": len(probs), "empirical_hit_rate": empirical,
                       "distribution": probs.round(4).tolist()},
        "oos": oos, "baselines": baselines,
        "folds": wf["rows"], "calibration": _calibration(Y, P), "importance": importance,
        "oos_series": {"dates": [str(d) for d in dates[splits[0][1]:][-250:]], "prob": P[-250:].round(4).tolist(), "actual": Y[-250:].tolist()},
        "has_edge": has_edge, "beats_baselines": beats_baselines, "verdict": verdict,
        "dataset": {"samples": int(n), "start": str(dates[0]), "end": str(dates[-1]), "features": len(feats),
                    "oos_samples": int(len(Y)), "oos_start": str(dates[splits[0][1]]), "oos_end": str(dates[-1]),
                    "label_overlap_note": f"相邻样本的 {horizon} 日标签重叠，有效独立样本约为 {int(len(Y) / max(horizon, 1))} 个"},
        "method": {"label": f"T+1 开盘买入持有至第 {horizon} 日收盘的收益 > 0", "cv": f"扩展窗口 walk-forward {folds} 折（不随机打乱）",
                   "purge": horizon, "embargo": embargo, "features": FEATURES},
        "disclaimer": "概率预测仅反映历史统计规律，市场结构会变化；任何预测都存在较大不确定性，不构成投资建议。",
    })


def compare_models(bars: pl.DataFrame, bench: pl.DataFrame | None = None, horizon: int = 5, folds: int = 6,
                   min_train: int = 500, embargo: int = 5, seed: int = 42, models: list[str] | None = None) -> dict:
    """在完全相同的 purged walk-forward 折上比较所有可用模型与三个基线。"""
    rng = np.random.default_rng(seed)
    _, labeled, feats = _prepare(bars, bench, horizon)
    if len(labeled) < min_train + folds * 40:
        return {"error": f"有效样本 {len(labeled)} 个，不足以进行滚动验证"}
    X = labeled.select(feats).to_numpy()
    y = (labeled["fwd_ret"].to_numpy() > 0).astype(int)
    mom = labeled["ret_20"].to_numpy()
    dates = labeled["date"].to_list()
    splits = _folds(len(y), folds, min_train, horizon, embargo)
    avail = available_models()
    rows, Y, base_preds = [], None, None
    base_rate = float(np.mean([y[:t].mean() for t, _, _ in splits]))
    for k in (models or list(avail)):
        if k not in avail:
            continue
        wf = _walk_forward(X, y, mom, splits, k, seed, np.random.default_rng(seed))
        Y, base_preds = wf["y"], wf["preds"]
        m = _metrics(Y, wf["preds"][k], rng, base_rate)
        m["has_edge"] = m["auc_ci95"][0] is not None and m["auc_ci95"][0] > 0.5
        rows.append({"model": k, "name": avail[k], "seconds": round(wf["seconds"], 2), **m,
                     "fold_auc": [r["auc"] for r in wf["rows"]]})
    baselines = [{"model": k, "name": BASELINES[k], **_metrics(Y, base_preds[k], rng, base_rate)} for k in BASELINES]
    n_edge = sum(r["has_edge"] for r in rows)
    return clean({
        "horizon": horizon, "models": rows, "baselines": baselines,
        "dataset": {"samples": len(y), "start": str(dates[0]), "end": str(dates[-1]), "oos_samples": int(len(Y)),
                    "oos_start": str(dates[splits[0][1]]), "oos_end": str(dates[-1]), "folds": folds, "purge": horizon, "embargo": embargo,
                    "features": FEATURES},
        "summary": (f"{len(rows)} 个模型中有 {n_edge} 个的 AUC 95% 区间下限高于 0.5。"
                    + ("注意：同时比较多个模型时，挑出“最好的一个”本身就有多重比较偏差。" if rows else "")),
    })


def _importance(model: str, X, y, feats, split: tuple[int, int, int], rng, seed) -> list[dict]:
    """置换重要性：在最后一折的训练段（已 purge）上训练，在其测试段上打乱单个特征看 AUC 下降多少。"""
    tr_end, s, e = split
    m = _model(model, seed)
    m.fit(X[:tr_end], y[:tr_end])
    Xt, yt = X[s:e], y[s:e]
    if len(np.unique(yt)) < 2:
        return []
    base = roc_auc_score(yt, m.predict_proba(Xt)[:, 1])
    out = []
    for j, f in enumerate(feats):
        drops = []
        for _ in range(5):
            Xp = Xt.copy()
            Xp[:, j] = rng.permutation(Xp[:, j])
            drops.append(base - roc_auc_score(yt, m.predict_proba(Xp)[:, 1]))
        out.append({"feature": f, "label": FEATURES[f], "importance": float(np.mean(drops))})
    return sorted(out, key=lambda x: -x["importance"])
