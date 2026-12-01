import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from bw import cli
from bw.source import SourceError
from bw.store import open_state
from test_build import N_NODES, all_rows, fake_fetch, no_fetch, patched, tree

def dirs(d):
    return Path(d) / "state", Path(d) / "raw"

def go(kind, d, t):
    s, r = dirs(d)
    with patched(t if callable(t) else fake_fetch(t)):
        return cli.run(kind, s, r)

def statuses(d):
    return [r[0] for r in open_state(dirs(d)[0]).execute("SELECT status FROM run_log ORDER BY started_at").fetchall()]

def bridge_bytes(d):
    return (dirs(d)[0] / "bridge.parquet").read_bytes()

class Patch:
    def __init__(self, **kw):
        self.kw, self.old = kw, {}
    def __enter__(self):
        for k, v in self.kw.items():
            self.old[k] = getattr(cli, k)
            setattr(cli, k, v)
    def __exit__(self, *a):
        for k, v in self.old.items():
            setattr(cli, k, v)

def test_backfill_happy():
    with tempfile.TemporaryDirectory() as d:
        assert go("backfill", d, tree()) == 0
        s = dirs(d)[0]
        assert (s / "bridge.parquet").exists() and (s / "run_log.parquet").exists()
        con = open_state(s)
        assert con.execute("SELECT count(*) FROM bridge").fetchone()[0] == len(all_rows()) == 17
        assert statuses(d) == ["ok"]

def test_refresh_only_upper_levels():
    with tempfile.TemporaryDirectory() as d:
        assert go("backfill", d, tree()) == 0
        calls = []
        real = fake_fetch(tree())

        def spy(level, parent):
            calls.append(level)
            if level == "desa":
                raise AssertionError("refresh fetched villages")
            return real(level, parent)

        assert go("refresh", d, spy) == 0
        assert sorted(set(calls)) == ["kab", "kec", "prov"], calls
        assert len(calls) == N_NODES - 4, calls  # root + 2 prov + 3 kab nodes; no kec-parent (village) fetches
        assert open_state(dirs(d)[0]).execute("SELECT count(*) FROM bridge").fetchone()[0] == 17  # villages kept
        assert statuses(d) == ["ok", "ok"]

def test_check_failure_keeps_bridge():
    with tempfile.TemporaryDirectory() as d:
        assert go("backfill", d, tree()) == 0
        before = bridge_bytes(d)
        with Patch(check=lambda con: ["FAIL forced", "INFO fine"]):
            assert go("backfill", d, no_fetch) == 1
        assert bridge_bytes(d) == before
        assert statuses(d) == ["ok", "check_failed"]

def test_check_failure_with_changed_data_keeps_bridge():
    # The real guarantee: a run that fetched DIFFERENT data but fails its check must NOT publish it.
    # Uses refresh (refetch=True) with a renamed province, so merged rows genuinely differ from disk;
    # if the failure path wrongly called save_state, bridge.parquet bytes would change and this catches it.
    from test_build import mk
    with tempfile.TemporaryDirectory() as d:
        assert go("backfill", d, tree()) == 0
        before = bridge_bytes(d)
        changed = tree(get_provinces=lambda: [mk("prov", "11", None, "ACEH BARU"), mk("prov", "12", None, "SUMUT")])
        with Patch(check=lambda con: ["FAIL forced after changed merge"]):
            assert go("refresh", d, changed) == 1
        assert bridge_bytes(d) == before, "a failed run published changed data"
        assert statuses(d) == ["ok", "check_failed"]

def test_source_failure_keeps_bridge():
    with tempfile.TemporaryDirectory() as d:
        assert go("backfill", d, tree()) == 0
        before = bridge_bytes(d)

        def down(p):
            raise SourceError("net down")

        assert go("refresh", d, tree(get_regencies=down)) == 2  # refresh refetches, so the dead source is hit
        assert bridge_bytes(d) == before
        assert statuses(d) == ["ok", "source_failed"]

def test_unexpected_error_exits_2():
    with tempfile.TemporaryDirectory() as d:
        assert go("backfill", d, tree()) == 0
        before = bridge_bytes(d)

        def bad(*a):
            raise ValueError("boom")

        with Patch(merge=bad):
            assert go("backfill", d, no_fetch) == 2
        assert bridge_bytes(d) == before
        assert statuses(d) == ["ok", "error"]

def test_refuse_empty():
    with tempfile.TemporaryDirectory() as d:
        assert go("backfill", d, tree(get_provinces=lambda: [])) == 2  # walk itself rejects zero provinces
        assert not (dirs(d)[0] / "bridge.parquet").exists()
        assert statuses(d) == ["source_failed"]

def test_refuse_empty_guard():
    # walk cannot return all-zero counts today (zero provinces raises); the guard covers an all-skipped resume
    zero = {"prov": 0, "kab": 0, "kec": 0, "desa": 0, "skipped": 5, "zero_village_kec": 0, "zero_village_kec_codes": []}
    with tempfile.TemporaryDirectory() as d:
        with Patch(walk=lambda *a, **k: zero):
            assert go("backfill", d, no_fetch) == 2
        assert not (dirs(d)[0] / "bridge.parquet").exists()

def test_resume_backfill():
    with tempfile.TemporaryDirectory() as d:
        assert go("backfill", d, tree()) == 0
        assert go("backfill", d, no_fetch) == 0  # everything archived: nothing refetched
        assert statuses(d) == ["ok", "ok"]

def test_ok_stats_carry_info():
    with tempfile.TemporaryDirectory() as d:
        with Patch(check=lambda con: ["INFO reverse duplicate: x"]):
            assert go("backfill", d, tree()) == 0
        st = json.loads(open_state(dirs(d)[0]).execute("SELECT stats FROM run_log").fetchone()[0])
        assert st["info"] == ["INFO reverse duplicate: x"] and st["new"] == 17 and st["desa"] == 8, st

def test_repaired_in_stats():
    from test_build import short_tree
    with tempfile.TemporaryDirectory() as d:
        assert go("backfill", d, short_tree()) == 0
        con = open_state(dirs(d)[0])
        st = json.loads(con.execute("SELECT stats FROM run_log").fetchone()[0])
        assert st["repaired"] == 1 and st["repaired_detail"] == [
            {"kode_bps": "3310", "nama_bps": "KLATEN", "raw": "33.1", "derived": "3310"}], st
        assert con.execute("SELECT kode_kmd, nama_kmd FROM bridge WHERE level='kab'").fetchall() == [("3310", "KAB. KLATEN")]
        assert statuses(d) == ["ok"]

def test_no_repairs_reports_zero():
    with tempfile.TemporaryDirectory() as d:
        assert go("backfill", d, tree()) == 0
        st = json.loads(open_state(dirs(d)[0]).execute("SELECT stats FROM run_log").fetchone()[0])
        assert st["repaired"] == 0 and st["repaired_detail"] == [], st

def test_no_counterpart_in_stats():
    from test_build import zero_tree
    with tempfile.TemporaryDirectory() as d:
        assert go("backfill", d, zero_tree()) == 0
        con = open_state(dirs(d)[0])
        st = json.loads(con.execute("SELECT stats FROM run_log").fetchone()[0])
        assert st["no_counterpart"] == 2 and [x["kode_bps"] for x in st["no_counterpart_detail"]] == ["3310", "3310001002"], st
        assert st["no_counterpart_detail"][1] == {"level": "desa", "kode_bps": "3310001002",
                                                  "nama_bps": "D3310001002", "raw": "0"}, st
        assert con.execute("SELECT kode_kmd, nama_kmd FROM bridge WHERE kode_bps='3310001002'").fetchall() == [(None, None)]
        assert statuses(d) == ["ok"]

def test_refresh_no_phantom_changes():
    # a repaired regency used to go out NULL then corrected, so every refresh counted ~2 changes per regency
    from test_build import short_tree
    with tempfile.TemporaryDirectory() as d:
        assert go("backfill", d, short_tree()) == 0
        assert go("refresh", d, short_tree()) == 0
        assert go("backfill", d, no_fetch) == 0
        rows = open_state(dirs(d)[0]).execute("SELECT stats FROM run_log ORDER BY started_at").fetchall()
        sts = [json.loads(r[0]) for r in rows]
        assert [s["changed"] for s in sts] == [0, 0, 0], sts
        assert sts[1]["kind"] == "refresh" and sts[1]["repaired"] == 1 and sts[1]["new"] == 0, sts[1]

def test_conflicts_in_stats():
    from test_build import CONFLICT, dup_tree
    with tempfile.TemporaryDirectory() as d:
        assert go("backfill", d, dup_tree(CONFLICT, n_desa=300)) == 0
        con = open_state(dirs(d)[0])
        st = json.loads(con.execute("SELECT stats FROM run_log").fetchone()[0])
        assert st["conflicts"] == 1 and st["duplicate_rows"] == 0, st
        assert st["conflicts_detail"] == [{"level": "desa", "kode_bps": "1107080042", "nama_bps": "BLANG GEUNANG",
                                           "candidates": ["11.05.02.2021", "11.05.02.2062"]}], st
        assert con.execute("SELECT kode_kmd, nama_kmd, nama_bps FROM bridge WHERE kode_bps='1107080042'").fetchall() == [
            (None, None, "BLANG GEUNANG")]  # published, unmapped
        assert statuses(d) == ["ok"]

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
