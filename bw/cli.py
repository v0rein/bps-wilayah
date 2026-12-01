"""CLI: backfill (full, resumable) and refresh (prov/kab/kec re-fetched fresh, villages untouched)."""
import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

from bw.build import walk
from bw.checks import check
from bw.source import SourceError
from bw.store import log_run, merge, open_state, save_run_log, save_state

LEVELS = ("prov", "kab", "kec", "desa")

def _fail(con, started, status, stats, state_dir, err) -> int:
    """Record the failed run in run_log only: bridge.parquet is never rewritten on a failure path."""
    stats["error"] = repr(err)[:500]
    try:
        log_run(con, started, status, stats)
        save_run_log(con, state_dir)
    except Exception as e:  # the original failure is what matters; don't mask it
        print(f"could not write run_log: {e!r}", file=sys.stderr)
    print(f"{status}: {stats['error']}", file=sys.stderr)
    return 2

def run(kind: str, state_dir, raw_dir) -> int:
    if kind not in ("backfill", "refresh"):
        raise ValueError(f"unknown kind {kind!r}")
    started = datetime.now(timezone.utc).replace(tzinfo=None)
    state_dir, raw_dir = Path(state_dir), Path(raw_dir)
    stats: dict = {"kind": kind}
    try:
        con = open_state(state_dir)
    except Exception as e:  # unreadable state: nothing safe to log into
        print(f"error: cannot open state {state_dir}: {e!r}", file=sys.stderr)
        return 2
    totals = {"new": 0, "changed": 0}

    def on_rows(rows):
        m = merge(con, rows, started)
        totals["new"] += m["new"]
        totals["changed"] += m["changed"]

    try:
        counts = walk(raw_dir, started, on_rows,
                      max_level="desa" if kind == "backfill" else "kec", refetch=kind == "refresh")
        stats.update(counts)
        stats.update(totals)
        stats["repaired"] = counts.get("repaired", 0)  # documented repairs, not failures
        stats["repaired_detail"] = counts.get("repaired_detail", [])
        stats["no_counterpart"] = counts.get("no_counterpart", 0)
        stats["no_counterpart_detail"] = counts.get("no_counterpart_detail", [])
        stats["conflicts"] = counts.get("conflicts", 0)  # set aside as NULL rows, candidates logged
        stats["conflicts_detail"] = counts.get("conflicts_detail", [])
        stats["duplicate_rows"] = counts.get("duplicate_rows", 0)
        # Defence in depth. walk() already raises on zero provinces, and a resume replays archived
        # rows so counts are nonzero there; check() would also fail an empty level. Kept so no
        # future path can reach save_state with nothing to publish.
        if sum(counts[k] for k in LEVELS) == 0 and con.execute("SELECT count(*) FROM bridge").fetchone()[0] == 0:
            raise SourceError("refusing to publish empty: 0 rows fetched and bridge is empty")
        msgs = check(con)
        fatal = [m for m in msgs if not m.startswith("INFO")]
        stats["info"] = [m for m in msgs if m.startswith("INFO")]
        if fatal:
            stats["fatal"] = fatal
            log_run(con, started, "check_failed", stats)
            save_run_log(con, state_dir)
            print("check failed:\n" + "\n".join(fatal), file=sys.stderr)
            return 1
        # Publish bridge first, THEN record "ok" and persist the run_log. If save_state raises,
        # no "ok" row was ever written, so the audit trail can't claim a run that didn't publish
        # (the project's "a bad run recorded, never published" rule, applied to the log itself).
        save_state(con, state_dir)
        log_run(con, started, "ok", stats)
        save_run_log(con, state_dir)
    except SourceError as e:
        return _fail(con, started, "source_failed", stats, state_dir, e)
    except Exception as e:
        return _fail(con, started, "error", stats, state_dir, e)
    print(f"{kind} ok: " + " ".join(f"{k}={counts[k]}" for k in LEVELS)
          + f" new={totals['new']} changed={totals['changed']} repaired={stats['repaired']} no_counterpart={stats['no_counterpart']} conflicts={stats['conflicts']} info={len(stats['info'])}", flush=True)
    return 0

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bw.cli")
    ap.add_argument("kind", choices=["backfill", "refresh"])
    ap.add_argument("--state", default="data/state")
    ap.add_argument("--raw", default="data/raw")
    a = ap.parse_args(argv)
    return run(a.kind, a.state, a.raw)

if __name__ == "__main__":
    sys.exit(main())
