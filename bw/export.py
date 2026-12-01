"""Lookup-page JSON + CSV export of the bridge table."""
import argparse
import json
import os
import sys
from pathlib import Path

REPO = "v0rein/bps-wilayah"
RELEASE_TAG = "data"
DOWNLOAD_FILES = ("bridge.parquet", "bridge.csv", "run_log.parquet")
ATTRIBUTION = ("Sumber: Badan Pusat Statistik (BPS), Sistem Informasi Geografis — Kode Relasi Wilayah. "
               "Bukan produk resmi BPS; tidak berafiliasi.")
LEVELS = ("prov", "kab", "kec", "desa")
ORDER = "list_position(['prov','kab','kec','desa'], level), kode_bps"

def _url(name: str) -> str:
    return f"https://github.com/{REPO}/releases/download/{RELEASE_TAG}/{name}"

def _sql_path(p: Path) -> str:
    return p.as_posix().replace("'", "''")

def _require(con) -> None:
    have = {r[0] for r in con.execute("SELECT table_name FROM information_schema.tables").fetchall()}
    if "bridge" not in have:
        raise RuntimeError("bridge table missing: refusing to export")
    if con.execute("SELECT count(*) FROM bridge").fetchone()[0] == 0:
        raise RuntimeError("bridge is empty: refusing to write an empty export")

def _write(path: Path, doc) -> None:
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(json.dumps(doc, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)

def export(con, out: Path) -> None:
    _require(con)
    # ponytail: every row is exported. `refresh` only re-confirms prov/kab/kec, so village last_seen
    # legitimately lags and cannot alone detect regions BPS removed upstream; such rows persist until
    # the next full backfill. Upgrade: a full backfill that drops rows not re-seen. last_seen stays in
    # the CSV/Parquet so a user can see it.
    updated, pb, pk, no_cp = con.execute(
        "SELECT strftime(max(last_seen), '%Y-%m-%d'), max(periode_bps), max(periode_kmd), "
        "count(*) FILTER (WHERE kode_kmd IS NULL) FROM bridge").fetchone()
    got = dict(con.execute("SELECT level, count(*) FROM bridge GROUP BY level").fetchall())
    # build every document before touching the disk: a failure never leaves a partial export
    index = {"updated": updated, "periode_bps": pb, "periode_kmd": pk, "attribution": ATTRIBUTION,
             "counts": {l: got.get(l, 0) for l in LEVELS}, "no_counterpart": no_cp,
             "downloads": {f: _url(f) for f in DOWNLOAD_FILES}}
    upper, desa = [], {}
    for r in con.execute(
            "SELECT level, kode_bps, nama_bps, kode_kmd, nama_kmd, parent_bps FROM bridge "
            f"ORDER BY {ORDER}").fetchall():
        r = list(r)
        if r[0] == "desa":
            desa.setdefault(r[1][:2], []).append(r)  # shard key: BPS province = first 2 digits of kode_bps
        else:
            upper.append(r)
    # A Kemendagri province prefix does NOT equal the BPS one everywhere (BPS 94 holds villages whose
    # kode_kmd starts 91: the Papua split). The page must find a shard by a Kemendagri village code
    # via `kmd_prov`, never by assuming kode_kmd[:2] is the BPS province.
    index["shards"] = {
        p: {"file": f"desa/{p}.json", "rows": len(rows),
            "kmd_prov": sorted({r[3][:2] for r in rows if r[3]})}
        for p, rows in sorted(desa.items())}

    out = Path(out)
    (out / "desa").mkdir(parents=True, exist_ok=True)
    _write(out / "upper.json", upper)
    for p, rows in desa.items():
        _write(out / "desa" / f"{p}.json", rows)
    for f in (out / "desa").glob("*.json"):  # stale shards from an earlier run
        if f.stem not in desa:
            f.unlink()
    (out / "regions.json").unlink(missing_ok=True)  # pre-shard layout
    _write(out / "index.json", index)  # index last: it only describes files that exist

def export_csv(con, path: Path) -> None:
    _require(con)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        con.execute(f"COPY (SELECT * FROM bridge ORDER BY {ORDER}) TO '{_sql_path(tmp)}' (FORMAT csv, HEADER)")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)

def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="bw.export", description="Write lookup JSON and bridge.csv from state.")
    ap.add_argument("--state", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    a = ap.parse_args(argv)
    f = a.state / "bridge.parquet"
    if not f.is_file():
        sys.exit(f"bw.export: missing {f}")
    import duckdb
    con = duckdb.connect(":memory:")
    con.execute(f"CREATE TABLE bridge AS SELECT * FROM read_parquet('{_sql_path(f)}')")
    try:
        export(con, a.out)
        export_csv(con, a.state / "bridge.csv")
    except RuntimeError as e:
        sys.exit(f"bw.export: {e}")

if __name__ == "__main__":
    main()
