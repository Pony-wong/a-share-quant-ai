"""DuckDB 连接与表结构。

DuckDB 是嵌入式列式数据库：单文件、免安装、对分析型查询（聚合/窗口函数）极快，
并且可以与 Polars/Arrow 零拷贝交换数据，非常适合个人量化研究。
"""
from __future__ import annotations

import threading
from contextlib import contextmanager
from pathlib import Path

import duckdb

from .config import DB_PATH

_SCHEMA = """
CREATE SEQUENCE IF NOT EXISTS seq_id START 1;

CREATE TABLE IF NOT EXISTS kline (
    symbol VARCHAR, period VARCHAR, adjust VARCHAR, date DATE,
    open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE,
    volume DOUBLE, amount DOUBLE, turnover DOUBLE,
    PRIMARY KEY (symbol, period, adjust, date)
);
CREATE TABLE IF NOT EXISTS fetch_log (
    key VARCHAR PRIMARY KEY, source VARCHAR, fetched_at TIMESTAMPTZ, rows INTEGER
);
CREATE TABLE IF NOT EXISTS blob_cache (
    key VARCHAR PRIMARY KEY, payload BLOB, source VARCHAR, fetched_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS watchlist (
    symbol VARCHAR PRIMARY KEY, name VARCHAR, note VARCHAR, added_at TIMESTAMPTZ DEFAULT now()
);
CREATE TABLE IF NOT EXISTS positions (
    id BIGINT PRIMARY KEY DEFAULT nextval('seq_id'),
    symbol VARCHAR, name VARCHAR, shares DOUBLE, cost DOUBLE, buy_date DATE, note VARCHAR
);

CREATE TABLE IF NOT EXISTS paper_account (
    id INTEGER PRIMARY KEY, name VARCHAR, initial_cash DOUBLE, cash DOUBLE,
    created_at TIMESTAMPTZ DEFAULT now()
);
CREATE TABLE IF NOT EXISTS paper_lot (            -- 按买入批次记录，用于 T+1 判断
    id BIGINT PRIMARY KEY DEFAULT nextval('seq_id'),
    account_id INTEGER, symbol VARCHAR, name VARCHAR, shares DOUBLE, cost_price DOUBLE, buy_date DATE
);
CREATE TABLE IF NOT EXISTS paper_order (
    id BIGINT PRIMARY KEY DEFAULT nextval('seq_id'),
    account_id INTEGER, symbol VARCHAR, name VARCHAR, side VARCHAR, shares DOUBLE,
    order_type VARCHAR, limit_price DOUBLE, status VARCHAR, reason VARCHAR,
    created_at TIMESTAMPTZ DEFAULT now(), updated_at TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS paper_trade (
    id BIGINT PRIMARY KEY DEFAULT nextval('seq_id'),
    account_id INTEGER, order_id BIGINT, symbol VARCHAR, name VARCHAR, side VARCHAR,
    shares DOUBLE, price DOUBLE, amount DOUBLE, commission DOUBLE, stamp_tax DOUBLE,
    transfer_fee DOUBLE, realized_pnl DOUBLE, traded_at TIMESTAMPTZ, price_source VARCHAR
);
CREATE TABLE IF NOT EXISTS paper_equity (
    account_id INTEGER, date DATE, equity DOUBLE, cash DOUBLE, market_value DOUBLE,
    PRIMARY KEY (account_id, date)
);

CREATE TABLE IF NOT EXISTS alert_rule (
    id BIGINT PRIMARY KEY DEFAULT nextval('seq_id'),
    symbol VARCHAR, name VARCHAR, kind VARCHAR, op VARCHAR, value DOUBLE,
    enabled BOOLEAN DEFAULT true, cooldown_minutes INTEGER DEFAULT 60,
    last_triggered TIMESTAMPTZ, note VARCHAR
);
CREATE TABLE IF NOT EXISTS alert_event (
    id BIGINT PRIMARY KEY DEFAULT nextval('seq_id'),
    rule_id BIGINT, symbol VARCHAR, message VARCHAR, triggered_at TIMESTAMPTZ,
    delivered VARCHAR, read BOOLEAN DEFAULT false
);
CREATE TABLE IF NOT EXISTS notify_channel (
    id BIGINT PRIMARY KEY DEFAULT nextval('seq_id'),
    kind VARCHAR, name VARCHAR, config JSON, enabled BOOLEAN DEFAULT true
);
CREATE TABLE IF NOT EXISTS monitor_run (
    id BIGINT PRIMARY KEY DEFAULT nextval('seq_id'),
    started_at TIMESTAMPTZ, finished_at TIMESTAMPTZ, checked INTEGER, triggered INTEGER, message VARCHAR
);

CREATE TABLE IF NOT EXISTS app_setting (key VARCHAR PRIMARY KEY, value JSON, updated_at TIMESTAMPTZ);
-- 后台任务的运行结果：任务没跑、跑失败、为什么失败，都能在“数据从哪来”页面看到
CREATE TABLE IF NOT EXISTS job_run (
    id BIGINT PRIMARY KEY DEFAULT nextval('seq_id'),
    name VARCHAR, started_at TIMESTAMPTZ, finished_at TIMESTAMPTZ, ok BOOLEAN, message VARCHAR
);
-- 每个交易日收盘时的热搜榜，用来回头看“跟着热搜买”后来怎么样
CREATE TABLE IF NOT EXISTS hot_daily (
    date DATE, rank INTEGER, symbol VARCHAR, name VARCHAR, source VARCHAR,
    PRIMARY KEY (date, rank)
);

-- 预测记录：只追加，不提供修改/删除接口；每条记录含前一条的哈希（哈希链），任何事后篡改都会被校验发现
CREATE TABLE IF NOT EXISTS prediction_log (
    id BIGINT PRIMARY KEY, created_at TIMESTAMPTZ, symbol VARCHAR, as_of DATE, horizon INTEGER, model VARCHAR,
    prob_up DOUBLE, p05 DOUBLE, p95 DOUBLE, oos_auc DOUBLE, has_edge BOOLEAN, entry_date DATE,
    eligible BOOLEAN, source VARCHAR, payload VARCHAR, prev_hash VARCHAR, hash VARCHAR
);
CREATE TABLE IF NOT EXISTS prediction_outcome (
    prediction_id BIGINT PRIMARY KEY, evaluated_at TIMESTAMPTZ, entry_date DATE, exit_date DATE,
    entry_price DOUBLE, exit_price DOUBLE, realized_ret DOUBLE, up BOOLEAN, price_source VARCHAR
);
"""

# 旧版本数据库的增量迁移（列不存在时才添加）
_MIGRATIONS = [
    "ALTER TABLE paper_order ADD COLUMN IF NOT EXISTS active_date DATE",
]


class Database:
    """线程安全的 DuckDB 包装：一个主连接 + 每次操作用 cursor()。"""

    def __init__(self, path: Path | str = DB_PATH):
        self.path = str(path)
        self._con = duckdb.connect(self.path)
        self._lock = threading.RLock()
        with self._lock:
            self._con.execute(_SCHEMA)
            for m in _MIGRATIONS:
                self._con.execute(m)

    @contextmanager
    def cursor(self):
        with self._lock:
            cur = self._con.cursor()
            try:
                yield cur
            finally:
                cur.close()

    @contextmanager
    def transaction(self):
        """原子事务：块内所有语句在同一游标上执行，异常时整体回滚。持有全局锁，块内不要再调用 self.execute。"""
        with self._lock:
            cur = self._con.cursor()
            cur.execute("BEGIN TRANSACTION")
            try:
                yield _Tx(cur)
                cur.execute("COMMIT")
            except BaseException:
                cur.execute("ROLLBACK")
                raise
            finally:
                cur.close()

    def execute(self, sql: str, params: list | tuple | None = None):
        with self.cursor() as cur:
            cur.execute(sql, params or [])
            try:
                return cur.fetchall()
            except duckdb.InvalidInputException:
                return []

    def query_dicts(self, sql: str, params: list | tuple | None = None) -> list[dict]:
        with self.cursor() as cur:
            cur.execute(sql, params or [])
            cols = [d[0] for d in cur.description] if cur.description else []
            return [dict(zip(cols, row)) for row in cur.fetchall()]

    def query_pl(self, sql: str, params: list | tuple | None = None):
        with self.cursor() as cur:
            import polars as pl
            res = cur.execute(sql, params or [])
            # DuckDB 2.x 移除了 .pl()，统一走 Arrow 零拷贝转换
            tbl = res.to_arrow_table() if hasattr(res, "to_arrow_table") else res.arrow()
            return pl.from_arrow(tbl)

    def close(self):
        with self._lock:
            self._con.close()


class _Tx:
    def __init__(self, cur):
        self.cur = cur

    def execute(self, sql: str, params: list | tuple | None = None):
        self.cur.execute(sql, params or [])
        try:
            return self.cur.fetchall()
        except duckdb.InvalidInputException:
            return []

    def query_dicts(self, sql: str, params: list | tuple | None = None) -> list[dict]:
        self.cur.execute(sql, params or [])
        cols = [d[0] for d in self.cur.description] if self.cur.description else []
        return [dict(zip(cols, row)) for row in self.cur.fetchall()]


_db: Database | None = None
_db_lock = threading.Lock()


def get_db() -> Database:
    global _db
    with _db_lock:
        if _db is None:
            _db = Database()
        return _db


def set_db(db: Database) -> None:
    """测试时注入内存数据库。"""
    global _db
    _db = db
