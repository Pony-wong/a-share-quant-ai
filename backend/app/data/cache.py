"""DuckDB 缓存：DataFrame 以 Parquet 字节存入 blob_cache，K 线存入专用表。"""
from __future__ import annotations

import io
from datetime import datetime, timedelta

import polars as pl

from ..config import CN_TZ
from ..db import get_db


def now_cn() -> datetime:
    return datetime.now(CN_TZ)


def put_frame(key: str, df: pl.DataFrame, source: str, at: datetime | None = None) -> None:
    """at：数据的抓取时刻。抓取耗时较长的行情应传【开始】抓取的时刻（数据不早于它），
    否则 14:59 开始、15:00 结束的快照会被误当成收盘行情。"""
    buf = io.BytesIO()
    df.write_parquet(buf)
    get_db().execute(
        "INSERT OR REPLACE INTO blob_cache VALUES (?, ?, ?, ?)",
        [key, buf.getvalue(), source, at or now_cn()],
    )


def get_frame(key: str, max_age: timedelta | None = None) -> tuple[pl.DataFrame, str, datetime] | None:
    rows = get_db().execute("SELECT payload, source, fetched_at FROM blob_cache WHERE key = ?", [key])
    if not rows:
        return None
    payload, source, fetched_at = rows[0]
    fetched_at = fetched_at.astimezone(CN_TZ)
    if max_age is not None and now_cn() - fetched_at > max_age:
        return None
    return pl.read_parquet(io.BytesIO(payload)), source, fetched_at


def get_frame_any_age(key: str):
    return get_frame(key, None)


def log_fetch(key: str, source: str, rows: int) -> None:
    get_db().execute("INSERT OR REPLACE INTO fetch_log VALUES (?, ?, ?, ?)", [key, source, now_cn(), rows])


def fetch_info(key: str) -> tuple[str, datetime] | None:
    rows = get_db().execute("SELECT source, fetched_at FROM fetch_log WHERE key = ?", [key])
    if not rows:
        return None
    return rows[0][0], rows[0][1].astimezone(CN_TZ)


KLINE_COLS = ["date", "open", "high", "low", "close", "volume", "amount", "turnover"]


def upsert_kline(symbol: str, adjust: str, df: pl.DataFrame, replace_all: bool = False) -> None:
    if df.is_empty():
        return
    db = get_db()
    data = df.unique("date", keep="last").sort("date").select(KLINE_COLS).with_columns(
        pl.lit(symbol).alias("symbol"), pl.lit("daily").alias("period"), pl.lit(adjust).alias("adjust")
    ).select(["symbol", "period", "adjust", *KLINE_COLS])
    # 删除 + 插入放在同一事务中：任何一步失败都回滚，不会出现“旧数据已删、新数据未写入”的情况
    with db.transaction() as tx:
        if replace_all:
            tx.execute("DELETE FROM kline WHERE symbol=? AND period='daily' AND adjust=?", [symbol, adjust])
        else:
            tx.execute("DELETE FROM kline WHERE symbol=? AND period='daily' AND adjust=? AND date >= ?",
                       [symbol, adjust, data["date"].min()])
        tx.cur.register("_kline_new", data.to_arrow())
        tx.execute("INSERT INTO kline SELECT * FROM _kline_new")
        tx.cur.unregister("_kline_new")


def read_kline(symbol: str, adjust: str) -> pl.DataFrame:
    return get_db().query_pl(
        "SELECT date, open, high, low, close, volume, amount, turnover FROM kline "
        "WHERE symbol=? AND period='daily' AND adjust=? ORDER BY date",
        [symbol, adjust],
    )


def is_fresh(fetched_at: datetime, ttl: timedelta) -> bool:
    return now_cn() - fetched_at <= ttl


def ago(seconds: float) -> timedelta:
    return timedelta(seconds=seconds)


def purge_blobs(max_age: timedelta = timedelta(days=30)) -> int:
    """删除超过 max_age 未更新的缓存条目（K 线表不受影响），防止缓存无限增长。"""
    rows = get_db().execute("DELETE FROM blob_cache WHERE fetched_at < ? RETURNING key", [now_cn() - max_age])
    return len(rows)
