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

    # Structural: a row with no key or an unknown level would be invisible to every check below.
    # The PK blocks a NULL key in normal operation; this gate must not rely on that holding.
    _capped(msgs, q(
        "SELECT coalesce(level, '<NULL>'), coalesce(kode_bps, '<NULL>') FROM bridge "
        "WHERE kode_bps IS NULL OR level IS NULL OR level NOT IN ('prov', 'kab', 'kec', 'desa') ORDER BY 1, 2"
    ), lambda r: f"FAIL structure: row with level {r[0]} kode_bps {r[1]}")

    for lvl, up in PARENT.items():
        # NOT EXISTS, never NOT IN: `x NOT IN (subquery)` is NULL when the subquery holds a NULL,
        # which would silently pass every orphan. NOT EXISTS also flags a NULL parent_bps for free
        # (the inner comparison is never true), so no separate IS NULL arm is needed. The level = ?
        # on the inner row keeps a parent from matching a same-digit code at the wrong level.
        _capped(msgs, q(
            "SELECT b.kode_bps, b.parent_bps FROM bridge b WHERE b.level = ? AND NOT EXISTS "
            "(SELECT 1 FROM bridge p WHERE p.level = ? AND p.kode_bps = b.parent_bps) ORDER BY 1",
            lvl, up,
        ), lambda r, lvl=lvl, up=up: f"FAIL referential: {lvl} kode_bps {r[0]} has orphan parent_bps {r[1]} (no {up})")

    for lvl in KMD_LEN:
        if q("SELECT count(*) FROM bridge WHERE level = ?", lvl)[0][0] == 0:
            msgs.append(f"FAIL level counts: level {lvl} has 0 rows")

    for lvl, n in KMD_LEN.items():
        _capped(msgs, q(
            "SELECT kode_bps, kode_kmd FROM bridge WHERE level = ? AND kode_kmd IS NOT NULL "
            "AND (length(kode_kmd) <> ? OR NOT regexp_matches(kode_kmd, '^[0-9]+$')) ORDER BY 1",
            lvl, n,
        ), lambda r, lvl=lvl, n=n: f"FAIL normalisation: {lvl} kode_bps {r[0]} kode_kmd {r[1]!r}, expected {n} digits")

    return msgs
