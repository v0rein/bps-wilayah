import ssl
import json
import sys
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from bw import source
from bw.source import ShapeError, SourceError, norm_kmd, parse_list

FX = Path(__file__).parent / "fixtures"


def load(name):
    return json.loads((FX / name).read_text(encoding="utf-8"))


def raises_shape(fn, *args):
    try:
        fn(*args)
    except ShapeError:
        return
    raise AssertionError(f"expected ShapeError: {args!r}")


def test_norm_kmd():
    assert norm_kmd("31.74.09.1006", "desa") == "3174091006"
    assert norm_kmd(" 31.74 ", "kab") == "3174"
    assert norm_kmd("11", "prov") == "11"
    assert norm_kmd("31.74.09", "kec") == "317409"
    assert norm_kmd("", "kab") is None and norm_kmd(None, "kab") is None
    assert norm_kmd("  ", "kab") is None
    for bad in [("31.74.09", "desa"), ("317", "kab"), ("3174", "prov")]:  # wrong length for level
        raises_shape(norm_kmd, *bad)


def test_norm_kmd_short_tail_tolerated():
    assert norm_kmd("11.1", "kab", tolerate_short_tail=True) is None
    raises_shape(norm_kmd, "11.1", "kab")  # strict by default
    for lvl in ("kec", "desa", "prov"):  # only regencies show the defect
        raises_shape(norm_kmd, "11.1", lvl, True)
    assert norm_kmd("11.10", "kab", tolerate_short_tail=True) == "1110"  # a full tail is untouched
    for bad in ("11.123", "1.1", "11.A", "111"):  # every other malformed value still raises
        raises_shape(norm_kmd, bad, "kab", True)
    (row,) = parse_list([{"kode_bps": "3310", "nama_bps": "KLATEN", "kode_pum": "33.1", "nama_pum": "KLATEN"}],
                        "kab", "33", tolerate_short_tail=True)
    assert row == ("kab", "3310", "KLATEN", None, None, "33"), row
    raises_shape(parse_list, [{"kode_bps": "3310", "nama_bps": "K", "kode_pum": "33.1"}], "kab", "33")

def test_norm_kmd_zero_placeholder_is_absent():
    for lvl in ("prov", "kab", "kec", "desa"):
        for tol in (False, True):
            for z in ("0", "0.0", "00", " 0 ", "00.00.00.0000"):
                assert norm_kmd(z, lvl, tolerate_short_tail=tol) is None, (z, lvl, tol)
    assert norm_kmd("31.74.09.1006", "desa", True) == "3174091006"  # a real code still parses
    assert norm_kmd("11.1", "kab", True) is None and norm_kmd("10", "prov") == "10"  # '10' is not all zeros
    for bad in (("10.0", "desa"), ("0.1", "kab"), ("00A", "kab"), ("3174", "desa"), ("0A", "prov")):
        raises_shape(norm_kmd, *bad)  # non-zero malformed still raises
    (row,) = parse_list([{"kode_bps": "1102043010", "nama_bps": "SILAKAR UDANG", "kode_pum": "0", "nama_pum": "0"}],
                        "desa", "1102043")
    assert row == ("desa", "1102043010", "SILAKAR UDANG", None, None, "1102043"), row
    raw = json.dumps([{"kode_bps": "3310", "nama_bps": "K", "kode_pum": "0", "nama_pum": "0"},
                      {"kode_bps": "3311", "nama_bps": "S", "kode_pum": "0.0", "nama_pum": "0"},
                      {"kode_bps": "3312", "nama_bps": "X", "kode_pum": "", "nama_pum": "0"},
                      {"kode_bps": "3313", "nama_bps": "Y", "kode_pum": "33.1", "nama_pum": "Y"}]).encode()
    assert source.short_tail_codes(raw, "kab") == {"3313": "33.1"}  # zero rows are not pending repair
    assert source.placeholder_codes(raw, "kab") == {"3310": "0", "3311": "0.0"}  # '' is not a placeholder
    assert source.parse_node(raw, "kab", "33")[0][3] is None

def test_short_tail_codes():
    raw = json.dumps([{"kode_bps": "3310", "nama_bps": "KLATEN", "kode_pum": "33.1", "nama_pum": "KAB.\nKLATEN"},
                      {"kode_bps": "3311", "nama_bps": "SUKOHARJO", "kode_pum": "33.11", "nama_pum": "SUKOHARJO"},
                      {"kode_bps": "3312", "nama_bps": "X", "kode_pum": "", "nama_pum": "STRAY"}]).encode()
    assert source.short_tail_codes(raw, "kab") == {"3310": "33.1"}
    assert source.short_tail_names(raw, "kab") == {"3310": "KAB. KLATEN"}
    assert source.short_tail_codes(raw, "kec") == {}
    rows = source.parse_node(raw, "kab", "33")
    assert [r[3] for r in rows] == [None, "3311", None]

def test_non_digit_kmd_raises():
    for bad in [("31.7A", "kab"), ("31-74", "kab"), ("31.74.09.10O6", "desa")]:
        raises_shape(norm_kmd, *bad)
    bad_item = [{"kode_bps": "3171", "nama_bps": "X", "kode_pum": "31.7A", "nama_pum": "Y"}]
    raises_shape(parse_list, bad_item, "kab", "31")


def test_parse_list_php_object_raises():  # Review Focus 1
    for bad in ({"__PHP_Incomplete_Class_Name": "x"}, {"message": "err"}, None, "x"):
        raises_shape(parse_list, bad, "prov", None)
    try:
        parse_list({"__PHP_Incomplete_Class_Name": "x"}, "prov", None)
    except ShapeError as e:
        assert "__PHP_Incomplete_Class_Name" in str(e)
    # missing required fields
    raises_shape(parse_list, [{"nama_bps": "X"}], "prov", None)
    raises_shape(parse_list, [{"kode_bps": "11"}], "prov", None)


def test_parse_list_maps_and_nulls():  # Review Focus 4
    rows = parse_list(load("regencies_dki.json"), "kab", "31")
    assert len(rows) == 7
    assert ("kab", "3171", "KOTA ADM. JAKARTA SELATAN", "3174", "KOTA ADMINISTRASI JAKARTA SELATAN", "31") in rows
    assert all(r[0] == "kab" and r[5] == "31" for r in rows)
    # synthetic row with kode_pum "": kept, counterpart NULL (never dropped, never name-matched)
    synth = [r for r in rows if r[1] == "3199"]
    assert len(synth) == 1 and synth[0][3] is None and synth[0][4] is None
    # missing kode_pum key behaves the same
    r = parse_list([{"kode_bps": "3198", "nama_bps": "Z", "nama_pum": "ignored"}], "kab", "31")[0]
    assert r[3] is None and r[4] is None


def test_jakarta_swap_preserved():
    # This is the defect the whole product exists to prevent: BPS and Kemendagri
    # number the Jakarta cities differently, so a naive code-equality join is wrong.
    rows = {r[1]: r for r in parse_list(load("regencies_dki.json"), "kab", "31")}
    assert rows["3171"][3] == "3174"
    assert rows["3173"][3] == "3171"
    assert rows["3171"][3] != rows["3171"][1]


def test_parse_real_provinces():
    rows = parse_list(load("provinces_real.json"), "prov", None)
    assert len(rows) == 38 and all(r[5] is None for r in rows)
    assert all(r[0] == "prov" and len(r[1]) == 2 for r in rows)


def test_parse_real_villages():
    rows = parse_list(load("villages_real.json"), "desa", "3171010")
    assert len(rows) == 6
    assert all(r[0] == "desa" and r[5] == "3171010" for r in rows)
    assert all(r[3] is not None and len(r[3]) == 10 and r[3].isdigit() for r in rows)
    assert ("desa", "3171010001", "CIPEDAK", "3174091006", "CIPEDAK", "3171010") in rows


def test_bad_kode_pum_names_region():
    item = [{"kode_bps": "1101", "nama_bps": "SIMEULUE", "kode_pum": "31.74.09", "nama_pum": "X"}]
    try:
        parse_list(item, "kab", "11")
    except ShapeError as e:
        m = str(e)
        assert "1101" in m and "SIMEULUE" in m and "31.74.09" in m and "kab" in m, m
        return
    raise AssertionError("expected ShapeError")


class FakeResp:
    def __init__(self, body):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return self.body


@contextmanager
def fake_net(handler):
    """Patch urlopen, sleep, monotonic (fake clock; sleep advances it). Yields (urls, sleeps)."""
    urls, sleeps, clock = [], [], [1000.0]

    def urlopen(req, timeout=None, context=None):
        # context must be the bundled-CA SSLContext: sig.bps.go.id's chain can omit the
        # DigiCert intermediate, and without it a Linux runner fails to verify.
        assert isinstance(context, ssl.SSLContext), f"fetch must pass an SSLContext, got {context!r}"
        urls.append(req.full_url)
        return handler(req)

    def sleep(s):
        sleeps.append(s)
        clock[0] += s

    saved = (urllib.request.urlopen, time.sleep, time.monotonic, source._last_call)
    urllib.request.urlopen, time.sleep, time.monotonic = urlopen, sleep, lambda: clock[0]
    source._last_call = 0.0
    try:
        yield urls, sleeps
    finally:
        urllib.request.urlopen, time.sleep, time.monotonic, source._last_call = saved


def ok(payload):
    return lambda req: FakeResp(json.dumps(payload).encode())


def test_get_provinces_sends_periode_pum():
    with fake_net(ok([])) as (urls, _):
        source.get_provinces()
    assert len(urls) == 1
    assert "periode_bps=2025_1" in urls[0] and "periode_pum=2025" in urls[0], urls[0]
    assert "periode_kl" not in urls[0]


def test_get_villages_path_segments():
    with fake_net(ok([])) as (urls, _):
        source.get_villages("3171010")
    assert "/villages-by-period-and-district/2025_1/2025/3171010" in urls[0], urls[0]
    assert "?periode" not in urls[0]


def test_get_regencies_and_districts_paths():
    with fake_net(ok([{"kode_bps": "3171", "nama_bps": "A", "kode_pum": "31.74"}])) as (urls, _):
        rows = source.get_regencies("31")
    assert urls[0].endswith("/regencies/31")
    assert rows == [("kab", "3171", "A", "3174", None, "31")]
    with fake_net(ok([{"kode_bps": "3171010", "nama_bps": "B", "kode_pum": "31.74.09"}])) as (urls, _):
        rows = source.get_districts("3171")
    assert urls[0].endswith("/districts/3171")
    assert rows == [("kec", "3171010", "B", "317409", None, "3171")]


def test_fetch_node_returns_bytes_and_rows():
    body = b'[{"kode_bps": "3171", "nama_bps": " A\\n", "kode_pum": "31.74", "nama_pum": "K"}]'
    cases = (("prov", None, "/provinces?periode_bps=2025_1&periode_pum=2025"),
             ("kab", "31", "/regencies/31"),
             ("kec", "3171", "/districts/3171"),
             ("desa", "3171010", "/villages-by-period-and-district/2025_1/2025/3171010"))
    for level, parent, tail in cases:
        body_l = body
        if level != "kab":  # kode_pum length depends on level
            code = {"prov": "31", "kec": "31.74.09", "desa": "31.74.09.1006"}[level]
            body_l = body.replace(b"31.74", code.encode())
        with fake_net(lambda req, b=body_l: FakeResp(b)) as (urls, _):
            raw, rows = source.fetch_node(level, parent)
        assert raw == body_l, level  # verbatim, not re-serialised
        assert rows == parse_list(json.loads(body_l), level, parent), level
        assert urls[0].endswith(tail), (level, urls[0])

def test_parse_node_wraps_decode_error():
    for bad in (b"not json", b"\xff\xfe\x00", b""):
        raises_shape(source.parse_node, bad, "kab", "31")
    assert source.parse_node(b"[]", "kab", "31") == []

def test_fetch_retries_then_raises():
    def boom(req):
        raise OSError("down")

    with fake_net(boom) as (urls, sleeps):
        try:
            source.fetch("provinces")
        except SourceError:
            pass
        else:
            raise AssertionError("expected SourceError")
    assert len(urls) == 4, len(urls)
    assert sleeps == [5, 15, 45], sleeps  # no sleep after the final failure


def test_fetch_throttle_no_burst():
    with fake_net(lambda req: FakeResp(b"[]")) as (urls, sleeps):
        source.fetch("a")
        assert sleeps == []  # clock far past _last_call: no wait
        source.fetch("b")
    assert len(urls) == 2
    assert len(sleeps) == 1 and sleeps[0] >= source.THROTTLE_S - 1e-9, sleeps


def test_get_provinces_php_object_raises():
    with fake_net(ok({"__PHP_Incomplete_Class_Name": "x"})):
        try:
            source.get_provinces()
        except ShapeError as e:
            assert "__PHP_Incomplete_Class_Name" in str(e)
            return
    raise AssertionError("expected ShapeError")


def test_names_are_single_line():
    # A newline in a name breaks DuckDB read_csv on the store staging path, which would
    # abort a multi-hour walk partway through. parse_list collapses whitespace so it can't.
    payload = [{"kode_bps": "1101", "nama_bps": "SIME\nULUE\t X", "kode_pum": "11.01",
                "nama_pum": "KAB.\nSIMEULUE", "level": "kab"}]
    (row,) = parse_list(payload, "kab", "11")
    assert row[2] == "SIME ULUE X", row[2]
    assert row[4] == "KAB. SIMEULUE", row[4]
    assert not any(c in (row[2] + (row[4] or "")) for c in "\n\r\t")


def _desa_body(*items):
    return json.dumps([{"kode_bps": k, "nama_bps": n, "kode_pum": c, "nama_pum": p} for k, n, c, p in items]).encode()

A = ("1107080042", "BLANG GEUNANG", "11.05.02.2021", "BLANG GEUNANG")
B = ("1107080042", "BLANG GEUNANG", "11.05.02.2062", "BATU JAYA")

def test_conflicting_duplicate_yields_one_null_row():
    raw = _desa_body(("1107080041", "OTHER", "11.05.02.2020", "OTHER"), A, B)
    rows = source.parse_node(raw, "desa", "1107080")
    mine = [r for r in rows if r[1] == "1107080042"]
    assert mine == [("desa", "1107080042", "BLANG GEUNANG", None, None, "1107080")], mine
    assert mine[0][3] is None and mine[0][4] is None
    assert len(rows) == 2 and rows[0][3] == "1105022020"  # the plain neighbour is untouched
    assert source.conflicts(raw, "desa") == {"1107080042": ["11.05.02.2021", "11.05.02.2062"]}
    assert source.duplicate_rows(raw, "desa") == 0
    assert source.parse_node(_desa_body(B, A), "desa", "1107080")[0][3] is None  # order does not matter
    # a conflict with an empty copy: BPS still gave two answers
    assert source.conflicts(_desa_body(A, ("1107080042", "BLANG GEUNANG", "", "")), "desa") == {
        "1107080042": ["11.05.02.2021", ""]}
    raises_shape(source.parse_node, _desa_body(A, ("1107080042", "BLANG GEUNANG", "11.05.02", "X")), "desa", "1107080")  # malformed copy

def test_identical_duplicate_dedupes():
    raw = _desa_body(A, A)
    rows = source.parse_node(raw, "desa", "1107080")
    assert rows == [("desa", "1107080042", "BLANG GEUNANG", "1105022021", "BLANG GEUNANG", "1107080")], rows
    assert source.conflicts(raw, "desa") == {}
    assert source.duplicate_rows(raw, "desa") == 1
    assert source.duplicate_rows(_desa_body(A, A, A), "desa") == 2
    # same code, different names: unexplained, never guessed
    raises_shape(source.parse_node, _desa_body(A, ("1107080042", "BLANG GEUNANG", "11.05.02.2021", "OTHER")), "desa", "1107080")

def test_parse_list_never_returns_duplicate_keys():
    raw = _desa_body(A, B, A, ("1107080050", "X", "11.05.02.2050", "X"), ("1107080050", "X", "11.05.02.2050", "X"),
                     ("1107080060", "Y", "0", "0"), ("1107080060", "Y", "11.05.02.2060", "Y"),
                     ("1107080070", "Z", "", ""), ("1107080070", "Z", "0", "0"))
    rows = source.parse_node(raw, "desa", "1107080")
    keys = [(r[0], r[1]) for r in rows]
    assert len(keys) == len(set(keys)) == 4, keys
    assert set(source.conflicts(raw, "desa")) == {"1107080042", "1107080060", "1107080070"}
    assert source.duplicate_rows(raw, "desa") == 1  # only 1107080050; a conflicted code is not a repeat
    assert [r[3] for r in rows if r[1] == "1107080050"] == ["1105022050"]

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
