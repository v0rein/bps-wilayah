# bps-wilayah

Every Indonesian region code in BPS's statistical system mapped to its Kemendagri administrative counterpart, as one Parquet file.

> Sumber: Badan Pusat Statistik (BPS), Sistem Informasi Geografis — Kode Relasi Wilayah. Bukan produk resmi BPS; tidak berafiliasi.

## Why this exists

Indonesian government data uses two region-code systems, and **joining on them silently returns the wrong place.**

In DKI Jakarta only Kepulauan Seribu matches; the five city codes are swapped:

| Region | BPS code | Kemendagri code |
|---|---|---|
| Kota Jakarta Selatan | `3171` | `3174` |
| Kota Jakarta Pusat | `3173` | `3171` |

So a join keyed on `3171` silently moves data from South Jakarta to Central Jakarta. Nothing errors. In Papua it is worse: Kab. Sarmi is BPS `9419` but Kemendagri `9110`, a different province prefix entirely.

Satu Data Indonesia standardised on Kemendagri codes, so BPS statistics keyed only to BPS codes are awkward to join with budgets, population registers or village programmes. BPS does publish the crosswalk, but only as an interactive lookup, one district at a time. This is the bulk, queryable copy.

## What's in it

Measured from the published archive, period BPS `2025_1` → Kemendagri `2025`.

| Level | Rows |
|---|---|
| Provinsi | 38 |
| Kabupaten/Kota | 540 |
| Kecamatan | 7,909 |
| Desa/Kelurahan | 84,280 |
| **Total** | **92,767** |

## Download

No account, no key, no API.

| File | Contents |
|---|---|
| [`bridge.parquet`](https://github.com/v0rein/bps-wilayah/releases/download/data/bridge.parquet) | the mapping, all four levels |
| [`bridge.csv`](https://github.com/v0rein/bps-wilayah/releases/download/data/bridge.csv) | the same, as CSV |
| [`run_log.parquet`](https://github.com/v0rein/bps-wilayah/releases/download/data/run_log.parquet) | one row per pipeline run, including every repair and conflict |

Raw API responses are archived separately on the [`raw`](https://github.com/v0rein/bps-wilayah/releases/tag/raw) release, so the whole dataset can be rebuilt from source.

### Query it without downloading

```sql
INSTALL httpfs; LOAD httpfs;

-- the Jakarta swap, straight from the published file
SELECT nama_bps, kode_bps, kode_kmd
FROM 'https://github.com/v0rein/bps-wilayah/releases/download/data/bridge.parquet'
WHERE level = 'kab' AND kode_bps LIKE '31%'
ORDER BY kode_bps;
```

Translate a BPS-keyed table to Kemendagri codes:

```sql
SELECT t.*, b.kode_kmd
FROM my_bps_keyed_table t
LEFT JOIN 'https://.../bridge.parquet' b
  ON b.level = 'kab' AND b.kode_bps = t.kode_bps;
-- LEFT JOIN on purpose: a NULL kode_kmd means BPS states no counterpart.
-- Never fall back to matching on name; that is the bug this dataset removes.
```

## Schema

```
bridge(level VARCHAR,        -- 'prov' | 'kab' | 'kec' | 'desa'
       kode_bps VARCHAR,     -- BPS Wilkerstat code: 2/4/7/10 digits by level
       nama_bps VARCHAR,
       kode_kmd VARCHAR,     -- Kemendagri code, digits only: 2/4/6/10. NULL = no counterpart
       nama_kmd VARCHAR,
       parent_bps VARCHAR,   -- BPS code one level up; NULL for prov
       periode_bps VARCHAR,  -- '2025_1'
       periode_kmd VARCHAR,  -- '2025'
       first_seen TIMESTAMP,
       last_seen TIMESTAMP)
  PRIMARY KEY (level, kode_bps)
```

Kemendagri codes are stored digits-only. The source writes them inconsistently across periods (`31.74.09.1006` in one, `3174091006` in another), so one canonical form is stored and the original is kept in the raw archive.

## What the numbers mean

**`kode_kmd IS NULL` means BPS states no counterpart** — 526 rows (515 desa, 11 kecamatan). It is never a gap this pipeline introduced, and never filled in by guessing from a name.

**Three defects in BPS's API surfaced while building this.** Each is recorded in `run_log`, so the dataset documents what was corrected rather than hiding it.

1. **23 regency codes lost a trailing zero.** The API renders codes as decimals, so Klaten's `33.10` arrives as `"33.1"`. These are repaired *only* where the region's own kecamatan prove the answer: Klaten's districts are `33.10.01`, `33.10.02`, …, so the parent is `33.10`.

   Padding the number instead would have been wrong. Sarmi's raw value is `"91.1"` under BPS province `94`; padding the BPS code gives `9410`, a different real region. Deriving from the children gives `9110`.

2. **A `0` placeholder means "no counterpart."** BPS sends `kode_pum = '0'` and `nama_pum = '0'` for some regions. Stored as NULL and counted, never repaired.

3. **Six villages are listed twice with two different counterparts.** For example BPS `1107080042` maps to both `11.05.02.2021` (BLANG GEUNANG) and `11.05.02.2062` (BATU JAYA). The table holds one row per BPS code and there is no basis to choose, so these are stored with `kode_kmd` NULL and both candidates recorded in `run_log`.

**622 kecamatan have no village mapping in the source** (7.9%), concentrated in Papua provinces `91` and `94`. BPS's crosswalk returns no villages for them; this is upstream coverage, not a fetch failure.

## Scope

- **One period pair:** BPS `2025_1` → Kemendagri `2025`, the current mapping. Historical pairs (2019–2024) exist in the source and are not included; the schema keeps the period columns so adding them only changes the primary key.
- **No indicators.** This is the region dimension only. BPS's statistics API uses these same `kode_bps` values, so an indicator dataset can join straight onto it.
- No postal codes, boundary polygons or GIS.

## How it runs

```mermaid
flowchart LR
    SIG[sig.bps.go.id kode-relasi API] -->|prov -> kab -> kec -> desa| RAW[raw/*.json.gz]
    RAW --> PARSE[parse + normalise]
    PARSE --> REPAIR[repair from child codes]
    REPAIR --> MERGE[merge into bridge]
    MERGE --> GATE{checks}
    GATE -->|fail| LOG[run_log only, exit non-zero]
    GATE -->|pass| REL[GitHub Release]
    REL --> SITE[GitHub Pages lookup]
```

```bash
python -m bw.cli backfill --state data/state --raw data/raw   # full walk, once, resumable
python -m bw.cli refresh  --state data/state --raw data/raw   # prov/kab/kec only, drift check
```

The full walk is about 8,500 requests at no more than one per second, roughly three hours, and resumes from its archive if interrupted.

Exit codes: `0` success, `1` a check failed, `2` the source failed or an unexpected error. On any non-zero exit the published dataset is untouched and only `run_log` is written — **a bad run is recorded, never published.**

Five checks gate every run: forward uniqueness, referential integrity across levels, per-level row counts, code normalisation, and a structural check for rows with no key or an unknown level. Reverse duplicates are reported but not fatal, because a genuine merge can cause them.

**Fetching and publishing are split, on purpose.** `backfill` and `refresh` fetch from `sig.bps.go.id` and must run on a trusted network (locally). From GitHub's hosted runners that host sits behind a Fortinet TLS-intercepting appliance that presents a device-signed certificate; the pipeline refuses it rather than trust a middlebox, which is the verification gate working as intended. So the GitHub Actions workflow never fetches — it only reads the published Release, rebuilds the lookup JSON, and deploys the page (monthly and on demand). Re-running the source fetch is a local command, done when BPS publishes a new Wilkerstat period (about yearly). The source changing roughly once a year is why this cadence costs nothing.

Release assets hold the state; GitHub Pages serves the lookup page. No server, no database.

## Development

```bash
conda env create -f environment.yml
conda activate bps-wilayah
for t in source store build checks cli export; do python tests/test_$t.py; done
```

Only dependency beyond the standard library is `duckdb`. Tests are plain assert scripts — no pytest. On Windows set `PYTHONIOENCODING=utf-8`.

Design doc: [`docs/specs/2026-12-02-bps-wilayah-design.md`](docs/specs/2026-12-02-bps-wilayah-design.md).
Implementation plan: [`docs/plans/2026-12-02-bps-wilayah.md`](docs/plans/2026-12-02-bps-wilayah.md).

## License

Code: MIT. Data: published by BPS and redistributed here with attribution, under no additional license from this project. Cite BPS with the access date and a link to the source, as their terms require.
