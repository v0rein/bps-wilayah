"""DuckDB-backed bridge state: Parquet in, merge, Parquet out."""
import csv
import json
import os
import tempfile
import uuid
from datetime import datetime
from pathlib import Path

import duckdb

from bw.source import PERIODE_BPS, PERIODE_KMD, Row

TABLES = {
    "bridge": (
        "CREATE TABLE bridge(level VARCHAR, kode_bps VARCHAR, nama_bps VARCHAR, kode_kmd VARCHAR, "
        "nama_kmd VARCHAR, parent_bps VARCHAR, periode_bps VARCHAR, periode_kmd VARCHAR, "
        "first_seen TIMESTAMP, last_seen TIMESTAMP, PRIMARY KEY (level, kode_bps))"
    ),
    "run_log": (
        "CREATE TABLE run_log(run_id VARCHAR, started_at TIMESTAMP, status VARCHAR, stats JSON)"
    ),
}

ROW_COLS = ("{'level':'VARCHAR','kode_bps':'VARCHAR','nama_bps':'VARCHAR','kode_kmd':'VARCHAR',"
            "'nama_kmd':'VARCHAR','parent_bps':'VARCHAR'}")
KEY = "b.level = s.level AND b.kode_bps = s.kode_bps"
# IS DISTINCT FROM: NULL counterpart vs value must count as a change, NULL vs NULL must not
DIFF = ("b.nama_bps IS DISTINCT FROM s.nama_bps OR b.kode_kmd IS DISTINCT FROM s.kode_kmd OR "
        "b.nama_kmd IS DISTINCT FROM s.nama_kmd OR b.parent_bps IS DISTINCT FROM s.parent_bps OR "
        "b.periode_bps IS DISTINCT FROM s.periode_bps OR b.periode_kmd IS DISTINCT FROM s.periode_kmd")
# csv.writer renders None as "", indistinguishable from a real empty string, and DuckDB would
# read both back as one thing. Write None as this sentinel and declare it as nullstr.
# ponytail: a region name that is literally "~~NULL~~" would read back as NULL; none exist in the source.
NULL = "~~NULL~~"


def _sql_path(p: Path) -> str:
    return p.as_posix().replace("'", "''")


def _stage(con, rows: list[Row]) -> None:
    # CSV staging, not executemany: see harga-pangan hp/store.py (executemany < 1.7k rows/s, CSV ~500k).
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "incoming.csv"
        with open(f, "w", newline="", encoding="utf-8") as fh:
            csv.writer(fh).writerows([NULL if v is None else v for v in r] for r in rows)
        # auto_detect=false: the sniffer fails on an empty file
        con.execute("CREATE OR REPLACE TEMP TABLE incoming AS SELECT * FROM "
                    "read_csv(?, header=false, auto_detect=false, delim=',', quote='\"', escape='\"', "
                    f"nullstr='{NULL}', columns={ROW_COLS})", [f.as_posix()])


def open_state(state_dir: Path) -> duckdb.DuckDBPyConnection:
    state_dir = Path(state_dir)
    con = duckdb.connect(":memory:")
    for name, ddl in TABLES.items():
        con.execute(ddl)
        f = state_dir / f"{name}.parquet"
        if f.exists():
            con.execute(f"INSERT INTO {name} BY NAME SELECT * FROM read_parquet('{_sql_path(f)}')")
    return con


def merge(con, rows: list[Row], fetched_at: datetime) -> dict:
    con.execute("BEGIN")
    try:
        _stage(con, rows)
        dup = con.execute("SELECT level, kode_bps FROM incoming GROUP BY ALL HAVING count(*) > 1 LIMIT 1").fetchone()
        if dup:
            raise ValueError(f"duplicate key in rows: {dup}")
        p = [PERIODE_BPS, PERIODE_KMD]
        new = con.execute(
            f"SELECT count(*) FROM incoming s WHERE NOT EXISTS (SELECT 1 FROM bridge b WHERE {KEY})").fetchone()[0]
        changed = con.execute(
            "SELECT count(*) FROM bridge b JOIN (SELECT *, ? AS periode_bps, ? AS periode_kmd FROM incoming) s "
            f"ON {KEY} WHERE {DIFF}", p).fetchone()[0]
        # unchanged rows get only a last_seen bump; first_seen is never touched
        con.execute(
            "UPDATE bridge AS b SET nama_bps = s.nama_bps, kode_kmd = s.kode_kmd, nama_kmd = s.nama_kmd, "
            "parent_bps = s.parent_bps, periode_bps = ?, periode_kmd = ?, last_seen = ? "
            f"FROM incoming s WHERE {KEY}", p + [fetched_at])
        con.execute(
            "INSERT INTO bridge SELECT s.level, s.kode_bps, s.nama_bps, s.kode_kmd, s.nama_kmd, s.parent_bps, "
            f"?, ?, ?, ? FROM incoming s WHERE NOT EXISTS (SELECT 1 FROM bridge b WHERE {KEY})",
            p + [fetched_at, fetched_at])
        con.execute("COMMIT")
    except BaseException:
        try:
            con.execute("ROLLBACK")
        except Exception:
            pass  # BEGIN may have failed: no txn to roll back; don't mask the original error
        raise
    return {"new": new, "changed": changed}


def log_run(con, started_at: datetime, status: str, stats: dict) -> None:
    con.execute("INSERT INTO run_log VALUES (?, ?, ?, ?::JSON)",
                [uuid.uuid4().hex, started_at, status, json.dumps(stats)])


def save_run_log(con, state_dir: Path) -> None:
    """Write only run_log.parquet (atomic). Failure paths use this so a bad run never touches bridge.parquet."""
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    tmp = state_dir / "run_log.parquet.tmp"
    try:
        con.execute(f"COPY (SELECT * FROM run_log) TO '{_sql_path(tmp)}' (FORMAT parquet, COMPRESSION zstd)")
        os.replace(tmp, state_dir / "run_log.parquet")
    finally:
        tmp.unlink(missing_ok=True)

def save_state(con, state_dir: Path) -> None:
    # ponytail: all .tmp files are written before any replace, so a COPY failure changes nothing.
    # The replaces are per-file atomic but not atomic as a set (needs a journal/manifest).
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    tmps = {}
    try:
        for name in TABLES:
            tmps[name] = state_dir / f"{name}.parquet.tmp"
            con.execute(f"COPY (SELECT * FROM {name}) TO '{_sql_path(tmps[name])}' (FORMAT parquet, COMPRESSION zstd)")
        for name, tmp in tmps.items():
            os.replace(tmp, state_dir / f"{name}.parquet")
    finally:
        for tmp in tmps.values():
            tmp.unlink(missing_ok=True)
