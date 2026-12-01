"""Gate checks on the `bridge` table.

`check(con)` returns one message per finding; [] means every fatal check passed.
Caller contract: a run FAILS iff any message does not start with "INFO".
Fatal messages therefore never start with "INFO"; non-fatal ones always do.
"""

KMD_LEN = {"prov": 2, "kab": 4, "kec": 6, "desa": 10}
PARENT = {"kab": "prov", "kec": "kab", "desa": "kec"}


def check(con):
    q = lambda sql, *p: con.execute(sql, list(p)).fetchall()
    msgs = []

    for lvl, bps, kmds in q(
        "SELECT level, kode_bps, list(DISTINCT kode_kmd ORDER BY kode_kmd) FROM bridge "
        "WHERE kode_kmd IS NOT NULL GROUP BY level, kode_bps "
        "HAVING count(DISTINCT kode_kmd) > 1 ORDER BY 1, 2"
    ):
        msgs.append(f"FAIL forward uniqueness: {lvl} kode_bps {bps} maps to {', '.join(kmds)}")

    for lvl, kmd, bpss in q(
        "SELECT level, kode_kmd, list(DISTINCT kode_bps ORDER BY kode_bps) FROM bridge "
        "WHERE kode_kmd IS NOT NULL GROUP BY level, kode_kmd "
        "HAVING count(DISTINCT kode_bps) > 1 ORDER BY 1, 2"
    ):
        msgs.append(f"INFO reverse duplicate: {lvl} kode_kmd {kmd} under kode_bps {', '.join(bpss)}")

    for lvl, up in PARENT.items():
        for bps, parent in q(
            "SELECT kode_bps, parent_bps FROM bridge WHERE level = ? AND (parent_bps IS NULL "
            "OR parent_bps NOT IN (SELECT kode_bps FROM bridge WHERE level = ?)) ORDER BY 1",
            lvl, up,
        ):
            msgs.append(f"FAIL referential: {lvl} kode_bps {bps} has orphan parent_bps {parent} (no {up})")

    for lvl in KMD_LEN:
        if q("SELECT count(*) FROM bridge WHERE level = ?", lvl)[0][0] == 0:
            msgs.append(f"FAIL level counts: level {lvl} has 0 rows")

    for lvl, n in KMD_LEN.items():
        for bps, kmd in q(
            "SELECT kode_bps, kode_kmd FROM bridge WHERE level = ? AND kode_kmd IS NOT NULL "
            "AND length(kode_kmd) <> ? ORDER BY 1",
            lvl, n,
        ):
            msgs.append(f"FAIL normalisation: {lvl} kode_bps {bps} kode_kmd {kmd!r} length {len(kmd)}, expected {n}")

    return msgs
