"""Fetch and parse BPS sig.bps.go.id kode-relasi (BPS <-> Kemendagri region codes)."""
import http.client
import json
import time
import urllib.parse
import urllib.request

BASE = "https://sig.bps.go.id/api/v1/kode-relasi"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
THROTTLE_S = 1.0
BACKOFF_S = (5, 15, 45)
PERIODE_BPS = "2025_1"
PERIODE_KMD = "2025"

# (level, kode_bps, nama_bps, kode_kmd, nama_kmd, parent_bps)
Row = tuple[str, str, str, str | None, str | None, str | None]

_KMD_LEN = {"prov": 2, "kab": 4, "kec": 6, "desa": 10}
_last_call = 0.0


class SourceError(Exception):
    pass


class ShapeError(SourceError):
    pass


def norm_kmd(raw: str | None, level: str) -> str | None:
    """Digits-only Kemendagri code; None for empty. Wrong length or non-digit raises ShapeError."""
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ShapeError(f"kode_pum not a string: {raw!r}")
    s = "".join(raw.replace(".", "").split())
    if not s:
        return None
    if not s.isascii() or not s.isdigit():
        raise ShapeError(f"non-digit kode_pum {raw!r} at level {level!r}")
    want = _KMD_LEN[level]
    if len(s) != want:
        raise ShapeError(f"kode_pum {raw!r} -> {s!r} has {len(s)} digits, level {level!r} needs {want}")
    return s


def _clean(s: str) -> str:
    """Collapse internal whitespace. A newline in a name breaks DuckDB's read_csv on the
    staging path (store.py), which would abort a multi-hour walk; names are single-line data."""
    return " ".join(s.split())


def _text(item: dict, key: str) -> str:
    v = item.get(key)
    if not isinstance(v, str) or not v.strip():
        raise ShapeError(f"missing/empty {key!r} in {item!r}")
    return _clean(v)


def parse_list(payload, level: str, parent_bps: str | None) -> list[Row]:
    if not isinstance(payload, list):
        hint = ""
        if isinstance(payload, dict) and "__PHP_Incomplete_Class_Name" in payload:
            hint = " (__PHP_Incomplete_Class_Name: wrong/missing period param, HTTP 200 silent failure)"
        raise ShapeError(f"expected a list, got {type(payload).__name__}{hint}")
    out: list[Row] = []
    for item in payload:
        if not isinstance(item, dict):
            raise ShapeError(f"item is not an object: {item!r}")
        kode_bps = _text(item, "kode_bps")
        if not kode_bps.isascii() or not kode_bps.isdigit():
            raise ShapeError(f"non-digit kode_bps {kode_bps!r}")
        nama_bps = _text(item, "nama_bps")
        try:
            kode_kmd = norm_kmd(item.get("kode_pum"), level)
        except ShapeError as e:
            raise ShapeError(
                f"row kode_bps={kode_bps!r} nama_bps={nama_bps!r} level={level!r} "
                f"kode_pum={item.get('kode_pum')!r}: {e}"
            ) from e
        # No counterpart code -> no counterpart name either. Never matched by name.
        nama_kmd = None
        if kode_kmd is not None:
            n = item.get("nama_pum")
            nama_kmd = _clean(n) or None if isinstance(n, str) else None
        out.append((level, kode_bps, nama_bps, kode_kmd, nama_kmd, parent_bps))
    return out


def fetch(path: str) -> bytes:
    """GET BASE/path (path may carry a query string). Throttled, retried, raises SourceError."""
    global _last_call
    url = f"{BASE}/{path}"
    err: Exception | None = None
    for attempt in range(len(BACKOFF_S) + 1):
        wait = THROTTLE_S - (time.monotonic() - _last_call)
        if wait > 0:
            time.sleep(wait)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read()
        except (OSError, http.client.HTTPException) as e:
            err = e
        finally:
            _last_call = time.monotonic()
        if attempt < len(BACKOFF_S):
            time.sleep(BACKOFF_S[attempt])
    raise SourceError(f"{path} failed after {len(BACKOFF_S)} retries: {err!r}")


def _get(path: str, level: str, parent_bps: str | None) -> list[Row]:
    try:
        payload = json.loads(fetch(path))
    except ValueError as e:
        raise ShapeError(f"{path}: not JSON") from e
    return parse_list(payload, level, parent_bps)


def get_provinces() -> list[Row]:
    q = urllib.parse.urlencode({"periode_bps": PERIODE_BPS, "periode_pum": PERIODE_KMD})
    return _get(f"provinces?{q}", "prov", None)


def get_regencies(prov_bps: str) -> list[Row]:
    return _get(f"regencies/{prov_bps}", "kab", prov_bps)


def get_districts(regency_bps: str) -> list[Row]:
    return _get(f"districts/{regency_bps}", "kec", regency_bps)


def get_villages(district_bps: str) -> list[Row]:
    return _get(f"villages-by-period-and-district/{PERIODE_BPS}/{PERIODE_KMD}/{district_bps}", "desa", district_bps)
