# bps-wilayah Implementation Plan

> **For agentic workers:** Implement task-by-task in order; tick each checkbox (`- [ ]`) and commit when its task passes.

**Goal:** Publish a keyless, bulk, queryable Parquet bridge from every current-period BPS Wilkerstat region code to its Kemendagri counterpart, at all four levels, with a static lookup page.

**Architecture:** `bw/source.py` fetches and parses the `sig.bps.go.id/kode-relasi` JSON, normalising Kemendagri codes to one canonical form. `bw/build.py` walks the four-level tree (province → regency → district → village) for the current period pair, archiving each raw response so the walk is resumable, and merges rows into a DuckDB-managed `bridge` table. `bw/checks.py` gates the result (uniqueness, referential, totals, normalisation) before anything is written. `bw/export.py` emits the lookup-page JSON. A static site on GitHub Pages serves the lookup; Parquet + CSV ship on a GitHub Release.

**Tech Stack:** Python 3.12 (conda env `bps-wilayah`), stdlib `urllib`/`json`/`gzip`/`csv`, `duckdb` (only third-party dep), GitHub Actions, GitHub Pages. No API key: the source is keyless.

**Spec:** `docs/specs/2026-12-02-bps-wilayah-design.md`

## Global Constraints

- Keyless source; this repo must never read, store or reference any API key.
- Only `duckdb` beyond stdlib. Tests are assert-based scripts run `python tests/test_x.py`; no pytest.
- Conda env `bps-wilayah`, Python 3.12; call the env's `python.exe` directly, never `conda run` (vault gotcha). Set `PYTHONIOENCODING=utf-8`.
- Throttle ≥ 1 s between source calls; retry 3× with backoff 5/15/45 s, then raise `SourceError`.
- A failed check exits non-zero **before** any publish. No partial, empty or guessed data is ever published.
- Never infer a mapping from a matching name. A region with no stated counterpart stores `kode_kmd = NULL`, `nama_kmd = NULL`, and is counted.
- Current period pair only: `periode_bps = "2025_1"`, `periode_kmd = "2025"`. Keep `periode_bps`/`periode_kmd` columns so a later multi-period build only changes the PK.
- Attribution, verbatim, on every page and file: `Sumber: Badan Pusat Statistik (BPS), Sistem Informasi Geografis — Kode Relasi Wilayah. Bukan produk resmi BPS; tidak berafiliasi.`
- Code MIT; data redistributed under BPS website terms with the attribution above.
- Lookup page UI in Indonesian; README, code, commits in English.

## Source facts (probed 2026-12-02, binding)

Base `https://sig.bps.go.id/api/v1/kode-relasi`. JSON, no key, browser `User-Agent`.
- `provinces?periode_bps=2025_1&periode_pum=2025` → list of `{kode_bps, nama_bps, kode_pum, nama_pum, periode_bps, periode_pum, level}`. **Param is `periode_pum`, not `periode_kl`.** A wrong/missing param returns a dict `{__PHP_Incomplete_Class_Name: ...}` with HTTP 200 — the silent failure to detect.
- `regencies/{prov_bps}` and `districts/{regency_bps}` → `{kode_bps, nama_bps, kode_pum, nama_pum, level}`, not period-scoped.
- `villages-by-period-and-district/2025_1/2025/{district_bps}` → village list, period in path segments.
- Current pair uses **dotted** Kemendagri codes (`31.74.09.1006`); normalise to digits-only.
- `statistics` → `{total_provinces:38, total_regencies:540, total_districts:7910, total_villages:91016}` (all-period totals; informational only).
- Levels: `prov` kode_bps 2 digits, `kab` 4, `kec` 7, `desa` 10. Kemendagri digits-only lengths: 2 / 4 / 6 / 10.

## Review Focus

1. Wrong/missing period param returns a 200 PHP-object dict: must raise, never parse as empty. Test in Task 1.
2. A kecamatan that returns zero villages (legitimately or as an error): the walk must distinguish and not silently drop its subtree. Test in Task 3.
3. A Kemendagri code whose dotted form reduces to the wrong digit length for its level: must fail the run naming it, never be stored. Test in Task 1.
4. A region with an empty/absent `kode_pum`: stored as NULL counterpart, counted, never name-matched. Test in Task 1.
5. Interrupted walk then resume: a parent already archived is not refetched, and no row is lost or duplicated. Test in Task 3.

---

### Task 0: Scaffold

**Files:**
- Create: `.gitignore` (`data/`, `*.duckdb`, `__pycache__/`, `site/data/`), `LICENSE` (MIT), `environment.yml` (python=3.12, python-duckdb), `bw/__init__.py`

- [ ] **Step 1:** `git init -b main` in `D:\Portofolio\bps-wilayah`; create conda env `bps-wilayah` from `environment.yml`; verify `python.exe -c "import duckdb"`.
- [ ] **Step 2:** Commit the spec, this plan and the scaffold. Message `chore: scaffold and spec`.

### Task 1: Source fetch + parse + normalise

**Files:**
- Create: `bw/source.py`
- Test: `tests/test_source.py`, fixtures `tests/fixtures/*.json` (hand-written in the real response shape plus one real saved response per level)

**Interfaces:**
- Produces:
  - `Row = tuple[str, str, str, str | None, str | None, str | None]` = `(level, kode_bps, nama_bps, kode_kmd, nama_kmd, parent_bps)`
  - `norm_kmd(raw: str | None, level: str) -> str | None`: strips dots/whitespace; returns digits-only, or `None` for empty/None; raises `ShapeError` if the result length ≠ the expected length for `level` (`kab`→4, `kec`→6, `desa`→10, `prov`→2).
  - `parse_list(payload, level: str, parent_bps: str | None) -> list[Row]`: validates the response is a `list` (raises `ShapeError` on a dict, especially one containing `__PHP_Incomplete_Class_Name`); maps each item; empty `kode_pum` → `None` counterpart.
  - `fetch(path: str) -> bytes` (throttled, retried per Global Constraints; raises `SourceError` after last retry)
  - `PERIODE_BPS = "2025_1"`, `PERIODE_KMD = "2025"`, `BASE`, `UA`, `THROTTLE_S = 1.0`, `BACKOFF_S = (5,15,45)`
  - `class SourceError(Exception)`, `class ShapeError(SourceError)`
  - Thin callers returning parsed `list[Row]`: `get_provinces()`, `get_regencies(prov_bps)`, `get_districts(regency_bps)`, `get_villages(district_bps)`. Each sets `level` and `parent_bps` and, for provinces, sends `periode_pum`.
- `level` for each caller: `prov`/`kab`/`kec`/`desa`. `kode_bps` is taken digits-only as returned.

- [ ] **Step 1: Write failing tests**

```python
def test_norm_kmd():
    assert norm_kmd("31.74.09.1006", "desa") == "3174091006"
    assert norm_kmd("31.74", "kab") == "3174"
    assert norm_kmd("", "kab") is None and norm_kmd(None, "kab") is None
    for bad in [("31.74.09", "desa"), ("317", "kab")]:   # wrong length for level
        try: norm_kmd(*bad); assert False
        except ShapeError: pass

def test_parse_list_php_object_raises():      # Review Focus 1
    for bad in ({"__PHP_Incomplete_Class_Name": "x"}, {"message": "err"}):
        try: parse_list(bad, "prov", None); assert False
        except ShapeError: pass

def test_parse_list_maps_and_nulls():         # Review Focus 4
    rows = parse_list(load("regencies_dki.json"), "kab", "31")
    assert ("kab", "3171", "KOTA ADM. JAKARTA SELATAN", "3174", ...) matches one row  # swap preserved
    assert all(r[0] == "kab" and r[5] == "31" for r in rows)
    # a hand-added row with kode_pum "" yields kode_kmd None, nama_kmd None, still present
    assert any(r[1] == "3199" and r[3] is None for r in rows)

def test_parse_real_provinces():
    rows = parse_list(load("provinces_real.json"), "prov", None)
    assert len(rows) == 38 and all(r[5] is None for r in rows)
```

- [ ] **Step 2:** `python tests/test_source.py` fails (ImportError).
- [ ] **Step 3:** Implement. Reuse the harga-pangan `_get` retry/throttle shape (`hp/source.py:92-110`) for `fetch`. The DKI swap is data, not logic — the fixture carries it.
- [ ] **Step 4:** Tests pass.
- [ ] **Step 5:** Commit `feat: kode-relasi fetch, parse, normalise`.

### Task 2: State store + merge

**Files:**
- Create: `bw/store.py`
- Test: `tests/test_store.py`

**Interfaces:**
- Consumes: `Row` from Task 1.
- Produces:
  - `open_state(state_dir: Path) -> con`: loads `bridge.parquet` and `run_log.parquet` if present, else creates empty tables.
  - `merge(con, rows: list[Row], fetched_at: datetime) -> dict` returns `{"new": int, "changed": int}`. Idempotent: same rows twice give an identical `bridge` and 0 changed on the second pass.
  - `save_state(con, state_dir: Path)`: writes `bridge.parquet` (zstd) and `run_log.parquet` atomically (temp then `os.replace`).
  - `log_run(con, started_at, status, stats: dict)`: one row, `run_id` a uuid4 hex, `stats` via `json.dumps`.
- Schema (copy into `open_state`):
  - `bridge(level VARCHAR, kode_bps VARCHAR, nama_bps VARCHAR, kode_kmd VARCHAR, nama_kmd VARCHAR, parent_bps VARCHAR, periode_bps VARCHAR, periode_kmd VARCHAR, first_seen TIMESTAMP, last_seen TIMESTAMP, PRIMARY KEY (level, kode_bps))`
  - `run_log(run_id VARCHAR, started_at TIMESTAMP, status VARCHAR, stats JSON)`
- `merge` sets `periode_bps`/`periode_kmd` from the Task 1 constants on every row. Stage rows via a temp CSV + `read_csv` (harga-pangan measured `executemany` as unusably slow; see its store.py). A duplicate `(level, kode_bps)` within `rows` raises `ValueError` before any write, inside one transaction with rollback on error.

- [ ] **Step 1: Failing tests:** `test_insert`, `test_idempotent` (second identical merge → 0 changed, identical table), `test_changed_name` (same key, new `nama_kmd` → changed logged, value updated), `test_duplicate_rows_rejected`, `test_save_reopen_roundtrip`.
- [ ] **Step 2:** Fail. **Step 3:** Implement. **Step 4:** Pass.
- [ ] **Step 5:** Commit `feat: bridge store and merge`.

### Task 3: Tree walk + raw archive (resumable)

**Files:**
- Create: `bw/build.py`
- Test: `tests/test_build.py` (monkeypatch `bw.source.get_*` with fixtures; no network)

**Interfaces:**
- Consumes: Tasks 1–2.
- Produces:
  - `walk(raw_dir: Path, fetched_at, on_rows) -> dict`: provinces → for each, regencies → for each, districts → for each, villages. Calls `on_rows(list[Row])` per fetched node. Returns counts per level in a dict.
  - Raw files `<raw_dir>/<level>/<parent_or_self>.json.gz`, one per fetched node, written only after a successful parse. A node whose raw file exists is skipped (its rows re-read from the archive, so merge still sees them). This is the resume mechanism.
  - `ZERO_OK_LEVELS = {"kec"}`: a kecamatan returning zero villages is allowed (some have none); a province/regency/district returning zero children fails the walk (Review Focus 2).
- Flow: a crash mid-walk leaves archived nodes intact; a rerun skips them and continues. Every village node's `parent_bps` is its district.

- [ ] **Step 1: Failing tests:** `test_walk_full` (small 2-province fixture tree → expected row counts per level, every desa row has its kecamatan as parent), `test_resume_skips_archived` (pre-create one province's raw files → its `get_*` not called, rows still present), `test_zero_villages_ok` (a kecamatan with no villages does not fail; its siblings still processed), `test_zero_regencies_fails` (a province with no regencies raises).
- [ ] **Step 2:** Fail. **Step 3:** Implement. **Step 4:** Pass.
- [ ] **Step 5:** Commit `feat: resumable four-level walk`.

### Task 4: Checks

**Files:**
- Create: `bw/checks.py`
- Test: `tests/test_checks.py`

**Interfaces:**
- Produces: `check(con) -> list[str]` (empty = pass). Checks, each contributing one message:
  - **forward uniqueness:** a `kode_bps` within one level with two distinct non-null `kode_kmd` → fail. (PK already blocks duplicate keys; this catches a key appearing once but mapped inconsistently across a rebuild — assert via a GROUP BY over `(level, kode_bps)` on `kode_kmd` distinct count.)
  - **reverse duplicates:** a non-null `kode_kmd` under two `kode_bps` at the same level → **message prefixed `INFO`**, not a failure (legitimate merge). Counted in the returned list but the caller treats `INFO`-prefixed lines as non-fatal.
  - **referential:** every non-`prov` row whose `parent_bps` is not found among the level-above `kode_bps` → fail.
  - **level counts:** any level with 0 rows → fail.
  - **normalisation:** any `kode_kmd` whose length ≠ expected for its level → fail (defence in depth; Task 1 should have caught it).

- [ ] **Step 1: Failing tests:** `test_pass_clean`, `test_forward_dup_fails`, `test_reverse_dup_is_info` (message starts `INFO`, caller-fatal filter leaves nothing), `test_orphan_parent_fails`, `test_empty_level_fails`.
- [ ] **Step 2:** Fail. **Step 3:** Implement. **Step 4:** Pass.
- [ ] **Step 5:** Commit `feat: bridge checks`.

### Task 5: CLI

**Files:**
- Create: `bw/cli.py` (entry `python -m bw.cli {backfill,refresh} --state data/state --raw data/raw`)
- Test: `tests/test_cli.py` (monkeypatched source; no network)

**Interfaces:**
- Consumes: Tasks 1–4.
- Produces: `run(kind, state_dir, raw_dir) -> int` — 0 ok, 1 check failed, 2 source/unexpected error.
  - `backfill`: full walk (all four levels), resumable.
  - `refresh`: walk only `prov`/`kab`/`kec` (fast), re-merge them, run checks; villages untouched. For the monthly cron drift check.
- Flow: `walk` (→ `merge` per node) → `check` → fatal messages (non-`INFO`) present → `log_run("check_failed")`, write only `run_log`, exit 1. A `SourceError` → `log_run("source_failed")`, exit 2. Any other exception caught at top of `run` → `log_run("error")` with `repr`, exit 2 (reraise `KeyboardInterrupt`/`SystemExit`). On success → `save_state` + `log_run("ok", stats)`.
- A run that fetched 0 rows AND has 0 rows in `bridge` → raise `SourceError` (refuse to publish empty).
- Print one line per province processed so a long walk is observable.

- [ ] **Step 1: Failing tests:** `test_backfill_happy` (exit 0, `bridge.parquet` exists, row counts match fixture), `test_source_failure_keeps_state` (source raises mid-walk; exit 2; a pre-existing `bridge.parquet` byte-identical), `test_check_failure_keeps_state` (force a check fail; exit 1; state untouched; `run_log` gained a `check_failed` row), `test_resume` (pre-archived province not refetched).
- [ ] **Step 2:** Fail. **Step 3:** Implement. **Step 4:** Pass.
- [ ] **Step 5:** Commit `feat: CLI backfill and refresh`.
- [ ] **Step 6 (manual, local):** run `backfill` against the real source. Report duration, rows per level, and any `INFO` reverse-duplicate count. `data/` is gitignored.

### Task 6: Export + Release sync + CI

**Files:**
- Create: `bw/export.py`, `scripts/sync.sh`, `.github/workflows/refresh.yml`
- Test: `tests/test_export.py`

**Interfaces:**
- `export(con, out: Path)`: writes `out/index.json` `{updated, periode, attribution, counts: {prov,kab,kec,desa}, downloads: {<file>: <release url>}}` and `out/regions.json` — a compact array for client-side search: `[[level, kode_bps, nama_bps, kode_kmd, nama_kmd, parent_bps], ...]`. Compact separators, `ensure_ascii=False`, atomic write.
- Also emit `bridge.csv` beside the Parquet (the spec promises a CSV download).
- `sync.sh pull|push`: adapt harga-pangan's `scripts/sync.sh` (same `release_id`/`list_assets` pure-bash helpers — **no `printf | head` pipe**, that SIGPIPEd on Actions; see harga-pangan gotcha). Assets: `bridge.parquet`, `bridge.csv`, `run_log.parquet` on tag `data`; monthly raw tarball on tag `raw`. `push` refuses if `bridge.parquet` is missing/empty; `pull` dies unless the `data` release has all state files.
- `refresh.yml`: `workflow_dispatch` + monthly cron (`0 2 1 * *`); pull → `python -m bw.cli refresh` → push only on exit 0 (run_log always pushed on failure) → export → `upload-pages-artifact`/`deploy-pages` in a `deploy` job `needs:` the run job. Pin `duckdb==<env version>`. Permissions minimal; `persist-credentials: false`.

- [ ] **Step 1: Failing tests:** `test_index_has_attribution` (exact string), `test_regions_json_compact_and_valid`, `test_export_requires_bridge` (missing table raises).
- [ ] **Step 2:** Fail. **Step 3:** Implement `export.py`; validate `sync.sh` with `bash -n` + a fake-`gh` harness outside the repo; parse the YAML. **Step 4:** Pass.
- [ ] **Step 5:** Commit `feat: export, release sync, CI`.

### Task 7: Lookup page (designer)

**Files:**
- Create: `site/` (owned by `lil-slim:designer`)

- [ ] **Step 1:** Designer builds the lookup page against a real sample export (from Task 5's backfill): one search box over `regions.json`, results showing BPS code, Kemendagri code, level and parent chain, both systems side by side; download links + attribution on the page; data path `./data/`, no silent fallback, explicit error state; starts from harga-pangan's DESIGN.md "The Data Desk". Verify in a browser at desktop and 390 px.
- [ ] **Step 2:** Add the Pages deploy to `refresh.yml` if not already wired. Commit `feat: region lookup page`.

### Task 8: README

**Files:** Create `README.md`

- [ ] **Step 1:** Write it: what it is and the join-correctness why (the Jakarta swap, the Papua mismatch, as concrete examples), the attribution string, download URLs, the schema, a DuckDB one-liner reading the Release URL, the single-period scope and how to extend to history, a mermaid flow, measured counts from the backfill, and a "possible next project" line about indicators. Cite the source with access date and link.
- [ ] **Step 2:** Commit `docs: README`.
