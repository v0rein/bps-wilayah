"""Gate checks on the `bridge` table.

`check(con)` returns one message per finding; [] means every fatal check passed.
Caller contract: a run FAILS iff any message does not start with "INFO".
Fatal messages therefore never start with "INFO"; non-fatal ones always do.

Per-check messages are capped: one systemic fault (an empty `kec` level orphans all
~91k villages) would otherwise emit a message per row, making the failure unreadable
and the run_log stats entry megabytes wide. The cap keeps the first few plus a count.
"""

MAX_PER_CHECK = 20
KMD_LEN = {"prov": 2, "kab": 4, "kec": 6, "desa": 10}
PARENT = {"kab": "prov", "kec": "kab", "desa": "kec"}


def _capped(msgs: list, rows: list, fmt) -> None:
    """Append fmt(row) for the first MAX_PER_CHECK rows, then one line counting the rest."""
    for r in rows[:MAX_PER_CHECK]:
        msgs.append(fmt(r))
    if len(rows) > MAX_PER_CHECK:
        head = fmt(rows[0]).split(":", 1)[0]
        msgs.append(f"{head}: +{len(rows) - MAX_PER_CHECK} more not listed")


def check(con):
    q = lambda sql, *p: con.execute(sql, list(p)).fetchall()
    msgs = []

    _capped(msgs, q(
        "SELECT level, kode_bps, list(DISTINCT kode_kmd ORDER BY kode_kmd) FROM bridge "
        "WHERE kode_kmd IS NOT NULL GROUP BY level, kode_bps "
        "HAVING count(DISTINCT kode_kmd) > 1 ORDER BY 1, 2"
    ), lambda r: f"FAIL forward uniqueness: {r[0]} kode_bps {r[1]} maps to {', '.join(r[2])}")

    _capped(msgs, q(
        "SELECT level, kode_kmd, list(DISTINCT kode_bps ORDER BY kode_bps) FROM bridge "
        "WHERE kode_kmd IS NOT NULL GROUP BY level, kode_kmd "
        "HAVING count(DISTINCT kode_bps) > 1 ORDER BY 1, 2"
    ), lambda r: f"INFO reverse duplicate: {r[0]} kode_kmd {r[1]} under kode_bps {', '.join(r[2])}")

    for lvl, up in PARENT.items():
        _capped(msgs, q(
            "SELECT kode_bps, parent_bps FROM bridge WHERE level = ? AND (parent_bps IS NULL "
            "OR parent_bps NOT IN (SELECT kode_bps FROM bridge WHERE level = ?)) ORDER BY 1",
            lvl, up,
        ), lambda r, lvl=lvl, up=up: f"FAIL referential: {lvl} kode_bps {r[0]} has orphan parent_bps {r[1]} (no {up})")

    for lvl in KMD_LEN:
        if q("SELECT count(*) FROM bridge WHERE level = ?", lvl)[0][0] == 0:
            msgs.append(f"FAIL level counts: level {lvl} has 0 rows")

    for lvl, n in KMD_LEN.items():
        _capped(msgs, q(
            "SELECT kode_bps, kode_kmd FROM bridge WHERE level = ? AND kode_kmd IS NOT NULL "
            "AND length(kode_kmd) <> ? ORDER BY 1",
            lvl, n,
        ), lambda r, lvl=lvl, n=n: f"FAIL normalisation: {lvl} kode_bps {r[0]} kode_kmd {r[1]!r} length {len(r[1])}, expected {n}")

    return msgs
