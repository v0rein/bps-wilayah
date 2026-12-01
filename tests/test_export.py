import csv
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import duckdb

from bw.export import ATTRIBUTION, export, export_csv, main as export_main
from bw.store import TABLES

ATTR = ("Sumber: Badan Pusat Statistik (BPS), Sistem Informasi Geografis — Kode Relasi Wilayah. "
        "Bukan produk resmi BPS; tidak berafiliasi.")
ROWS = [  # deliberately out of order; one NULL counterpart; one name with comma and quotes
    ("desa", "3174091006", 'KEBON, "BARU"', "3174091006", "Kebon Baru", "3174091", "2025_1", "2025", "2026-12-01", "2026-12-02"),
    ("kab", "3174", "KOTA JAKARTA SELATAN", "3174", "Kota Jakarta Selatan", "31", "2025_1", "2025", "2026-12-01", "2026-12-02"),
    ("prov", "31", "DKI JAKARTA", "31", "DKI Jakarta", None, "2025_1", "2025", "2026-12-01", "2026-12-02"),
    ("kec", "3174091", "TEBET", None, None, "3174", "2025_1", "2025", "2026-12-01", "2026-12-01"),
    ("prov", "11", "ACEH", "11", "Aceh", None, "2025_1", "2025", "2026-12-01", "2026-12-02"),
]

def _r(level, bps, kmd, parent):
    return (level, bps, "N" + bps, kmd, None if kmd is None else "n" + kmd, parent, "2025_1", "2025", "2026-12-01", "2026-12-02")

MULTI = [  # BPS 94 holds a village whose Kemendagri code starts 91 (Papua remap) and one with NULL kmd
    _r("prov", "11", "11", None), _r("prov", "12", "12", None), _r("prov", "94", "94", None),
    _r("kab", "1101", "1101", "11"), _r("kec", "1101010", "1101010", "1101"),
    _r("desa", "1101010001", "1101010001", "1101010"), _r("desa", "1101010002", "1101010002", "1101010"),
    _r("desa", "1201010001", None, "1201010"),
    _r("desa", "9401010001", "9101010001", "9401010"), _r("desa", "9401010002", "9401010002", "9401010"),
    _r("desa", "9401010003", None, "9401010"),
]

def fresh(rows=ROWS):
    con = duckdb.connect(":memory:")
    con.execute(TABLES["bridge"])
    for r in rows:
        con.execute("INSERT INTO bridge VALUES (?,?,?,?,?,?,?,?,?,?)", r)
    return con

def run(rows=ROWS):
    tmp = tempfile.TemporaryDirectory()
    out = Path(tmp.name) / "out"
    export(fresh(rows), out)
    return tmp, out

def load(out, name):
    return json.loads((out / name).read_text(encoding="utf-8"))

def test_index_has_attribution():
    assert ATTRIBUTION == ATTR
    tmp, out = run()
    with tmp:
        assert load(out, "index.json")["attribution"] == ATTR

def test_index_counts_and_period():
    tmp, out = run()
    with tmp:
        i = load(out, "index.json")
        assert i["counts"] == {"prov": 2, "kab": 1, "kec": 1, "desa": 1}, i["counts"]
        assert i["no_counterpart"] == 1
        assert (i["periode_bps"], i["periode_kmd"], i["updated"]) == ("2025_1", "2025", "2026-12-02")
        assert set(i["downloads"]) == {"bridge.parquet", "bridge.csv", "run_log.parquet"}
        assert i["downloads"]["bridge.csv"] == "https://github.com/v0rein/bps-wilayah/releases/download/data/bridge.csv"

def test_upper_compact_and_valid():
    tmp, out = run()
    with tmp:
        text = (out / "upper.json").read_text(encoding="utf-8")
        assert ", " not in text and ": " not in text
        assert "\\u" not in text  # ensure_ascii=False
        rows = json.loads(text)
        assert len(rows) == 4 and all(len(r) == 6 for r in rows)
        tebet = next(r for r in rows if r[1] == "3174091")
        assert tebet == ["kec", "3174091", "TEBET", None, None, "3174"], tebet
        assert "null" in text

def test_desa_compact_and_valid():
    tmp, out = run()
    with tmp:
        text = (out / "desa" / "31.json").read_text(encoding="utf-8")
        # the only ", " allowed is inside the one name that contains it
        assert text.replace('KEBON, \\"BARU\\"', "").count(", ") == 0 and ": " not in text
        assert "\\u" not in text
        assert json.loads(text) == [["desa", "3174091006", 'KEBON, "BARU"', "3174091006", "Kebon Baru", "3174091"]]

def test_upper_ordered():
    tmp, out = run()
    with tmp:
        keys = [(r[0], r[1]) for r in load(out, "upper.json")]
        assert keys == [("prov", "11"), ("prov", "31"), ("kab", "3174"), ("kec", "3174091")], keys

def test_upper_has_no_villages():
    tmp, out = run(MULTI)
    with tmp:
        rows = load(out, "upper.json")
        assert rows and {r[0] for r in rows} <= {"prov", "kab", "kec"}, {r[0] for r in rows}

def test_desa_sharded_by_bps_prov():
    tmp, out = run(MULTI)
    with tmp:
        seen = []
        for f in sorted((out / "desa").glob("*.json")):
            rows = json.loads(f.read_text(encoding="utf-8"))
            assert rows and all(r[0] == "desa" and r[1].startswith(f.stem) for r in rows), f.name
            seen += [r[1] for r in rows]
        assert sorted(seen) == sorted(r[1] for r in MULTI if r[0] == "desa")  # each village exactly once
        shards = load(out, "index.json")["shards"]
        assert sum(s["rows"] for s in shards.values()) == load(out, "index.json")["counts"]["desa"]

def test_index_shards_match_files():
    tmp, out = run(MULTI)
    with tmp:
        shards = load(out, "index.json")["shards"]
        assert set(shards) == {"11", "12", "94"}, set(shards)
        for p, s in shards.items():
            assert s["file"] == f"desa/{p}.json" and (out / s["file"]).is_file()
            assert s["rows"] == len(load(out, s["file"]))
        assert {f.name for f in (out / "desa").iterdir()} == {Path(s["file"]).name for s in shards.values()}

def test_kmd_prov_handles_papua_remap():
    tmp, out = run(MULTI)
    with tmp:
        shards = load(out, "index.json")["shards"]
        assert shards["94"]["kmd_prov"] == ["91", "94"], shards["94"]  # NULL kode_kmd village excluded
        assert shards["11"]["kmd_prov"] == ["11"]
        assert shards["12"]["kmd_prov"] == []  # only NULL kode_kmd

def test_stale_shard_removed():
    tmp, out = run(MULTI)
    with tmp:
        assert (out / "desa" / "12.json").is_file()
        export(fresh([r for r in MULTI if r[1][:2] != "12"]), out)
        assert not (out / "desa" / "12.json").exists()
        assert "12" not in load(out, "index.json")["shards"]
        assert (out / "desa" / "11.json").is_file()

def test_no_regions_json():
    tmp, out = run()
    with tmp:
        assert not (out / "regions.json").exists()

def test_export_requires_bridge():
    with tempfile.TemporaryDirectory() as d:
        try:
            export(duckdb.connect(":memory:"), Path(d) / "out")
            assert False, "export succeeded without bridge"
        except RuntimeError as e:
            assert "bridge" in str(e)
        assert not (Path(d) / "out").exists()

def test_export_refuses_empty():
    with tempfile.TemporaryDirectory() as d:
        try:
            export(fresh([]), Path(d) / "out")
            assert False, "export succeeded on empty bridge"
        except RuntimeError as e:
            assert "empty" in str(e)
        assert not (Path(d) / "out").exists()

def test_export_csv_has_header_and_rows():
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "bridge.csv"
        export_csv(fresh(), p)
        rows = list(csv.reader(p.open(encoding="utf-8", newline="")))
        assert rows[0] == ["level", "kode_bps", "nama_bps", "kode_kmd", "nama_kmd", "parent_bps",
                           "periode_bps", "periode_kmd", "first_seen", "last_seen"], rows[0]
        assert len(rows) == 6
        assert rows[-1][2] == 'KEBON, "BARU"', rows[-1]

def test_atomic_no_tmp_left():
    tmp, out = run()
    with tmp:
        export_csv(fresh(), out / "bridge.csv")
        assert sorted(p.name for p in out.iterdir()) == ["bridge.csv", "desa", "index.json", "upper.json"]

def test_main_missing_parquet_exits_nonzero():
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "out"
        try:
            export_main(["--state", str(Path(d) / "state"), "--out", str(out)])
            assert False, "main succeeded with a missing parquet"
        except SystemExit as e:
            assert e.code not in (0, None) and "bridge.parquet" in str(e.code), e.code
        assert not out.exists()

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
