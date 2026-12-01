import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from bw.source import ShapeError, norm_kmd, parse_list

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
