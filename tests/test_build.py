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
    kmd = None if int(code) % 2 else code[:source._KMD_LEN[level]]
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

def dotted(code):
    """BPS sends Kemendagri codes dotted 2.2.2.4: 3174091006 -> 31.74.09.1006."""
    return ".".join(p for p in (code[:2], code[2:4], code[4:6], code[6:]) if p)

def body_of(rows):
    """What BPS would send for these rows: dotted codes, a stray nama_pum on empty-counterpart rows."""
    return json.dumps([{"kode_bps": r[1], "nama_bps": r[2], "kode_pum": dotted(r[3]) if r[3] else "",
                        "nama_pum": r[4] if r[3] else "STRAY"} for r in rows]).encode()

_KEY = {"prov": "get_provinces", "kab": "get_regencies", "kec": "get_districts", "desa": "get_villages"}

def fake_fetch(t):
    """source.fetch_node stand-in built from a tree of per-level row factories."""
    def fetch_node(level, parent):
        fn = t[_KEY[level]]
        raw = body_of(fn() if level == "prov" else fn(parent))
        return raw, source.parse_node(raw, level, parent)
    return fetch_node

@contextlib.contextmanager
def patched(fn):
    old = source.fetch_node
    source.fetch_node = fn
    try:
        yield
    finally:
        source.fetch_node = old

def run(raw, t, **kw):
    got = []
    with patched(t if callable(t) else fake_fetch(t)):
        counts = build.walk(raw, T1, got.append, **kw)
    return counts, [r for batch in got for r in batch]

def no_fetch(level, parent):
    raise AssertionError(f"refetched an archived node: {level} {parent}")

def arch(raw, level, key):
    return Path(raw) / source.PERIODE_BPS / level / f"{key}.json.gz"

def put(raw, level, key, body):
    f = arch(raw, level, key)
    f.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(f, "wb") as fh:
        fh.write(body)
    return f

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
        assert counts == {"prov": 2, "kab": 3, "kec": 4, "desa": 8, "skipped": 0, "zero_village_kec": 0,
                      "zero_village_kec_codes": [], "no_counterpart": 8, "no_counterpart_detail": [],
                      "conflicts": 0, "conflicts_detail": [], "duplicate_rows": 0}, counts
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
        c2, rows2 = run(raw, no_fetch)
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
        assert not arch(d, "kab", "12").exists()  # an empty failure is never archived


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
        assert not arch(raw, "kec", "1102").exists()
        assert arch(raw, "kec", "1101").exists()  # earlier success kept
        assert not list(raw.rglob("*.tmp"))
        calls = []

        def spy(r):
            calls.append(r)
            return tree()["get_districts"](r)

        counts, rows = run(raw, tree(get_districts=spy))
        assert "1102" in calls and "1101" not in calls  # failed node retried, done node not
        assert counts["kec"] == 4 and arch(raw, "kec", "1102").exists()


def test_archive_roundtrip_rows_identical():
    with tempfile.TemporaryDirectory() as d:
        raw = Path(d)
        run(raw, tree())
        seen_none = False
        for level, key, parent, live in (("prov", "_root", None, tree()["get_provinces"]()),
                                         ("kab", "11", "11", tree()["get_regencies"]("11")),
                                         ("desa", "1102010", "1102010", tree()["get_villages"]("1102010"))):
            with gzip.open(arch(raw, level, key), "rb") as fh:
                stored = fh.read()
            assert source.parse_node(stored, level, parent) == live, (level, key)
            seen_none |= any(r[3] is None and r[4] is None for r in live)
        assert seen_none  # a None counterpart survives the archive

def test_archive_holds_raw_bytes():
    body = (b'[{"kode_bps":"3171010001","nama_bps":" CIPEDAK\\n","kode_pum":"31.74.09.1006",'
            b'"nama_pum":"CIPEDAK"},{"kode_bps":"3171010002","nama_bps":"X","kode_pum":"","nama_pum":"STRAY"}]')
    bodies = {"prov": b'[{"kode_bps":"31","nama_bps":"DKI","kode_pum":"31","nama_pum":"DKI"}]',
              "kab": b'[{"kode_bps":"3171","nama_bps":"K","kode_pum":"31.74"}]',
              "kec": b'[{"kode_bps":"3171010","nama_bps":"C","kode_pum":"31.74.09"}]',
              "desa": body}

    def fetch_node(level, parent):
        return bodies[level], source.parse_node(bodies[level], level, parent)

    with tempfile.TemporaryDirectory() as d:
        run(Path(d), fetch_node)
        with gzip.open(arch(d, "desa", "3171010"), "rb") as fh:
            stored = fh.read()
        assert stored == body, stored  # verbatim: dotted code, padded name, stray nama_pum all intact
        assert json.loads(stored)[0]["kode_pum"] == "31.74.09.1006"
        assert json.loads(stored)[1]["nama_pum"] == "STRAY"
        assert not list(Path(d).rglob("*.tmp"))

def test_resume_reparses_with_current_parser():
    body = b'[{"kode_bps":"1101010001","nama_bps":"  A\\n B ","kode_pum":"11.01.01.0001","nama_pum":"AA"}]'
    with tempfile.TemporaryDirectory() as d:
        raw = Path(d)
        run(raw, tree())
        put(raw, "desa", "1101010", body)  # swap one archived node for a hand-made raw response
        _, rows = run(raw, no_fetch)
        want = source.parse_node(body, "desa", "1101010")
        assert want == [("desa", "1101010001", "A B", "1101010001", "AA", "1101010")], want
        assert [r for r in rows if r[5] == "1101010"] == want
        # a parser change takes effect on old archives without refetching
        real = source.parse_node
        source.parse_node = lambda b, level, parent: [r[:2] + (r[2].lower(),) + r[3:] for r in real(b, level, parent)]
        try:
            _, rows2 = run(raw, no_fetch)
        finally:
            source.parse_node = real
        assert any(r[1] == "1101010001" and r[2] == "a b" for r in rows2), rows2

def test_resume_bad_kmd_names_region_and_file():
    with tempfile.TemporaryDirectory() as d:
        raw = Path(d)
        run(raw, tree())
        f = put(raw, "kab", "11", b'[{"kode_bps":"1101","nama_bps":"SIMEULUE","kode_pum":"11.01.99","nama_pum":"X"}]')
        try:
            run(raw, no_fetch)
            assert False, "expected ShapeError"
        except ShapeError as e:
            assert "1101" in str(e) and "SIMEULUE" in str(e) and str(f) in str(e), e

def test_corrupt_archive_raises():
    good = gzip.compress(b"[]")
    cases = {"garbage": b"not gzip at all", "truncated": good[:-6],
             "not json": gzip.compress(b"\xff\xfe nope"), "wrong shape": gzip.compress(b'{"a":1}')}
    for name, content in cases.items():
        with tempfile.TemporaryDirectory() as d:
            raw = Path(d)
            run(raw, tree())
            f = arch(raw, "kab", "11")
            f.write_bytes(content)
            calls = []
            real = fake_fetch(tree())

            def spy(level, parent):
                calls.append((level, parent))
                return real(level, parent)

            try:
                run(raw, spy)
                assert False, f"{name}: expected SourceError"
            except SourceError as e:
                assert str(f) in str(e), (name, e)
            assert ("kab", "11") not in calls, name  # raised, did not silently refetch
            assert f.read_bytes() == content  # and did not overwrite it

def test_zero_village_codes_listed():
    t = tree(get_villages=lambda k: [] if k in ("1101010", "1201010") else tree()["get_villages"](k))
    with tempfile.TemporaryDirectory() as d:
        counts, _ = run(Path(d), t)
        assert counts["zero_village_kec"] == 2 and counts["zero_village_kec_codes"] == ["1101010", "1201010"], counts
        counts2, _ = run(Path(d), no_fetch)  # resume reports the same
        assert counts2["zero_village_kec_codes"] == ["1101010", "1201010"], counts2
    old = build.MAX_ZERO_CODES
    build.MAX_ZERO_CODES = 1
    try:
        with tempfile.TemporaryDirectory() as d:
            counts, _ = run(Path(d), t)
        assert counts["zero_village_kec"] == 2 and counts["zero_village_kec_codes"] == ["1101010"], counts
    finally:
        build.MAX_ZERO_CODES = old

def test_walk_max_level_kec():
    with tempfile.TemporaryDirectory() as d:
        counts, rows = run(Path(d), tree(get_villages=boom), max_level="kec")
        assert (counts["prov"], counts["kab"], counts["kec"], counts["desa"]) == (2, 3, 4, 0), counts
        assert {r[0] for r in rows} == {"prov", "kab", "kec"}
        assert not (Path(d) / source.PERIODE_BPS / "desa").exists()

def test_walk_refetch_ignores_archive():
    with tempfile.TemporaryDirectory() as d:
        raw = Path(d)
        run(raw, tree())
        calls = []
        real = fake_fetch(tree())

        def spy(level, parent):
            calls.append(level)
            return real(level, parent)

        got = []
        with patched(spy):
            counts = build.walk(raw, T1, got.append, refetch=True)
        assert len(calls) == N_NODES and counts["skipped"] == 0, (len(calls), counts)
        # swapped body is replaced by the fresh fetch
        put(raw, "kab", "11", b'[{"kode_bps":"1101","nama_bps":"OLD","kode_pum":"11.01"}]')
        with patched(real):
            build.walk(raw, T1, lambda r: None, refetch=True)
        with gzip.open(arch(raw, "kab", "11"), "rb") as fh:
            assert b"OLD" not in fh.read()
        assert not list(raw.rglob("*.tmp"))

# --- truncated regency codes ("33.1" for 33.10), repaired from kecamatan --------------------------

def short_tree(kab_raw="33.1", kecs=("33.10.01", "33.10.02"), other=None):
    """prov 33 -> kab 3310 (BPS sent kab_raw) [+ optional 'other' (kode_bps, kode_pum) sibling] -> kecs."""
    kabs = [{"kode_bps": "3310", "nama_bps": "KLATEN", "kode_pum": kab_raw, "nama_pum": "KAB. KLATEN"}]
    if other:
        kabs.append({"kode_bps": other[0], "nama_bps": "OTHER", "kode_pum": other[1], "nama_pum": "OTHER"})
    kids = {"3310": [{"kode_bps": f"3310{i:03d}", "nama_bps": f"KEC{i}", "kode_pum": c, "nama_pum": f"K{i}"}
                     for i, c in enumerate(kecs, 1)]}
    if other:
        kids[other[0]] = [{"kode_bps": other[0] + "001", "nama_bps": "OKEC", "kode_pum": "33.99.01", "nama_pum": "O"}]
    bodies = {("prov", None): [{"kode_bps": "33", "nama_bps": "JATENG", "kode_pum": "33", "nama_pum": "JATENG"}],
              ("kab", "33"): kabs}

    def fetch_node(level, parent):
        if level == "desa":  # one village under the first kecamatan, none elsewhere
            payload = [{"kode_bps": "3310001001", "nama_bps": "DESA", "kode_pum": "33.10.01.1001", "nama_pum": "D"}]                 if parent == "3310001" else []
            raw = json.dumps(payload).encode()
            return raw, source.parse_node(raw, level, parent)
        payload = bodies[(level, parent)] if (level, parent) in bodies else kids.get(parent, [])
        raw = json.dumps(payload).encode()
        return raw, source.parse_node(raw, level, parent)
    return fetch_node

def test_repair_from_children():
    with tempfile.TemporaryDirectory() as d:
        counts, rows = run(Path(d), short_tree())
        kab = [r for r in rows if r[0] == "kab"]
        assert kab == [("kab", "3310", "KLATEN", "3310", "KAB. KLATEN", "33")], kab  # once, corrected, never NULL
        assert counts["repaired"] == 1, counts
        assert counts["repaired_detail"] == [{"kode_bps": "3310", "nama_bps": "KLATEN", "raw": "33.1",
                                              "derived": "3310"}], counts

def test_repair_children_disagree_fails():
    with tempfile.TemporaryDirectory() as d:
        try:
            run(Path(d), short_tree(kecs=("33.10.01", "33.20.01")))
            assert False, "expected SourceError"
        except SourceError as e:
            m = str(e)
            assert "3310" in m and "KLATEN" in m and "33.1" in m and "3320" in m, m

def test_repair_no_children_fails():
    with tempfile.TemporaryDirectory() as d:
        try:
            run(Path(d), short_tree(kecs=()))
            assert False, "expected SourceError"
        except SourceError as e:
            assert "3310" in str(e) and "zero kec" in str(e), e  # the zero-children rule names the node

def test_repair_collision_fails():
    with tempfile.TemporaryDirectory() as d:
        try:
            run(Path(d), short_tree(other=("3399", "33.10")))  # a sibling already owns 3310
            assert False, "expected SourceError"
        except SourceError as e:
            m = str(e)
            assert "3310" in m and "KLATEN" in m and "33.1" in m and "already used" in m, m

def test_repair_on_resume():
    with tempfile.TemporaryDirectory() as d:
        raw = Path(d)
        c1, rows1 = run(raw, short_tree())
        c2, rows2 = run(raw, no_fetch)
        assert c2["skipped"] > 0 and c2["repaired"] == 1, c2
        assert c2["repaired_detail"] == c1["repaired_detail"]
        assert ("kab", "3310", "KLATEN", "3310", "KAB. KLATEN", "33") in rows2

def test_genuine_null_not_repaired():
    with tempfile.TemporaryDirectory() as d:
        counts, rows = run(Path(d), short_tree(kab_raw=""))
        assert counts.get("repaired", 0) == 0 and "repaired_detail" not in counts, counts
        (kab,) = [r for r in rows if r[0] == "kab"]
        assert kab[3] is None and kab[4] is None, kab  # still NULL, run did not fail

def test_repair_needs_kecamatan_level():
    with tempfile.TemporaryDirectory() as d:
        try:
            run(Path(d), short_tree(), max_level="kab")
            assert False, "expected SourceError"
        except SourceError as e:
            assert "3310" in str(e), e

def multi_tree(provs):
    """provs: [(prov_code, [(kab_bps, raw kab kode_pum, [kecamatan kode_pum, ...]), ...]), ...] in walk order."""
    kabs = {pc: [{"kode_bps": k, "nama_bps": f"KAB{k}", "kode_pum": raw, "nama_pum": f"NK{k}"} for k, raw, _ in ks]
            for pc, ks in provs}
    kecs = {k: [{"kode_bps": f"{k}{i:03d}", "nama_bps": f"KEC{k}{i}", "kode_pum": c, "nama_pum": f"K{i}"}
                for i, c in enumerate(cs, 1)] for _, ks in provs for k, _, cs in ks}

    def fetch_node(level, parent):
        if level == "prov":
            payload = [{"kode_bps": pc, "nama_bps": f"P{pc}", "kode_pum": pc, "nama_pum": f"P{pc}"} for pc, _ in provs]
        elif level == "kab":
            payload = kabs[parent]
        elif level == "kec":
            payload = kecs[parent]
        else:
            payload = []
        raw = json.dumps(payload).encode()
        return raw, source.parse_node(raw, level, parent)
    return fetch_node

def test_repair_emitted_once():
    with tempfile.TemporaryDirectory() as d:
        _, rows = run(Path(d), short_tree(other=("3399", "33.99")))
        mine = [r for r in rows if r[:2] == ("kab", "3310")]
        assert mine == [("kab", "3310", "KLATEN", "3310", "KAB. KLATEN", "33")], mine  # once, with the code
        assert any(r[:2] == ("kab", "3399") and r[3] == "3399" for r in rows)  # a plain sibling still goes out

def test_cross_province_collision_fails():
    # the plain kab comes in a LATER province than the repaired one: only a whole-walk check sees it
    later = multi_tree([("33", [("3310", "33.1", ["33.10.01"])]), ("34", [("3410", "33.10", ["34.10.01"])])])
    earlier = multi_tree([("34", [("3410", "33.10", ["34.10.01"])]), ("33", [("3310", "33.1", ["33.10.01"])])])
    for fetch in (later, earlier):
        with tempfile.TemporaryDirectory() as d:
            try:
                run(Path(d), fetch)
                assert False, "expected SourceError"
            except SourceError as e:
                m = str(e)
                assert "3310" in m and "3410" in m and "already used" in m, m

def test_two_pending_siblings_same_code_fails():
    t = multi_tree([("33", [("3310", "33.1", ["33.10.01"]), ("3311", "33.1", ["33.10.02"])])])
    with tempfile.TemporaryDirectory() as d:
        try:
            run(Path(d), t)
            assert False, "expected SourceError"
        except SourceError as e:
            m = str(e)
            assert "3310" in m and "3311" in m and "already used" in m, m

def test_repair_inconsistent_prefix_fails():
    with tempfile.TemporaryDirectory() as d:
        try:
            run(Path(d), short_tree(kecs=("33.15.01", "33.15.02")))  # raw 33.1 can only be 33.10
            assert False, "expected SourceError"
        except SourceError as e:
            m = str(e)
            assert "3310" in m and "KLATEN" in m and "33.1" in m and "3315" in m, m

def test_repair_partial_children_null():
    # Chosen: NULL-code kecamatan are ignored, the non-null ones must unanimously agree. A kecamatan
    # can lack a Kemendagri counterpart without making the regency's code unprovable. All-NULL fails.
    with tempfile.TemporaryDirectory() as d:
        _, rows = run(Path(d), short_tree(kecs=("33.10.01", "", "33.10.03")))
        assert ("kab", "3310", "KLATEN", "3310", "KAB. KLATEN", "33") in rows
    with tempfile.TemporaryDirectory() as d:
        try:
            run(Path(d), short_tree(kecs=("", "")))
            assert False, "expected SourceError"
        except SourceError as e:
            assert "3310" in str(e) and "no kecamatan" in str(e), e
    with tempfile.TemporaryDirectory() as d:
        try:
            run(Path(d), short_tree(kecs=("33.10.01", "", "33.15.03")))  # the non-null ones still must agree
            assert False, "expected SourceError"
        except SourceError as e:
            assert "3315" in str(e), e

def test_repair_whitespace_raw():
    with tempfile.TemporaryDirectory() as d:
        counts, rows = run(Path(d), short_tree(kab_raw=" 33.1 "))
        assert ("kab", "3310", "KLATEN", "3310", "KAB. KLATEN", "33") in rows
        assert counts["repaired"] == 1, counts

def zero_tree(kab_raw="0", desa_raw="0"):
    """prov 33 -> kab 3310 -> kec 3310001 (33.10.01) -> desas: one normal, one with a zero placeholder.
    kab_raw is what BPS sent for the regency; a placeholder there must stay NULL even though the
    kecamatan would prove '3310'."""
    def d(code, pum, nama_pum):
        return {"kode_bps": code, "nama_bps": f"D{code}", "kode_pum": pum, "nama_pum": nama_pum}
    bodies = {("prov", None): [{"kode_bps": "33", "nama_bps": "JATENG", "kode_pum": "33", "nama_pum": "JATENG"}],
              ("kab", "33"): [{"kode_bps": "3310", "nama_bps": "KLATEN", "kode_pum": kab_raw, "nama_pum": "0"}],
              ("kec", "3310"): [{"kode_bps": "3310001", "nama_bps": "KEC1", "kode_pum": "33.10.01", "nama_pum": "K1"}],
              ("desa", "3310001"): [d("3310001001", "33.10.01.1001", "OK"), d("3310001002", desa_raw, "0")]}

    def fetch_node(level, parent):
        raw = json.dumps(bodies[(level, parent)]).encode()
        return raw, source.parse_node(raw, level, parent)
    return fetch_node

def test_zero_placeholder_counted_not_repaired():
    with tempfile.TemporaryDirectory() as d:
        counts, rows = run(Path(d), zero_tree())
        desa = {r[1]: r for r in rows if r[0] == "desa"}
        assert desa["3310001001"][3] == "3310011001", desa
        assert desa["3310001002"] == ("desa", "3310001002", "D3310001002", None, None, "3310001"), desa
        (kab,) = [r for r in rows if r[0] == "kab"]
        assert kab == ("kab", "3310", "KLATEN", None, None, "33"), kab  # kecamatan say 3310; placeholder wins
        assert counts.get("repaired", 0) == 0 and "repaired_detail" not in counts, counts
        assert counts["no_counterpart"] == 2, counts
        assert counts["no_counterpart_detail"] == [
            {"level": "kab", "kode_bps": "3310", "nama_bps": "KLATEN", "raw": "0"},
            {"level": "desa", "kode_bps": "3310001002", "nama_bps": "D3310001002", "raw": "0"}], counts
        # resume replays the archive and reports the same
        c2, rows2 = run(Path(d), no_fetch)
        assert c2["no_counterpart"] == 2 and c2["no_counterpart_detail"] == counts["no_counterpart_detail"], c2
        assert sorted(rows2) == sorted(rows)
    with tempfile.TemporaryDirectory() as d:  # a plain empty string is NULL and counted, but not "detail"
        counts, rows = run(Path(d), zero_tree(kab_raw="", desa_raw=""))
        assert counts["no_counterpart"] == 2 and counts["no_counterpart_detail"] == [], counts

# --- conflicting / repeated duplicate codes ----------------------------------------------------------

def dup_tree(extra=(), n_desa=0, repeat=None):
    """prov 11 -> kab 1107 -> kec 1107080 -> desa. The village body holds `extra` raw items (kode_bps,
    kode_pum, nama_pum) on top of n_desa distinct plain villages, so tests set the conflict fraction."""
    def d(code, pum, nama_pum, nama="BLANG GEUNANG"):
        return {"kode_bps": code, "nama_bps": nama, "kode_pum": pum, "nama_pum": nama_pum}
    plain = [d(f"{2000000000 + i:010d}", f"11.05.02.{2100 + i}", f"P{i}", f"V{i}")
             for i in range(n_desa)]
    bodies = {("prov", None): [{"kode_bps": "11", "nama_bps": "ACEH", "kode_pum": "11", "nama_pum": "ACEH"}],
              ("kab", "11"): [{"kode_bps": "1107", "nama_bps": "K", "kode_pum": "11.05", "nama_pum": "K"}],
              ("kec", "1107"): [{"kode_bps": "1107080", "nama_bps": "KEC", "kode_pum": "11.05.02", "nama_pum": "KEC"}],
              ("desa", "1107080"): plain + [d(*e) for e in extra]}

    def fetch_node(level, parent):
        raw = json.dumps(bodies[(level, parent)]).encode()
        return raw, source.parse_node(raw, level, parent)
    return fetch_node

CONFLICT = (("1107080042", "11.05.02.2021", "BLANG GEUNANG"), ("1107080042", "11.05.02.2062", "BATU JAYA"))

def test_conflict_counted_and_detailed():
    with tempfile.TemporaryDirectory() as d:
        counts, rows = run(Path(d), dup_tree(CONFLICT, n_desa=300))
        assert counts["conflicts"] == 1 and counts["duplicate_rows"] == 0, counts
        assert counts["conflicts_detail"] == [{"level": "desa", "kode_bps": "1107080042", "nama_bps": "BLANG GEUNANG",
                                               "candidates": ["11.05.02.2021", "11.05.02.2062"]}], counts
        assert counts["desa"] == 301 and "conflicts_by_level" not in counts, counts
        mine = [r for r in rows if r[1] == "1107080042"]
        assert mine == [("desa", "1107080042", "BLANG GEUNANG", None, None, "1107080")], mine  # once, unmapped
        assert len({(r[0], r[1]) for r in rows}) == len(rows)
        assert counts["no_counterpart"] == 1, counts  # published as a counterpart-less row

def test_conflict_threshold_fails():
    many = [(f"11070801{i:02d}", c, n) for i in range(2) for c, n in (("11.05.02.2021", "A"), ("11.05.02.2062", "B"))]
    with tempfile.TemporaryDirectory() as d:
        try:  # 2 conflicts in 100 villages = 2%
            run(Path(d), dup_tree(many, n_desa=98))
            assert False, "expected SourceError"
        except SourceError as e:
            m = str(e)
            assert "desa" in m and "2" in m and "2.0000%" in m and "0.50%" in m, m
    old = build.CONFLICT_MAX_FRACTION
    build.CONFLICT_MAX_FRACTION = 0.5
    try:
        with tempfile.TemporaryDirectory() as d:
            counts, _ = run(Path(d), dup_tree(many, n_desa=98))
        assert counts["conflicts"] == 2, counts
    finally:
        build.CONFLICT_MAX_FRACTION = old

def test_conflict_under_threshold_ok():
    with tempfile.TemporaryDirectory() as d:
        counts, rows = run(Path(d), dup_tree(CONFLICT, n_desa=999))  # 1 / 1000 = 0.1% < 0.5%
        assert counts["conflicts"] == 1 and counts["desa"] == 1000, counts
        assert len(rows) == 1 + 1 + 1 + 1000

def test_conflict_on_resume():
    with tempfile.TemporaryDirectory() as d:
        raw = Path(d)
        c1, rows1 = run(raw, dup_tree(CONFLICT, n_desa=300))
        c2, rows2 = run(raw, no_fetch)
        assert c2["skipped"] > 0 and c2["conflicts"] == 1, c2
        assert c2["conflicts_detail"] == c1["conflicts_detail"] and c2["duplicate_rows"] == 0
        assert sorted(rows2) == sorted(rows1)
        with gzip.open(arch(raw, "desa", "1107080"), "rb") as fh:  # archive stays verbatim: both candidates
            body = fh.read()
        assert b"11.05.02.2021" in body and b"11.05.02.2062" in body

def test_identical_duplicate_not_a_conflict():
    same = (("1107080042", "11.05.02.2021", "BLANG GEUNANG"),) * 2
    with tempfile.TemporaryDirectory() as d:
        counts, rows = run(Path(d), dup_tree(same, n_desa=10))
        assert counts["conflicts"] == 0 and counts["conflicts_detail"] == [], counts
        assert counts["duplicate_rows"] == 1 and counts["desa"] == 11, counts
        mine = [r for r in rows if r[1] == "1107080042"]
        assert mine == [("desa", "1107080042", "BLANG GEUNANG", "1105022021", "BLANG GEUNANG", "1107080")], mine
        c2, _ = run(Path(d), no_fetch)  # resume reports the same
        assert c2["duplicate_rows"] == 1 and c2["conflicts"] == 0, c2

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
