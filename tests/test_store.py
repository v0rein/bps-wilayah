import sys
import tempfile
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from bw import store
from bw.store import log_run, merge, open_state, save_run_log, save_state

T1 = datetime(2026, 12, 2, 10, 0, 0)
T2 = datetime(2026, 12, 3, 10, 0, 0)

ROWS = [
    ("prov", "31", "DKI JAKARTA", "31", "DKI JAKARTA", None),
    ("kab", "3171", "KOTA ADM. JAKARTA SELATAN", "3174", "KOTA ADM. JAKARTA SELATAN", "31"),
    ("kab", "3199", "TANPA PASANGAN", None, None, "31"),
]


def dump(con):
    # everything except last_seen
    return con.execute(
        "SELECT level, kode_bps, nama_bps, kode_kmd, nama_kmd, parent_bps, periode_bps, periode_kmd, first_seen "
        "FROM bridge ORDER BY level, kode_bps").fetchall()


def test_insert():
    with tempfile.TemporaryDirectory() as d:
        con = open_state(Path(d))
        assert merge(con, ROWS, T1) == {"new": 3, "changed": 0}
        assert con.execute("SELECT count(*) FROM bridge").fetchone()[0] == 3
        r = con.execute("SELECT periode_bps, periode_kmd, first_seen, last_seen FROM bridge "
                        "WHERE kode_bps = '31'").fetchone()
        assert r == ("2025_1", "2025", T1, T1), r


def test_idempotent():
    with tempfile.TemporaryDirectory() as d:
        con = open_state(Path(d))
        merge(con, ROWS, T1)
        before = dump(con)
        assert merge(con, ROWS, T2) == {"new": 0, "changed": 0}
        assert dump(con) == before


def test_changed_counterpart():
    with tempfile.TemporaryDirectory() as d:
        con = open_state(Path(d))
        merge(con, ROWS, T1)
        new = [ROWS[0], ("kab", "3171", "KOTA ADM. JAKARTA SELATAN", "3171", "X", "31"), ROWS[2]]
        assert merge(con, new, T2) == {"new": 0, "changed": 1}
        r = con.execute("SELECT kode_kmd, nama_kmd, first_seen, last_seen FROM bridge "
                        "WHERE kode_bps = '3171'").fetchone()
        assert r == ("3171", "X", T1, T2), r


def test_changed_null_to_value_and_back():
    with tempfile.TemporaryDirectory() as d:
        con = open_state(Path(d))
        merge(con, ROWS, T1)
        filled = [ROWS[0], ROWS[1], ("kab", "3199", "TANPA PASANGAN", "3199", "Y", "31")]
        assert merge(con, filled, T2) == {"new": 0, "changed": 1}
        assert merge(con, ROWS, T2) == {"new": 0, "changed": 1}  # IS DISTINCT FROM handles NULLs
        assert merge(con, ROWS, T2) == {"new": 0, "changed": 0}


def test_duplicate_rows_rejected():
    with tempfile.TemporaryDirectory() as d:
        con = open_state(Path(d))
        dup = ROWS + [("kab", "3171", "OTHER", "9999", "Z", "31")]
        try:
            merge(con, dup, T1)
            assert False, "expected ValueError"
        except ValueError:
            pass
        assert con.execute("SELECT count(*) FROM bridge").fetchone()[0] == 0
        assert merge(con, ROWS, T1) == {"new": 3, "changed": 0}  # connection still usable


def test_null_counterpart_roundtrips():
    with tempfile.TemporaryDirectory() as d:
        con = open_state(Path(d))
        merge(con, ROWS, T1)
        save_state(con, Path(d))
        con2 = open_state(Path(d))
        r = con2.execute("SELECT kode_bps, kode_kmd IS NULL, nama_kmd IS NULL, parent_bps FROM bridge "
                         "WHERE kode_kmd IS NULL").fetchall()
        assert r == [("3199", True, True, "31")], r
        assert con2.execute("SELECT count(*) FROM bridge WHERE kode_kmd IN ('', 'None') "
                            "OR nama_kmd IN ('', 'None')").fetchone()[0] == 0
        # root parent stays NULL too
        assert con2.execute("SELECT parent_bps IS NULL FROM bridge WHERE kode_bps = '31'").fetchone()[0]


def test_empty_string_stays_empty():
    with tempfile.TemporaryDirectory() as d:
        con = open_state(Path(d))
        merge(con, [("kab", "3100", "", "3100", "", "31")], T1)
        assert con.execute("SELECT nama_bps, nama_kmd FROM bridge").fetchone() == ("", "")


def test_save_reopen_roundtrip():
    with tempfile.TemporaryDirectory() as d:
        sd = Path(d) / "nested" / "state"  # created on demand
        con = open_state(sd)
        merge(con, ROWS, T1)
        log_run(con, T1, "ok", {"new": 3})
        save_state(con, sd)
        assert sorted(p.name for p in sd.iterdir()) == ["bridge.parquet", "run_log.parquet"]
        con2 = open_state(sd)
        assert dump(con2) == dump(con)
        r = con2.execute("SELECT run_id, started_at, status, stats::VARCHAR FROM run_log").fetchall()
        assert len(r) == 1 and len(r[0][0]) == 32 and r[0][1:] == (T1, "ok", '{"new": 3}'), r


def test_rollback_on_error():
    class Boom:  # fails on COMMIT, i.e. after every write in the transaction
        def __init__(self, con):
            self.con = con

        def execute(self, sql, *a):
            if sql.strip().upper() == "COMMIT":
                raise RuntimeError("boom")
            return self.con.execute(sql, *a)

    with tempfile.TemporaryDirectory() as d:
        con = open_state(Path(d))
        merge(con, ROWS, T1)
        before = dump(con)
        last = con.execute("SELECT max(last_seen) FROM bridge").fetchone()[0]
        changed = [ROWS[0], ("kab", "3171", "N", "1111", "M", "31"), ROWS[2], ("desa", "3171010001", "D", None, None, "3171")]
        try:
            merge(Boom(con), changed, T2)
            assert False, "expected RuntimeError"
        except RuntimeError:
            pass
        assert dump(con) == before
        assert con.execute("SELECT max(last_seen) FROM bridge").fetchone()[0] == last
        assert merge(con, ROWS, T2) == {"new": 0, "changed": 0}  # no txn left open


def test_save_run_log_only():
    with tempfile.TemporaryDirectory() as d:
        sd = Path(d)
        con = open_state(sd)
        merge(con, ROWS, T1)
        log_run(con, T1, "ok", {"a": 1})
        save_state(con, sd)
        bridge_bytes = (sd / "bridge.parquet").read_bytes()
        con2 = open_state(sd)
        merge(con2, ROWS + [("kab", "3172", "NEW", None, None, "31")], T2)  # in-memory only
        log_run(con2, T2, "check_failed", {"b": 2})
        save_run_log(con2, sd)
        assert (sd / "bridge.parquet").read_bytes() == bridge_bytes
        con3 = open_state(sd)
        assert [r[0] for r in con3.execute("SELECT status FROM run_log ORDER BY started_at").fetchall()] == ["ok", "check_failed"]
        assert con3.execute("SELECT count(*) FROM bridge").fetchone()[0] == 3
        assert not list(sd.glob("*.tmp"))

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
