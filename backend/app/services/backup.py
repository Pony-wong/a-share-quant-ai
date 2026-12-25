"""备份与恢复：把你自己产生的数据（自选股、持仓、模拟账户、提醒、通知渠道、预测记录、设置、每日热搜榜）每天存成一个压缩文件。
行情缓存随时可以重新下载，不在备份里。

- 所有表在同一个数据库快照里读出，互相对得上；先写临时文件，写完整了再改名，中途断电也不会留下半份；
- 文件里有通知渠道的密钥，权限设成 600（只有你自己的系统账号能读），不要发给别人；
- 恢复之前先完整校验备份文件，并把现在的数据另存一份；恢复在一个事务里完成，中间出任何错都会回到原样。

命令行（先停掉平台）：
    python -m app.services.backup list
    python -m app.services.backup restore <编号或文件> [--yes]
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import logging
import os
import re
import secrets
import sys
import struct
import time
import zipfile
import zlib
from datetime import datetime, timedelta
from pathlib import Path

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from ..config import CN_TZ, DATA_DIR, DB_PATH
from ..data.cache import now_cn
from ..db import Database, get_db, set_db

log = logging.getLogger("backup")
BACKUP_DIR = DATA_DIR / "backup"
KEEP, KEEP_BEFORE_RESTORE = 14, 5
MAX_AGE = timedelta(days=1)
FORMAT = 1
_NAME = re.compile(r"^(backup|before-restore)-(\d{8}-\d{6})\.zip$")

TABLES = {
    "watchlist": "自选股", "positions": "持仓", "app_setting": "设置",
    "paper_account": "模拟账户", "paper_lot": "模拟持仓批次", "paper_order": "模拟委托", "paper_trade": "模拟成交", "paper_equity": "模拟账户净值",
    "alert_rule": "提醒条件", "alert_event": "提醒记录", "notify_channel": "通知渠道",
    "prediction_log": "预测记录", "prediction_outcome": "预测结果", "hot_daily": "每日热搜榜",
}
# 编号取自共用序列 seq_id 的表（包括不备份的运行记录表，恢复后编号不能和它们撞上）
_SEQ_TABLES = ("positions", "paper_lot", "paper_order", "paper_trade", "alert_rule", "alert_event", "notify_channel", "monitor_run", "job_run")


# ---------------------------------------------------------------------------
# 备份
# ---------------------------------------------------------------------------
def _columns(tx, table: str) -> dict[str, str]:
    return dict(tx.execute("SELECT column_name, data_type FROM information_schema.columns WHERE table_schema='main' AND table_name=? "
                           "ORDER BY ordinal_position", [table]))


def _read_tables(db: Database) -> dict[str, pa.Table]:
    out = {}
    with db.transaction() as tx:
        for t in TABLES:
            cols = _columns(tx, t)
            if not cols:
                continue
            sel = ", ".join(f'CAST("{c}" AS VARCHAR) AS "{c}"' if ty == "JSON" else f'"{c}"' for c, ty in cols.items())
            res = tx.cur.sql(f"SELECT {sel} FROM {t}")
            out[t] = res.to_arrow_table() if hasattr(res, "to_arrow_table") else res.arrow()
    return out


def _write(path: Path, tables: dict[str, pa.Table], at: datetime) -> int:
    """写成 zip（每张表一个 parquet 文件，外加清单）。写完、落盘之后才改成正式文件名。"""
    tmp = path.with_name(f".tmp-{secrets.token_hex(6)}")
    try:
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
            with zipfile.ZipFile(f, "w", zipfile.ZIP_DEFLATED) as z:
                manifest = {"app": "a-share-quant-ai", "format": FORMAT, "created_at": at.isoformat(), "tables": {}}
                for t, tbl in tables.items():
                    buf = io.BytesIO()
                    pq.write_table(tbl, buf)
                    data = buf.getvalue()
                    manifest["tables"][t] = {"rows": tbl.num_rows, "sha256": hashlib.sha256(data).hexdigest()}
                    z.writestr(f"{t}.parquet", data)
                z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=1))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return path.stat().st_size


def _files(kind: str = "backup") -> list[Path]:
    """某一类备份文件，新的在前。只认自己起的名字，绝不碰文件夹里的其他文件。"""
    if not BACKUP_DIR.is_dir():
        return []
    got = [(m.group(2), p) for p in BACKUP_DIR.iterdir() if (m := _NAME.match(p.name)) and m.group(1) == kind and p.is_file()]
    return [p for _, p in sorted(got, reverse=True)]


def _when(path: Path) -> datetime:
    return datetime.strptime(_NAME.match(path.name).group(2), "%Y%m%d-%H%M%S").replace(tzinfo=CN_TZ)


def _tidy() -> None:
    for kind, keep in (("backup", KEEP), ("before-restore", KEEP_BEFORE_RESTORE)):
        for p in _files(kind)[keep:]:
            p.unlink(missing_ok=True)
    for p in BACKUP_DIR.glob(".tmp-*"):           # 上次写到一半就断电留下的临时文件
        if time.time() - p.stat().st_mtime > 3600:
            p.unlink(missing_ok=True)


def run(db: Database | None = None, kind: str = "backup") -> dict:
    """备份一次。返回文件名、条数和大小；还没有任何数据时不写文件。"""
    tables = _read_tables(db or get_db())
    rows = {t: tbl.num_rows for t, tbl in tables.items()}
    if not any(rows.values()) and kind == "backup":
        return {"skipped": "还没有需要备份的数据"}
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(BACKUP_DIR, 0o700)
    at = now_cn()
    path = BACKUP_DIR / f"{kind}-{at:%Y%m%d-%H%M%S}.zip"
    size = _write(path, tables, at)
    _tidy()
    return {"file": path.name, "rows": rows, "size": size, "created_at": at.isoformat(timespec="seconds"),
            "message": f"已备份 {sum(rows.values())} 条数据（{size_label(size)}），共保留 {len(_files())} 份"}


def size_label(size: int) -> str:
    return f"{size / 1024:.0f} KB" if size < 1024 * 1024 else f"{size / 1024 / 1024:.1f} MB"


def status() -> dict:
    files = _files()
    size = files[0].stat().st_size if files else 0
    return {"last": _when(files[0]).isoformat(timespec="seconds") if files else None, "count": len(files), "size": size, "size_label": size_label(size),
            "dir_label": f"{BACKUP_DIR.parent.name}/{BACKUP_DIR.name}", "keep": KEEP}


def is_due(now: datetime | None = None) -> bool:
    """最近一次备份是不是超过一天了（或者从来没有备份过）。"""
    files = _files()
    return not files or (now or now_cn()) - _when(files[0]) > MAX_AGE


# ---------------------------------------------------------------------------
# 恢复
# ---------------------------------------------------------------------------
class _TooNew(ValueError):
    pass


def read_backup(path: str | Path) -> tuple[dict, dict[str, pa.Table]]:
    """读出并逐表校验。有任何问题都在动数据库之前报错。"""
    path = Path(path)
    if not path.is_file():
        raise ValueError(f"找不到备份文件：{path.name}")
    try:
        with zipfile.ZipFile(path) as z:
            manifest = json.loads(z.read("manifest.json"))
            if manifest["app"] != "a-share-quant-ai":
                raise KeyError("app")
            if manifest["format"] > FORMAT:
                raise _TooNew("这份备份是更新版本的平台做的，请先更新平台再恢复")
            tables = {}
            for t, info in manifest["tables"].items():
                if t not in TABLES:
                    continue
                data = z.read(f"{t}.parquet")
                if hashlib.sha256(data).hexdigest() != info["sha256"]:
                    raise zipfile.BadZipFile(t)
                # 只用一个线程读：多线程读完后，程序退出时偶尔会卡住不动（实测 16 次里有 2 次）
                tables[t] = pq.read_table(io.BytesIO(data), use_threads=False, pre_buffer=False)
    except _TooNew:
        raise
    except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError, struct.error, KeyError, TypeError, AttributeError, ValueError, pa.ArrowException, OSError) as e:      # 坏在不同位置，解压库报的错也不同
        raise ValueError(f"{path.name} 不是这个平台的备份，或者文件已经损坏。现在的数据没有动过") from e
    if not tables:
        raise ValueError(f"{path.name} 里没有数据")
    return manifest, tables


def _insert(tx, table: str, tbl: pa.Table, where: str = "") -> int:
    """按列名写入。备份比现在的表多出来的列忽略，少的列用默认值，因此旧版本的备份也能恢复。"""
    cols = [c for c in _columns(tx, table) if c in tbl.column_names]
    if not cols or not tbl.num_rows:
        return 0
    names = ", ".join(f'"{c}"' for c in cols)
    tx.cur.register("_restore", tbl)
    try:
        return len(tx.execute(f"INSERT INTO {table} ({names}) SELECT {names} FROM _restore {where} RETURNING 1"))
    finally:
        tx.cur.unregister("_restore")


def _has_all_predictions(tx, tbl: pa.Table) -> bool:
    """现在的预测记录是不是已经包含备份里的全部记录。记录之间用哈希串起来，最后一条对得上，前面的就都对得上。"""
    if not tbl.num_rows:
        return True
    last = max(tbl.select(["id", "hash"]).to_pylist(), key=lambda r: r["id"])
    return bool(tx.execute("SELECT 1 FROM prediction_log WHERE id=? AND hash=?", [last["id"], last["hash"]]))


def _advance_sequence(tx) -> None:
    """恢复进来的编号可能比序列当前的值大。不往前拨的话，之后新增的记录会和它们撞号。"""
    top = max(tx.execute(f"SELECT coalesce(max(id), 0) FROM {t}")[0][0] for t in _SEQ_TABLES)
    start, last = tx.execute("SELECT start_value, last_value FROM duckdb_sequences() WHERE sequence_name='seq_id'")[0]
    now = last if last is not None else start - 1
    if top > now:
        tx.execute("SELECT max(nextval('seq_id')) FROM range(?)", [top - now])


def restore(path: str | Path, db: Database) -> dict:
    """用备份替换现在的数据。先另存一份现在的数据，再在一个事务里完成替换。

    两种只增不改的记录不会因为恢复而变少：现在的预测记录已经包含备份里的全部内容时保留现在的；每日热搜榜只补上缺的日子。"""
    manifest, tables = read_backup(path)
    safety = run(db, kind="before-restore")
    counts, kept = {}, []
    with db.transaction() as tx:
        keep_pred = "prediction_log" in tables and _has_all_predictions(tx, tables["prediction_log"])
        for t, tbl in tables.items():
            if t in ("prediction_log", "prediction_outcome") and keep_pred:
                kept.append(t)
                continue
            if t == "hot_daily":
                counts[t] = _insert(tx, t, tbl, "WHERE date NOT IN (SELECT date FROM hot_daily)")
                continue
            tx.execute(f"DELETE FROM {t}")
            counts[t] = _insert(tx, t, tbl)
            if counts[t] != tbl.num_rows:
                raise RuntimeError(f"{TABLES[t]}应有 {tbl.num_rows} 条，只写进去 {counts[t]} 条")
        _advance_sequence(tx)
    return {"created_at": manifest["created_at"], "tables": counts, "kept": kept, "safety_backup": safety["file"]}


# ---------------------------------------------------------------------------
# 命令行（scripts/restore_backup.sh 调用）
# ---------------------------------------------------------------------------
def _summary(rows: dict[str, int]) -> str:
    show = ("watchlist", "positions", "paper_trade", "alert_rule", "notify_channel", "prediction_log")
    return "、".join(f"{TABLES[t]} {rows.get(t, 0)} 条" for t in show)


def _label(p: Path) -> str:
    w = _when(p)
    return f"{w.month} 月 {w.day} 日 {w:%H:%M}" + ("（恢复之前自动另存的）" if p.name.startswith("before") else "")


def _list(files: list[Path]) -> None:
    if not files:
        print("还没有备份。平台运行时，每天下午 4:20 会自动备份一次。")
        return
    print("可以恢复的备份（1 是最新的）：")
    for i, p in enumerate(files, 1):
        try:
            manifest, _ = read_backup(p)
            print(f"  {i:>2}. {_label(p)}  {_summary({t: v['rows'] for t, v in manifest['tables'].items()})}")
        except ValueError:
            print(f"  {i:>2}. {_label(p)}  文件已损坏，不能用")


BUSY = 3          # 退出码：平台正在运行，占着数据库


class _Busy(Exception):
    pass


def _open_db() -> Database | None:
    """打开数据库。平台正在运行时会打不开（同一时间只允许一个程序写），这正好用来确认没有别人在用。"""
    if not DB_PATH.exists():
        print("这里还没有平台的数据文件，会新建一个，再把备份放进去。")
    try:
        return Database(DB_PATH)
    except duckdb.IOException as e:
        why = str(e).lower()      # macOS、Linux 的报错里有 lock；Windows 是“cannot open file…already open in…”，后半句会随系统语言变
        if not ("lock" in why or "already open" in why or (os.name == "nt" and "cannot open file" in why)):
            print("数据文件打不开，可能已经损坏。可以先把它改个名字留着，再运行一次，会新建一个数据文件并恢复备份。\n"
                  f"文件：{DB_PATH.parent.name}/{DB_PATH.name}")
            return None
        pid = re.search(r"PID (\d+)", str(e))
        print(f"平台正在运行{f'（进程号 {pid.group(1)}）' if pid else ''}，正在用这份数据，现在恢复会弄坏它。没有恢复，数据没有动过。")
        raise _Busy from e


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="backup", description="备份与恢复")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="列出备份")
    r = sub.add_parser("restore", help="恢复备份")
    r.add_argument("which", help="编号（1 是最新的）或备份文件的位置")
    r.add_argument("--yes", action="store_true", help="不再询问，直接恢复")
    args = ap.parse_args(argv)
    files = sorted([*_files(), *_files("before-restore")], key=_when, reverse=True)
    if args.cmd == "list":
        _list(files)
        return 0
    if args.which.isdigit() and not Path(args.which).exists():
        if not 1 <= int(args.which) <= len(files):
            print(f"没有第 {args.which} 份备份。")
            _list(files)
            return 1
        path = files[int(args.which) - 1]
    else:
        path = Path(args.which).expanduser()
    try:
        db = _open_db()
    except _Busy:
        return BUSY
    if db is None:
        return 1
    try:
        manifest, _ = read_backup(path)
        at = datetime.fromisoformat(manifest["created_at"])
        print(f"这份备份是 {at.year} 年 {at.month} 月 {at.day} 日 {at:%H:%M} 做的，里面有："
              + _summary({t: v["rows"] for t, v in manifest["tables"].items()}) + "。")
        print("恢复后，现在的自选股、持仓、模拟账户、提醒、通知渠道和设置都会换成备份里的。现在的数据会先另存一份，反悔了还能换回来。")
        if not args.yes and input("确定要恢复吗？输入 y 再按回车：").strip().lower() not in ("y", "yes"):
            print("没有恢复，数据没有动过。")
            return 1
        res = restore(path, db)
        set_db(db)
        from . import predlog
        chain = predlog.verify_chain()
        print(f"恢复好了。恢复前的数据另存成了 {BACKUP_DIR.parent.name}/{BACKUP_DIR.name}/{res['safety_backup']}。")
        if "prediction_log" in res["kept"]:
            print("预测记录没有换：现在的记录比备份里的更全。")
        print("预测记录完整，没有被改动过。" if chain["intact"] else f"注意：预测记录校验没有通过（第 {chain['broken_ids'][:5]} 条起），可能被手工改过。")
        return 0
    except (ValueError, RuntimeError, duckdb.Error) as e:
        print(f"没有恢复成功，数据还是原来的样子。原因：{e}")
        return 1
    except (KeyboardInterrupt, EOFError):
        print("\n没有恢复，数据没有动过。")
        return 1
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
