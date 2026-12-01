"""Resumable four-level walk of the kode-relasi tree with a gzipped raw archive per node."""
import gzip
import json
import os
from pathlib import Path

from bw import source
from bw.source import Row, ShapeError, SourceError

# Parent levels whose children may legitimately be empty: a kecamatan can have no villages.
# An empty answer for any other parent (root, prov, kab) fails the walk.
ZERO_OK_LEVELS = {"kec"}

_CHILD = {None: "prov", "prov": "kab", "kab": "kec", "kec": "desa"}


def _node(raw_dir: Path, parent_level, key: str, fetch, counts: dict, on_rows) -> list[Row]:
    """Children of one node: from the archive if present, else fetched, checked, then archived.

    key = code of the parent whose children these are ("_root" for provinces).
    """
    level = _CHILD[parent_level]
    f = raw_dir / level / f"{key}.json.gz"
    ok_empty = parent_level in ZERO_OK_LEVELS
    if f.exists():
        with gzip.open(f, "rt", encoding="utf-8") as fh:
            rows = [tuple(r) for r in json.load(fh)]
        if any(len(r) != 6 or r[0] != level for r in rows) or (not rows and not ok_empty):
            raise ShapeError(f"corrupt archive {f}")
        counts["skipped"] += 1
    else:
        rows = fetch()
        if not rows and not ok_empty:
            raise SourceError(f"{parent_level or 'root'} node {key!r}: source returned zero {level} rows")
        # archive only now: the response parsed and passed the zero check
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_name(f.name + ".tmp")
        with gzip.open(tmp, "wt", encoding="utf-8") as fh:
            json.dump(rows, fh, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp, f)
    if rows:
        on_rows(rows)
    elif parent_level == "kec":
        counts["zero_village_kec"] += 1  # counted on resume too, so a resumed run reports the same
    counts[level] += len(rows)
    return rows


def walk(raw_dir: Path, fetched_at, on_rows) -> dict:
    """prov -> kab -> kec -> desa. on_rows(rows) once per node, whether fetched or read from the archive.

    Returns counts per level plus skipped (nodes read from the archive) and zero_village_kec.
    fetched_at is unused here: rows carry no timestamp, the caller stamps them in merge.
    """
    raw_dir = Path(raw_dir)
    counts = {"prov": 0, "kab": 0, "kec": 0, "desa": 0, "skipped": 0, "zero_village_kec": 0}
    for prov in _node(raw_dir, None, "_root", source.get_provinces, counts, on_rows):
        p = prov[1]
        before = dict(counts)
        for kab in _node(raw_dir, "prov", p, lambda p=p: source.get_regencies(p), counts, on_rows):
            for kec in _node(raw_dir, "kab", kab[1], lambda k=kab[1]: source.get_districts(k), counts, on_rows):
                _node(raw_dir, "kec", kec[1], lambda c=kec[1]: source.get_villages(c), counts, on_rows)
        print(f"prov {p} {prov[2]}: " + " ".join(f"{k}={counts[k] - before[k]}" for k in ("kab", "kec", "desa")), flush=True)
    return counts
