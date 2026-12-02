"""Fetch and parse BPS sig.bps.go.id kode-relasi (BPS <-> Kemendagri region codes)."""
import http.client
import json
import ssl
import time
import urllib.parse
import urllib.request
from pathlib import Path

BASE = "https://sig.bps.go.id/api/v1/kode-relasi"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
THROTTLE_S = 1.0
BACKOFF_S = (5, 15, 45)
PERIODE_BPS = "2025_1"
PERIODE_KMD = "2025"

# (level, kode_bps, nama_bps, kode_kmd, nama_kmd, parent_bps)
Row = tuple[str, str, str, str | None, str | None, str | None]

_KMD_LEN = {"prov": 2, "kab": 4, "kec": 6, "desa": 10}
# BPS renders regency codes as decimals, losing a trailing zero ("33.10" -> "33.1"). Only
# regencies show it; kec/desa codes carry the full parent prefix and stay strict.
SHORT_TAIL_LEVELS = {"kab"}
_last_call = 0.0


class SourceError(Exception):
    pass


class ShapeError(SourceError):
    pass


def _is_zero(raw: str) -> bool:
    """BPS's 'no Kemendagri counterpart' placeholder: digits present, all '0' ('0', '00', '0.0')."""
    s = "".join(raw.replace(".", "").split())
    return bool(s) and set(s) == {"0"}

def _is_short_tail(raw: str) -> bool:
    """'11.1': exactly two dotted segments, 2 digits then 1 digit (a truncated 'NN.N0'). Never '00.0'."""
    if _is_zero(raw):
        return False
    a, _, b = "".join(raw.split()).partition(".")
    return len(a) == 2 and len(b) == 1 and a.isascii() and a.isdigit() and b.isascii() and b.isdigit()

def norm_kmd(raw: str | None, level: str, tolerate_short_tail: bool = False) -> str | None:
    """Digits-only Kemendagri code; None for empty or an all-zero placeholder ("0", "0.0": BPS stating
    no counterpart, at any level). Wrong length or non-digit raises ShapeError.

    tolerate_short_tail: a SHORT_TAIL_LEVELS value shaped like '11.1' returns None ("unresolved,
    pending repair from child codes", see build.py) instead of raising.
    """
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ShapeError(f"kode_pum not a string: {raw!r}")
    s = "".join(raw.replace(".", "").split())
    if not s or _is_zero(raw):  # first: a placeholder must never reach the short-tail or length rules
        return None
    if tolerate_short_tail and level in SHORT_TAIL_LEVELS and _is_short_tail(raw):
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


def _scan(payload, level: str, parent_bps: str | None, tolerate_short_tail: bool = False):
    """(rows, conflicts, repeats). One row per kode_bps, in first-seen order.

    A kode_bps sent more than once with DIFFERENT raw kode_pum is a conflict: BPS gave two answers, so
    the single emitted row has no counterpart (kode_kmd/nama_kmd None) and neither candidate is
    asserted. conflicts = {kode_bps: [distinct raw kode_pum, ...]}. Copies identical in every field
    are a harmless repeat (counted in repeats, one row kept). Same kode_pum but different names is
    unexplained: ShapeError, never a guess. Every copy is validated, so a malformed one still raises.
    """
    if not isinstance(payload, list):
        hint = ""
        if isinstance(payload, dict) and "__PHP_Incomplete_Class_Name" in payload:
            hint = " (__PHP_Incomplete_Class_Name: wrong/missing period param, HTTP 200 silent failure)"
        raise ShapeError(f"expected a list, got {type(payload).__name__}{hint}")
    first: dict[str, Row] = {}
    sigs: dict[str, list[tuple]] = {}
    for item in payload:
        if not isinstance(item, dict):
            raise ShapeError(f"item is not an object: {item!r}")
        kode_bps = _text(item, "kode_bps")
        if not kode_bps.isascii() or not kode_bps.isdigit():
            raise ShapeError(f"non-digit kode_bps {kode_bps!r}")
        nama_bps = _text(item, "nama_bps")
        try:
            kode_kmd = norm_kmd(item.get("kode_pum"), level, tolerate_short_tail)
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
        raw_pum = item.get("kode_pum")
        sigs.setdefault(kode_bps, []).append((raw_pum if isinstance(raw_pum, str) else "", nama_bps, nama_kmd))
        first.setdefault(kode_bps, (level, kode_bps, nama_bps, kode_kmd, nama_kmd, parent_bps))
    conflicts: dict[str, list[str]] = {}
    repeats = 0
    for k, ss in sigs.items():
        if len(ss) == 1:
            continue
        cands = list(dict.fromkeys(s[0] for s in ss))
        if len(cands) > 1:
            conflicts[k] = cands
            first[k] = (level, k, first[k][2], None, None, parent_bps)
        elif len(set(ss)) > 1:
            raise ShapeError(f"kode_bps {k!r} level={level!r} repeated with the same kode_pum {cands[0]!r} "
                             f"but different names: {sorted(set(ss))!r}")
        else:
            repeats += len(ss) - 1
    return list(first.values()), conflicts, repeats

def parse_list(payload, level: str, parent_bps: str | None, tolerate_short_tail: bool = False) -> list[Row]:
    """Rows for one response; never two rows sharing (level, kode_bps). See _scan for duplicates."""
    return _scan(payload, level, parent_bps, tolerate_short_tail)[0]

def _tls_context() -> ssl.SSLContext:
    """System trust store PLUS the DigiCert intermediate sig.bps.go.id's chain can omit.

    Some edge nodes serve the leaf without the "DigiCert Global G2 TLS RSA SHA256 2020 CA1"
    intermediate. Windows silently fetches it via the leaf's AIA CA-Issuers URL, but OpenSSL
    does not chase AIA, so the same request fails on a Linux CI runner with
    "unable to get local issuer certificate". Shipping the intermediate and adding it on top
    of the system CAs makes verification succeed whichever node answers.
    Verification stays ON; this only supplies a missing link, it never trusts anything new
    (the anchor is still DigiCert Global Root G2, already in every system store).
    """
    ctx = ssl.create_default_context()          # loads the system CAs
    pem = Path(__file__).with_name("ca") / "digicert_g2_intermediate.pem"
    if pem.is_file():
        ctx.load_verify_locations(cafile=str(pem))   # additive, not a replacement
    return ctx


_TLS = _tls_context()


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
            with urllib.request.urlopen(req, timeout=60, context=_TLS) as r:
                return r.read()
        except (OSError, http.client.HTTPException) as e:
            err = e
        finally:
            _last_call = time.monotonic()
        if attempt < len(BACKOFF_S):
            time.sleep(BACKOFF_S[attempt])
    raise SourceError(f"{path} failed after {len(BACKOFF_S)} retries: {err!r}")


def _path(level: str, parent_bps: str | None) -> str:
    if level == "prov":
        return "provinces?" + urllib.parse.urlencode({"periode_bps": PERIODE_BPS, "periode_pum": PERIODE_KMD})
    if parent_bps is None:
        raise ValueError(f"level {level!r} needs a parent")
    if level == "kab":
        return f"regencies/{parent_bps}"
    if level == "kec":
        return f"districts/{parent_bps}"
    if level == "desa":
        return f"villages-by-period-and-district/{PERIODE_BPS}/{PERIODE_KMD}/{parent_bps}"
    raise ValueError(f"unknown level {level!r}")

def _load(raw: bytes, level: str, parent_bps: str | None):
    try:
        return json.loads(raw)
    except ValueError as e:  # JSONDecodeError and UnicodeDecodeError are both ValueErrors
        raise ShapeError(f"{level} node {parent_bps!r}: response is not JSON ({e})") from e

def parse_node(raw: bytes, level: str, parent_bps: str | None) -> list[Row]:
    """Rows from one verbatim response body. Used for fresh fetches and for archive replay."""
    return parse_list(_load(raw, level, parent_bps), level, parent_bps,
                      tolerate_short_tail=level in SHORT_TAIL_LEVELS)

def conflicts(raw: bytes, level: str) -> dict[str, list[str]]:
    """{kode_bps: [raw kode_pum, ...]} for codes BPS sent more than once with differing kode_pum.
    parse_node emits those with no counterpart; this keeps what BPS actually said."""
    return _scan(_load(raw, level, None), level, None, level in SHORT_TAIL_LEVELS)[1]

def duplicate_rows(raw: bytes, level: str) -> int:
    """Rows dropped because a kode_bps repeated identically (not conflicts)."""
    return _scan(_load(raw, level, None), level, None, level in SHORT_TAIL_LEVELS)[2]

def _short_tail(raw: bytes, level: str) -> dict[str, tuple[str, str | None]]:
    """{kode_bps: (raw kode_pum, cleaned nama_pum)} for the rows parse_list tolerated."""
    if level not in SHORT_TAIL_LEVELS:
        return {}
    payload = _load(raw, level, None)
    if not isinstance(payload, list):
        raise ShapeError(f"expected a list, got {type(payload).__name__}")
    out = {}
    conf = conflicts(raw, level)  # a conflicted code has no counterpart: nothing to repair
    for item in payload:
        if isinstance(item, dict) and isinstance(item.get("kode_pum"), str) and _is_short_tail(item["kode_pum"])                 and _text(item, "kode_bps") not in conf:
            n = item.get("nama_pum")
            out[_text(item, "kode_bps")] = (item["kode_pum"], _clean(n) or None if isinstance(n, str) else None)
    return out

def short_tail_codes(raw: bytes, level: str) -> dict[str, str]:
    """{kode_bps: raw kode_pum} for exactly the rows parse_node left NULL as pending repair."""
    return {k: v[0] for k, v in _short_tail(raw, level).items()}

def short_tail_names(raw: bytes, level: str) -> dict[str, str | None]:
    """{kode_bps: nama_pum} for the same rows; the repair needs the name the NULL row lacks."""
    return {k: v[1] for k, v in _short_tail(raw, level).items()}

def placeholder_codes(raw: bytes, level: str) -> dict[str, str]:
    """{kode_bps: raw kode_pum} for rows whose kode_pum is an all-zero placeholder (BPS said "none")."""
    payload = _load(raw, level, None)
    if not isinstance(payload, list):
        raise ShapeError(f"expected a list, got {type(payload).__name__}")
    conf = conflicts(raw, level)  # reported as conflicts, not as BPS saying "none"
    return {_text(i, "kode_bps"): i["kode_pum"] for i in payload
            if isinstance(i, dict) and isinstance(i.get("kode_pum"), str) and _is_zero(i["kode_pum"])
            and _text(i, "kode_bps") not in conf}

def fetch_node(level: str, parent_bps: str | None) -> tuple[bytes, list[Row]]:
    """(verbatim response bytes, parsed rows) for the children of one node."""
    raw = fetch(_path(level, parent_bps))
    return raw, parse_node(raw, level, parent_bps)

def get_provinces() -> list[Row]:
    return fetch_node("prov", None)[1]

def get_regencies(prov_bps: str) -> list[Row]:
    return fetch_node("kab", prov_bps)[1]

def get_districts(regency_bps: str) -> list[Row]:
    return fetch_node("kec", regency_bps)[1]

def get_villages(district_bps: str) -> list[Row]:
    return fetch_node("desa", district_bps)[1]
