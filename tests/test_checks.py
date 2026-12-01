import sys
from pathlib import Path

import duckdb

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from bw.checks import check

COLS = ("level VARCHAR, kode_bps VARCHAR, nama_bps VARCHAR, kode_kmd VARCHAR, nama_kmd VARCHAR, "
        "parent_bps VARCHAR, periode_bps VARCHAR, periode_kmd VARCHAR, first_seen TIMESTAMP, "
        "last_seen TIMESTAMP")

# (level, kode_bps, kode_kmd, parent_bps): a consistent 1-1-1-1 tree
CLEAN = [
    ("prov", "31", "31", None),
    ("kab", "3171", "3171", "31"),
    ("kec", "3171010", "317101", "3171"),
    ("desa", "3171010001", "3171010001", "3171010"),
]

def make(rows, pk=True):
    con = duckdb.connect()
    pkc = ", PRIMARY KEY (level, kode_bps)" if pk else ""
    con.execute(f"CREATE TABLE bridge ({COLS}{pkc})")
    for lvl, bps, kmd, parent in rows:
        con.execute("INSERT INTO bridge VALUES (?, ?, 'n', ?, 'n', ?, '2025_1', '2025', now(), now())",
                    [lvl, bps, kmd, parent])
    return con

def fatal(msgs):
    return [m for m in msgs if not m.startswith("INFO")]

def test_pass_clean():
    assert check(make(CLEAN)) == []

def test_forward_dup_fails():
    # PK normally prevents this; the check is defence for an externally-produced parquet.
    rows = CLEAN + [("kab", "3171", "3172", "31")]
    msgs = check(make(rows, pk=False))
    f = fatal(msgs)
    assert len(f) == 1 and "kab" in f[0] and "3171" in f[0] and "3172" in f[0], msgs

def test_reverse_dup_is_info():
    rows = CLEAN + [("kab", "3199", "3171", "31")]
    msgs = check(make(rows))
    assert len(msgs) == 1 and msgs[0].startswith("INFO"), msgs
    assert fatal(msgs) == []

def test_orphan_parent_fails():
    rows = CLEAN + [("kab", "9999", "9999", "88")]
    f = fatal(check(make(rows)))
    assert len(f) == 1 and "9999" in f[0] and "88" in f[0], f

def test_empty_level_fails():
    f = fatal(check(make(CLEAN[:3])))
    assert len(f) == 1 and "desa" in f[0], f

def test_bad_kmd_length_fails():
    rows = CLEAN + [("kab", "3172", "31720", "31")]
    f = fatal(check(make(rows)))
    assert len(f) == 1 and "3172" in f[0] and "31720" in f[0], f

def test_null_kmd_is_fine():
    rows = CLEAN + [("kab", "3199", None, "31"), ("kab", "3198", None, "31")]
    assert check(make(rows)) == []

def test_multiple_findings():
    rows = [r for r in CLEAN if r[0] != "desa"] + [("kab", "9999", "9999", "88")]
    f = fatal(check(make(rows)))
    assert len(f) == 2, f
    assert any("9999" in m for m in f) and any("desa" in m for m in f), f

def main():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for t in tests:
        try:
            t()
            print("PASS", t.__name__)
        except Exception as e:
            failed += 1
            print("FAIL", t.__name__, repr(e))
    print(f"{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)

if __name__ == "__main__":
    main()
