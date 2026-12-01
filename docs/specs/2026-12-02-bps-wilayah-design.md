---
status: approved
date: 2026-12-02
---

# bps-wilayah: BPS ↔ Kemendagri region bridge

## Intent

A free public data product, portfolio piece #2 and companion to `v0rein/harga-pangan`. One dataset: every Indonesian region code in BPS's statistical system (Wilkerstat) mapped to its Kemendagri administrative counterpart, at all four levels, published as Parquet with a plain lookup page.

### Why

- **Joining Indonesian government data by region code silently produces wrong results.** In DKI Jakarta the two systems swap five city codes: BPS `3171` is Jakarta Selatan, which is Kemendagri `31.74`, while Kemendagri `31.71` is Jakarta Pusat. In Papua, BPS `9101` (Fak Fak) is Kemendagri `92.03`. Nothing errors; you get the wrong city.
- **Satu Data Indonesia standardised on Kemendagri codes.** So BPS data, keyed only to BPS codes, is awkward to join with the rest of government data.
- **BPS publishes the crosswalk** at `sig.bps.go.id/kode-relasi`, but only as an interactive lookup, one district at a time. There is no bulk, queryable copy. This product is that copy.

## Users

- **Primary: data engineers and analysts** who must join BPS statistics to Kemendagri-keyed data (budgets, population registers, village programmes) and need the join to be correct. The audience is people writing joins, which is why the primary artifact is a clean table, not a chart.
- **Secondary: anyone** who needs one region's codes across both systems, served by a lookup page; and recruiters reading the repo.

## Goals

- All four levels (provinsi, kab/kota, kecamatan, desa) for the **current period pair** (BPS `2025_1` → Kemendagri `2025`), as Parquet. Each row carries both codes, both names, the level and the parent BPS code.
- About 91,016 villages, 7,910 kecamatan, 540 kab/kota, 38 provinsi: ~99,500 rows.
- **Correctness checks** that fail the run loudly (see Checks).
- A static **lookup page**: type a region name, see its BPS and Kemendagri codes and its parent chain.
- Bulk downloads (Parquet + CSV) with a one-line DuckDB example.
- **Zero cost indefinitely,** same free infrastructure as harga-pangan. **No API key: this source is keyless.**

## Non-goals

- Indicators (population, poverty, etc.). A possible separate project later (see "Possible next project"); not built now. Nothing in this repo touches the BPS WebAPI or any key.
- Historical period pairs (2019–2024). The current mapping is what almost every join needs. Older pairs are a later addition if anyone asks; the schema leaves room (see "left to the builder").
- Postal codes, boundary polygons, maps, GIS.
- A live JSON API.

## Anti-goals (failure even if it works)

- **A guessed mapping.** If BPS's table does not state a counterpart for a code, the row is stored with a null counterpart and counted, never inferred from a matching name. Name-matching is the exact trap this product removes.
- **A silent-failure publish.** The bridge API returns a broken PHP object with HTTP 200 for a malformed request (see Source facts). Any such response fails the run; it is never parsed as empty and published.
- **Implying BPS endorsement.** No "official" wording; attribution states it is unofficial.
- **Stale data presented as current.** Every page and file states the BPS period it reflects, as the BPS terms require.

## Source facts (probed 2026-12-01/02)

Base `https://sig.bps.go.id/api/v1/kode-relasi`. JSON, **no key**. `robots.txt` is `Disallow:` (nothing disallowed).

- `statistics` → `{total_data: 552497, total_provinces: 38, total_regencies: 540, total_districts: 7910, total_villages: 91016, levels: 4}`. These totals span all periods; the current period's own counts are validated from the fetched data, not this endpoint (see Checks).
- `period-mapping` → 6 pairs. The current pair is `periode_bps=2025_1`, `periode_pum=2025`.
- `provinces?periode_bps=2025_1&periode_pum=2025` → list of 38 `{kode_bps, nama_bps, kode_pum, nama_pum, periode_bps, periode_pum, level}`.
  - **The query param is `periode_pum`, not `periode_kl`.** With a wrong or missing param it returns a dict `{__PHP_Incomplete_Class_Name: ...}` with HTTP 200. That is the silent failure the run must detect.
- `regencies/{prov_bps}` → kab/kota list. `districts/{regency_bps}` → kecamatan list. Both return `{kode_bps, nama_bps, kode_pum, nama_pum, level}` and are **not period-scoped** (same rows with or without a period; `periode_*` null). For a current-period-only build this is fine: they reflect the current master.
- `villages-by-period-and-district/{periode_bps}/{periode_kl}/{district_bps}` → village list, period-scoped via **path segments**. Example `2025_1/2025/3171010` → 6 villages.
- **Kemendagri code format varies by period.** `2024_1/2022` returned `3174091006`; `2025_1/2025` returned `31.74.09.1006`. The current pair uses the **dotted** form. Both are normalised to one canonical digits-only form on ingest.
- `region/{code}` → one row plus `parent_code`. `search?q=...&per_page=N` → paginated.
- `download/xlsx` returns 6,288 bytes and is not a usable bulk export; ignore it.

### Verified facts that shaped this design
- **Join to future indicators works:** the BPS WebAPI's region dimension (`vervar`) uses the same codes as this bridge's `kode_bps` (confirmed: DKI kab codes `3101/3171/3172/3173/3174/3175` match exactly). Recorded so a later indicator project can rely on it.
- **No empty `kode_pum`** found across sampled provinces (11, 31, 94); every region had a counterpart. Handled defensively anyway.
- **Province count is period-specific:** 38 in `2024_1`, 34 in `2019_1`. Confirms a period pair must be pinned; this build pins the latest.

## Approaches considered

| | Approach | Trade-off |
|---|---|---|
| **A** | Bridge as its own complete product; indicators a separate later decision. | Two things to maybe build, but the bridge is keyless, ships complete, and stands alone if indicators never follow. |
| B | One repo, bridge + indicators together. | Broader skills shown, but entangles a keyless dataset with key handling and a dashboard, and delays "done". |
| C | Add BPS to harga-pangan. | Reuses the pipeline but muddies a single-purpose repo; different cadence and auth. |

**Picked: A, bridge-only for now (user, 2026-12-02).** Indicators are explicitly optional and, if built, will be their own project. This repo never handles a key.

**Scope within A (user, 2026-12-02):** current period pair only, all four levels including all villages. About 8,500 fetch calls (see Fetch), roughly 2.5 hours once, locally.

## Decided design

**Repo:** `v0rein/bps-wilayah`, public, MIT. Separate from harga-pangan.

**Stack:** same as harga-pangan — Python 3.12 in conda env `bps-wilayah` (call its `python.exe` directly, never `conda run`); stdlib `urllib`; `duckdb` the only third-party dep; assert-based tests, no pytest; GitHub Actions cron, Release assets for state, Pages for the lookup page. Set `PYTHONIOENCODING=utf-8` on Windows.

### Model

```
bridge(level, kode_bps, nama_bps, kode_kmd, nama_kmd, parent_bps,
       periode_bps, periode_kmd, first_seen, last_seen)
  PK (level, kode_bps)
dim_period(periode_bps, periode_kmd, fetched_at)
```

- `level` ∈ `prov`, `kab`, `kec`, `desa`.
- `kode_bps`: digits only, as BPS returns it (2 / 4 / 7 / 10 digits by level).
- `kode_kmd`: normalised to **digits only** (`31.74.09.1006` → `31740910​06`... stored as `3174091006`). A value that, stripped of dots, is not the expected length for its level is a parse error, never stored.
- `parent_bps`: the BPS code one level up (null for `prov`). Derived from the fetch tree, not guessed.
- A region with no counterpart keeps `kode_kmd = NULL` and `nama_kmd = NULL`.
- Single period, so the PK is `(level, kode_bps)`. A later multi-period build would extend it to include `periode_bps`; noted for the builder.

### Fetch (one-time, local, resumable)

Walk the tree for the current pair:
1. `provinces` with `periode_pum` set → 38.
2. `regencies/{prov}` for each province → ~540.
3. `districts/{regency}` for each kab/kota → ~7,910.
4. `villages-by-period-and-district/2025_1/2025/{district}` for each kecamatan → ~7,910 calls returning ~91,016 villages.

~8,500 calls total. Throttle ≥1 s (harga-pangan convention), retry 3× with backoff, redact nothing sensitive (no key here) but keep the same `SourceError` discipline. **Resumable:** each level's raw responses archived per parent code; a rerun skips parents already archived. `daily`/scheduled runs refetch only the top three levels (fast) and spot-check village counts; a full village rewalk is manual, since the source changes ~yearly.

### Checks (fail the run, exit non-zero, publish nothing)

- **Broken-object:** any response that is a dict containing `__PHP_Incomplete_Class_Name`, or a list where one is expected but a dict arrived.
- **Forward uniqueness:** within the period, one `kode_bps` maps to at most one `kode_kmd`. A violation fails.
- **Reverse duplicates:** one `kode_kmd` under two `kode_bps` is **logged, not failed** — a genuine merge can cause it. Count goes to `run_log`.
- **Referential:** every non-`prov` row's `parent_bps` exists at the level above. A missing parent fails.
- **Totals:** per-level counts compared against the fetched tree's own internals (parents × children reconciled), not the all-period `statistics` endpoint. A count of 0 at any level fails.
- **Normalisation:** every `kode_kmd` reduces to the expected digit length for its level, or the run fails naming the offender.

### Hosting

Same as harga-pangan: public repo; GitHub Actions (`workflow_dispatch` + a monthly cron that refetches the cheap upper levels and flags if village totals drifted); `bridge.parquet` + a CSV on a rolling `data` Release; raw responses archived per month on a `raw` Release; lookup page on Pages, fed by a small precomputed JSON index.

### Lookup page (UI owned by the designer)

A single search box: type a region name or code, see every matching region with its BPS code, Kemendagri code, level and parent chain, both systems side by side. Download links and attribution on the page. The harga-pangan design system (DESIGN.md "The Data Desk") is the starting reference so the two companion sites feel related; the designer adapts it.

### Attribution (every page and file)

> Sumber: Badan Pusat Statistik (BPS), Sistem Informasi Geografis — Kode Relasi Wilayah. Bukan produk resmi BPS; tidak berafiliasi. Diakses <tanggal>, <tautan>.

**Language:** lookup page in Indonesian; README, code and commits in English; region names stay as BPS publishes them.

## Left to the builder

- Exact throttle, retry and backoff values, and the raw-archive layout that makes the walk resumable per parent code.
- Parquet partitioning (likely by `level`).
- Whether to also emit a `wide` convenience table (one row per region, columns for each system) beside the long `bridge` table.
- The monthly-cron drift check: what village-count delta is worth surfacing.
- The lookup page's search mechanism (client-side over the JSON index vs a prebuilt index) and chart/table library — designer's call.
- Schema room for future period pairs: keep `periode_bps`/`periode_kmd` columns now so a multi-period build only changes the PK.

## Possible next project (not committed)

An indicator warehouse keyed to this bridge, built as its own repo consuming this one's Release. It would introduce the BPS WebAPI key (Actions secret, never in source), ~10 headline series, and a revision log. Decide after the bridge ships. The verified `vervar == kode_bps` fact above means the join is ready when it is.
