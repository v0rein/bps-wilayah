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

_CHILD = {None: "prov", "prov": "kab", "kab": "kec", "kec": "desa"}
_ORDER = {"prov": 0, "kab": 1, "kec": 2, "desa": 3}


def _read_archive(f: Path, level: str, parent) -> list[Row]:
    """Replay an archived response through the CURRENT parser. Corrupt file -> loud error."""
    try:
        with gzip.open(f, "rb") as fh:
            raw = fh.read()
    except (OSError, EOFError, zlib.error) as e:  # BadGzipFile is an OSError
        raise SourceError(f"corrupt archive {f}: {e!r}") from e
    try:
        return source.parse_node(raw, level, parent)
    except ShapeError as e:
        raise ShapeError(f"archive {f}: {e}") from e

def _node(raw_dir: Path, parent_level, key: str, counts: dict, on_rows, refetch: bool = False) -> list[Row]:
    """Children of one node: from the archive if present (unless refetch), else fetched, checked, then archived.

    key = code of the parent whose children these are ("_root" for provinces).
    The archive holds BPS's response body verbatim (gzipped); rows are always parsed from it,
    so a parser fix applies to old archives without a re-crawl.
    """
    level = _CHILD[parent_level]
    parent = None if key == "_root" else key
    f = raw_dir / source.PERIODE_BPS / level / f"{key}.json.gz"
    ok_empty = parent_level in ZERO_OK_LEVELS
    if f.exists() and not refetch:
        rows = _read_archive(f, level, parent)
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
        on_rows(rows)
    elif parent_level == "kec":
        counts["zero_village_kec"] += 1  # counted on resume too, so a resumed run reports the same
        if len(counts["zero_village_kec_codes"]) < MAX_ZERO_CODES:
            counts["zero_village_kec_codes"].append(key)
    counts[level] += len(rows)
    return rows

def walk(raw_dir: Path, fetched_at, on_rows, max_level: str = "desa", refetch: bool = False) -> dict:
    """prov -> kab -> kec -> desa. on_rows(rows) once per node, whether fetched or read from the archive.

    max_level: deepest level fetched; "kec" never touches villages.
    refetch: ignore existing archives, fetch fresh and re-archive (drift detection).
    Returns counts per level plus skipped (nodes read from the archive), zero_village_kec and
    zero_village_kec_codes (first 200 codes, for review: an empty answer may be transient).
    fetched_at is unused here: rows carry no timestamp, the caller stamps them in merge.
    """
    if max_level not in _ORDER:
        raise ValueError(f"unknown max_level {max_level!r}")
    raw_dir = Path(raw_dir)
    counts = {"prov": 0, "kab": 0, "kec": 0, "desa": 0, "skipped": 0, "zero_village_kec": 0,
              "zero_village_kec_codes": []}

    def below(parent_level, key):
        rows = _node(raw_dir, parent_level, key, counts, on_rows, refetch)
        lvl = _CHILD[parent_level]
        if lvl != max_level:
            for r in rows:
                below(lvl, r[1])

    for prov in _node(raw_dir, None, "_root", counts, on_rows, refetch):
        p = prov[1]
        before = dict(counts)
        if max_level != "prov":
            below("prov", p)
        print(f"prov {p} {prov[2]}: " + " ".join(f"{k}={counts[k] - before[k]}" for k in ("kab", "kec", "desa")), flush=True)
    return counts
