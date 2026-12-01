"""Resumable four-level walk of the kode-relasi tree with a gzipped raw archive per node."""
import gzip
import os
import zlib
from pathlib import Path

from bw import source
from bw.source import Row, ShapeError, SourceError

# Parent levels whose children may legitimately be empty: a kecamatan can have no villages.
# An empty answer for any other parent (root, prov, kab) fails the walk.
ZERO_OK_LEVELS = {"kec"}
MAX_ZERO_CODES = 200  # bounds the stored list; the count stays exact
MAX_REPAIRED_DETAIL = 50  # same: the repaired count stays exact
MAX_NO_COUNTERPART_DETAIL = 50  # same: the no_counterpart count stays exact
MAX_CONFLICT_DETAIL = 50  # same: the conflicts count stays exact
# Fail the run when conflicting duplicate codes exceed this fraction of the rows emitted at any one level.
# ponytail: tuned ceiling, not a derived number. A handful of BPS-side conflicts is data; a systemic break
# (a changed response shape, every code repeated) must still stop the crawl. Revisit if real conflicts approach it.
CONFLICT_MAX_FRACTION = 0.005

_CHILD = {None: "prov", "prov": "kab", "kab": "kec", "kec": "desa"}
_ORDER = {"prov": 0, "kab": 1, "kec": 2, "desa": 3}


def _read_archive(f: Path, level: str, parent) -> tuple[bytes, list[Row]]:
    """Replay an archived response through the CURRENT parser. Corrupt file -> loud error."""
    try:
        with gzip.open(f, "rb") as fh:
            raw = fh.read()
    except (OSError, EOFError, zlib.error) as e:  # BadGzipFile is an OSError
        raise SourceError(f"corrupt archive {f}: {e!r}") from e
    try:
        return raw, source.parse_node(raw, level, parent)
    except ShapeError as e:
        raise ShapeError(f"archive {f}: {e}") from e

def _node(raw_dir: Path, parent_level, key: str, counts: dict, on_rows,
          refetch: bool = False) -> tuple[list[Row], bytes]:
    """Children of one node: from the archive if present (unless refetch), else fetched, checked, then archived.

    key = code of the parent whose children these are ("_root" for provinces).
    The archive holds BPS's response body verbatim (gzipped); rows are always parsed from it,
    so a parser fix applies to old archives without a re-crawl. Returns (rows, raw response).
    """
    level = _CHILD[parent_level]
    parent = None if key == "_root" else key
    f = raw_dir / source.PERIODE_BPS / level / f"{key}.json.gz"
    ok_empty = parent_level in ZERO_OK_LEVELS
    if f.exists() and not refetch:
        raw, rows = _read_archive(f, level, parent)
        if not rows and not ok_empty:
            raise ShapeError(f"corrupt archive {f}: zero {level} rows")
        counts["skipped"] += 1
    else:
        raw, rows = source.fetch_node(level, parent)
        if not rows and not ok_empty:
            raise SourceError(f"{parent_level or 'root'} node {key!r}: source returned zero {level} rows")
        # archive only now: the response parsed and passed the zero check
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_name(f.name + ".tmp")
        with gzip.open(tmp, "wb") as fh:
            fh.write(raw)
        os.replace(tmp, f)
    if rows:
        # a pending (truncated-code) kab is withheld: walk() emits it once, repaired, after its kecamatan
        pend = source.short_tail_codes(raw, level)
        out = [r for r in rows if r[1] not in pend]
        if out:
            on_rows(out)
        # counted from the archive replay too, so a resumed run reports the same numbers
        counts["no_counterpart"] += sum(1 for r in out if r[3] is None)
        counts["duplicate_rows"] += source.duplicate_rows(raw, level)
        names = {r[1]: r[2] for r in rows}
        for k, cands in source.conflicts(raw, level).items():  # replayed from the archive too
            counts["conflicts"] += 1
            counts["conflicts_by_level"][level] = counts["conflicts_by_level"].get(level, 0) + 1
            if len(counts["conflicts_detail"]) < MAX_CONFLICT_DETAIL:
                counts["conflicts_detail"].append(
                    {"level": level, "kode_bps": k, "nama_bps": names[k], "candidates": cands})
        for k, raw_pum in source.placeholder_codes(raw, level).items():
            if len(counts["no_counterpart_detail"]) < MAX_NO_COUNTERPART_DETAIL:
                counts["no_counterpart_detail"].append(
                    {"level": level, "kode_bps": k, "nama_bps": names[k], "raw": raw_pum})
    elif parent_level == "kec":
        counts["zero_village_kec"] += 1  # counted on resume too, so a resumed run reports the same
        if len(counts["zero_village_kec_codes"]) < MAX_ZERO_CODES:
            counts["zero_village_kec_codes"].append(key)
    counts[level] += len(rows)
    return rows, raw

def _repair(reg: Row, raw_pum: str, nama_pum, kids: list[Row]) -> Row:
    """Corrected kab Row for a truncated regency code, proven by its kecamatan; else SourceError.

    Never right-pads and never guesses from a name. BPS truncation only drops a trailing zero, so the
    true code is exactly raw digits + "0", and the kecamatan must unanimously say so.
    Kecamatan with a NULL code are ignored: a kecamatan may legitimately lack a Kemendagri
    counterpart, and failing on one would block the repair of an otherwise provable regency. The
    non-null ones must all agree; zero non-null children is an error, never a guess.
    """
    who = f"regency kode_bps={reg[1]!r} nama_bps={reg[2]!r} raw kode_pum={raw_pum!r}"
    prefixes = sorted({k[3][:4] for k in kids if k[3]})
    if not prefixes:
        raise SourceError(f"{who}: cannot repair, no kecamatan with a Kemendagri code to derive it from")
    if len(prefixes) > 1:
        raise SourceError(f"{who}: cannot repair, kecamatan disagree on the regency prefix: {prefixes}")
    derived = prefixes[0]
    want = "".join(raw_pum.split()).replace(".", "") + "0"
    if derived != want:
        raise SourceError(f"{who}: cannot repair, kecamatan prefix {derived!r} is not the raw code plus a "
                          f"trailing zero ({want!r}); inconsistent source data")
    return ("kab", reg[1], reg[2], derived, nama_pum, reg[5])

def _check_collisions(repaired: list, plain: dict) -> None:
    """A repaired code must be unique across the WHOLE walk, against plain and repaired kab alike."""
    seen: dict = {}
    for kode_bps, nama, raw, derived in repaired:
        other = plain.get(derived) or seen.get(derived)
        if other:
            raise SourceError(f"regency kode_bps={kode_bps!r} nama_bps={nama!r} raw kode_pum={raw!r}: derived code "
                              f"{derived!r} is already used by another regency "
                              f"(kode_bps={other[0]!r} nama_bps={other[1]!r})")
        seen[derived] = (kode_bps, nama)

def walk(raw_dir: Path, fetched_at, on_rows, max_level: str = "desa", refetch: bool = False) -> dict:
    """prov -> kab -> kec -> desa. on_rows(rows) once per node, whether fetched or read from the archive.
    A truncated-code kab is withheld from its node's batch and emitted once, repaired, after its kecamatan.

    max_level: deepest level fetched; "kec" never touches villages.
    refetch: ignore existing archives, fetch fresh and re-archive (drift detection).
    Returns counts per level plus skipped (nodes read from the archive), zero_village_kec and
    zero_village_kec_codes (first 200 codes, for review: an empty answer may be transient).
    A kab whose code BPS truncated ("33.1" for 33.10) is repaired from its kecamatan, or the walk
    raises; repaired / repaired_detail (first 50) appear in the counts once a repair happened.
    no_counterpart: emitted rows with a NULL kode_kmd; no_counterpart_detail (first 50): the subset BPS
    marked with an all-zero kode_pum placeholder. Stored NULL, never repaired or inferred.
    conflicts: kode_bps values BPS sent twice with differing kode_pum. One row is emitted, counterpart NULL,
    neither candidate asserted; conflicts_detail (first 50) lists every raw candidate. The walk raises
    SourceError once any level's conflicts exceed CONFLICT_MAX_FRACTION of its rows. duplicate_rows: byte-identical repeats, de-duplicated, not conflicts.
    fetched_at is unused here: rows carry no timestamp, the caller stamps them in merge.
    """
    if max_level not in _ORDER:
        raise ValueError(f"unknown max_level {max_level!r}")
    raw_dir = Path(raw_dir)
    counts = {"prov": 0, "kab": 0, "kec": 0, "desa": 0, "skipped": 0, "zero_village_kec": 0,
              "zero_village_kec_codes": [], "no_counterpart": 0, "no_counterpart_detail": [],
              "conflicts": 0, "conflicts_by_level": {}, "conflicts_detail": [], "duplicate_rows": 0}
    plain: dict = {}  # kode_kmd -> (kode_bps, nama_bps) of every unrepaired kab row, whole walk
    repaired: list = []  # (kode_bps, nama_bps, raw kode_pum, derived); checked against plain after the walk

    def below(parent_level, key):
        rows, raw = _node(raw_dir, parent_level, key, counts, on_rows, refetch)
        lvl = _CHILD[parent_level]
        pending = {}
        if lvl == "kab":
            codes, names = source.short_tail_codes(raw, "kab"), source.short_tail_names(raw, "kab")
            pending = {k: (codes[k], names[k]) for k in codes}
            plain.update({r[3]: (r[1], r[2]) for r in rows if r[3] and r[1] not in pending})
            if pending and lvl == max_level:  # no kecamatan will be fetched, so nothing can prove the code
                k = sorted(pending)[0]
                raise SourceError(f"regency kode_bps={k!r} raw kode_pum={pending[k][0]!r}: cannot repair "
                                  f"with max_level={max_level!r} (kecamatan are not fetched)")
        if lvl != max_level:
            for r in rows:
                if r[1] not in pending:
                    below(lvl, r[1])
                    continue
                raw_pum, nama_pum = pending[r[1]]
                kids = below(lvl, r[1])
                fixed = _repair(r, raw_pum, nama_pum, kids)
                repaired.append((r[1], r[2], raw_pum, fixed[3]))
                on_rows([fixed])
                # keys appear on the first repair only, so a run with none returns the same counts as before
                counts["repaired"] = counts.get("repaired", 0) + 1
                det = counts.setdefault("repaired_detail", [])
                if len(det) < MAX_REPAIRED_DETAIL:
                    det.append({"kode_bps": r[1], "nama_bps": r[2], "raw": raw_pum, "derived": fixed[3]})
        return rows

    for prov in _node(raw_dir, None, "_root", counts, on_rows, refetch)[0]:
        p = prov[1]
        before = dict(counts)
        if max_level != "prov":
            below("prov", p)
        print(f"prov {p} {prov[2]}: " + " ".join(f"{k}={counts[k] - before[k]}" for k in ("kab", "kec", "desa")), flush=True)
    for lvl, n in counts.pop("conflicts_by_level").items():  # internal bookkeeping, not part of the result
        frac = n / max(1, counts[lvl])
        if frac > CONFLICT_MAX_FRACTION:
            raise SourceError(f"{n} conflicting duplicate codes at level {lvl!r} of {counts[lvl]} rows "
                              f"({frac:.4%} > {CONFLICT_MAX_FRACTION:.2%}): systemic source break, not set aside")
    _check_collisions(repaired, plain)
    return counts
