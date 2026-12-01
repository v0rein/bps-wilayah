import contextlib
import gzip
import json
import sys
import tempfile
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from bw import build, source
from bw.source import ShapeError, SourceError

T1 = datetime(2026, 12, 2, 10, 0, 0)

PROVS = {"11": "ACEH", "12": "SUMUT"}
KABS = {"11": ["1101", "1102"], "12": ["1201"]}
KECS = {"1101": ["1101010", "1101020"], "1102": ["1102010"], "1201": ["1201010"]}
DESA = {"1101010": ["1101010001", "1101010002"], "1101020": ["1101020001"],
        "1102010": ["1102010001", "1102010002", "1102010003"], "1201010": ["1201010001", "1201010002"]}
# one fetched node per parent: root + 2 provinces + 3 regencies + 4 districts
N_NODES = 1 + len(PROVS) + sum(map(len, KABS.values())) + sum(map(len, KECS.values()))


def mk(level, code, parent, name=None):
    # odd codes have no counterpart, so None must survive the archive round trip
    kmd = None if int(code) % 2 else code
    return (level, code, name or f"N{code}", kmd, None if kmd is None else f"K{code}", parent)


def tree(**override):
    def provs():
        return [mk("prov", c, None, n) for c, n in PROVS.items()]

    def regs(p):
        return [mk("kab", c, p) for c in KABS[p]]

    def dists(r):
        return [mk("kec", c, r) for c in KECS[r]]

    def vills(d):
        return [mk("desa", c, d) for c in DESA[d]]

    t = {"get_provinces": provs, "get_regencies": regs, "get_districts": dists, "get_villages": vills}
    t.update(override)
    return t


@contextlib.contextmanager
def patched(t):
    old = {k: getattr(source, k) for k in t}
    for k, v in t.items():
        setattr(source, k, v)
    try:
        yield
    finally:
        for k, v in old.items():
            setattr(source, k, v)


def run(raw, t):
    got = []
    with patched(t):
        counts = build.walk(raw, T1, got.append)
    return counts, [r for batch in got for r in batch]


def all_rows():
    t = tree()
    out = t["get_provinces"]()
    for p in PROVS:
        out += t["get_regencies"](p)
    for k in KECS:
        out += t["get_districts"](k)
    for c in DESA:
        out += t["get_villages"](c)
    return out


def boom(*a):
    raise AssertionError("refetched an archived node")


def test_walk_full():
    with tempfile.TemporaryDirectory() as d:
        counts, rows = run(Path(d), tree())
        assert counts == {"prov": 2, "kab": 3, "kec": 4, "desa": 8, "skipped": 0, "zero_village_kec": 0}, counts
        assert len(rows) == 17 and len({(r[0], r[1]) for r in rows}) == 17  # every row exactly once
        for r in rows:
            if r[0] == "desa":
                assert r[5] == r[1][:7], r  # parent is the kecamatan
            if r[0] == "kec":
                assert r[5] == r[1][:4]
        assert sorted(rows) == sorted(all_rows())


def test_resume_skips_archived():
    with tempfile.TemporaryDirectory() as d:
        raw = Path(d)
        c1, rows1 = run(raw, tree())
        c2, rows2 = run(raw, tree(get_provinces=boom, get_regencies=boom, get_districts=boom, get_villages=boom))
        assert c2["skipped"] == N_NODES, c2
        assert {k: v for k, v in c2.items() if k != "skipped"} == {k: v for k, v in c1.items() if k != "skipped"}
        assert sorted(rows2) == sorted(rows1)


def test_resume_after_partial_walk():
    with tempfile.TemporaryDirectory() as d:
        raw = Path(d)

        def dying(r):
            if r == "1102":
                raise SourceError("net down")
            return tree()["get_districts"](r)

        try:
            run(raw, tree(get_districts=dying))
            assert False, "expected SourceError"
        except SourceError:
            pass
        calls = []

        def spy(k):
            calls.append(k)
            return tree()["get_villages"](k)

        counts, rows = run(raw, tree(get_provinces=boom, get_villages=spy))
        assert counts["skipped"] > 0
        assert sorted(calls) == ["1102010", "1201010"]  # only what the first run never reached
        assert sorted(rows) == sorted(all_rows()) and len(rows) == 17  # nothing lost or duplicated


def test_zero_villages_ok():
    with tempfile.TemporaryDirectory() as d:
        counts, rows = run(Path(d), tree(get_villages=lambda k: [] if k == "1101010" else tree()["get_villages"](k)))
        assert counts["zero_village_kec"] == 1 and counts["desa"] == 6, counts
        assert any(r[1] == "1101020001" for r in rows)  # sibling still fetched and passed through
        assert any(r[1] == "1102010003" for r in rows)  # later subtree too


def test_zero_regencies_fails():
    with tempfile.TemporaryDirectory() as d:
        t = tree(get_regencies=lambda p: [] if p == "12" else tree()["get_regencies"](p))
        try:
            run(Path(d), t)
            assert False, "expected SourceError"
        except SourceError as e:
            assert "12" in str(e), e
        assert not (Path(d) / "kab" / "12.json.gz").exists()  # an empty failure is never archived


def test_zero_districts_and_provinces_fail():
    cases = ((tree(get_districts=lambda r: [] if r == "1102" else tree()["get_districts"](r)), "1102"),
             (tree(get_provinces=lambda: []), "root"))
    for t, needle in cases:
        with tempfile.TemporaryDirectory() as d:
            try:
                run(Path(d), t)
                assert False, "expected SourceError"
            except SourceError as e:
                assert needle in str(e), e


def test_raw_written_only_after_parse():
    with tempfile.TemporaryDirectory() as d:
        raw = Path(d)

        def bad(r):
            if r == "1102":
                raise ShapeError("bad shape")
            return tree()["get_districts"](r)

        try:
            run(raw, tree(get_districts=bad))
            assert False, "expected ShapeError"
        except ShapeError:
            pass
        assert not (raw / "kec" / "1102.json.gz").exists()
        assert (raw / "kec" / "1101.json.gz").exists()  # earlier success kept
        assert not list(raw.rglob("*.tmp"))
        calls = []

        def spy(r):
            calls.append(r)
            return tree()["get_districts"](r)

        counts, rows = run(raw, tree(get_districts=spy))
        assert "1102" in calls and "1101" not in calls  # failed node retried, done node not
        assert counts["kec"] == 4 and (raw / "kec" / "1102.json.gz").exists()


def test_archive_roundtrip_rows_identical():
    with tempfile.TemporaryDirectory() as d:
        raw = Path(d)
        run(raw, tree())
        seen_none = False
        for level, key, live in (("prov", "_root", tree()["get_provinces"]()),
                                 ("kab", "11", tree()["get_regencies"]("11")),
                                 ("desa", "1102010", tree()["get_villages"]("1102010"))):
            with gzip.open(raw / level / f"{key}.json.gz", "rt", encoding="utf-8") as fh:
                stored = json.load(fh)
            assert [tuple(r) for r in stored] == live, (level, key)
            seen_none |= any(r[3] is None and r[4] is None for r in live)
        assert seen_none  # a None counterpart survives the archive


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
