"""测试夹具。

单元测试使用“合成价格序列”来验证算法的数学性质（因果性、T+1、涨跌停、费用……），
这些合成数据只存在于测试中，绝不会出现在平台界面上冒充真实行情。
联网集成测试默认跳过，设置环境变量 ASQ_NETWORK_TESTS=1 后运行。
"""
import os
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import polars as pl
import pytest

_tmp = tempfile.mkdtemp(prefix="asq-test-")
os.environ["ASQ_DATA_DIR"] = _tmp          # 备份等文件也写到临时目录，绝不碰真实的 data/
os.environ["ASQ_DB_PATH"] = str(Path(_tmp) / "test.duckdb")
os.environ["ASQ_DISABLE_MONITOR"] = "1"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def trading_days(n: int, start: date = date(2020, 1, 2)) -> list[date]:
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def synthetic_bars(n: int = 800, seed: int = 0, drift: float = 0.0003, vol: float = 0.02, start_price: float = 10.0) -> pl.DataFrame:
    """几何随机游走 + 合理的 OHLC 关系。仅用于测试算法性质。"""
    rng = np.random.default_rng(seed)
    r = rng.normal(drift, vol, n)
    close = start_price * np.exp(np.cumsum(r))
    open_ = close * np.exp(rng.normal(0, vol / 3, n))
    high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, vol / 3, n)))
    low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, vol / 3, n)))
    vol_ = rng.integers(1_000_000, 5_000_000, n).astype(float)
    return pl.DataFrame({
        "date": trading_days(n), "open": np.round(open_, 2), "high": np.round(high, 2), "low": np.round(low, 2),
        "close": np.round(close, 2), "volume": vol_, "amount": vol_ * close, "turnover": rng.uniform(0.5, 3, n),
    })


def with_adjust(df: pl.DataFrame, factor: float = 1.0) -> pl.DataFrame:
    return df.with_columns(
        (pl.col("close") * factor).alias("hfq_close"), (pl.col("open") * factor).alias("hfq_open"),
        (pl.col("high") * factor).alias("hfq_high"), (pl.col("low") * factor).alias("hfq_low"),
        pl.lit(factor).alias("adj_factor"),
    )


@pytest.fixture
def bars():
    return synthetic_bars()


@pytest.fixture
def daily_bars():
    return with_adjust(synthetic_bars())
