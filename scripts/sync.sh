#!/usr/bin/env bash
# Release sync for bps-wilayah state.
#   sync.sh pull
#   sync.sh push [--run-log-only]
# `data` release: bridge.parquet, bridge.csv, run_log.parquet. `raw` release: raw-<period>.tar.gz
# (ONE asset: the period holds ~8,500 small files and a release caps at 1000 assets).
# push needs bridge.csv: run `python -m bw.export` first (it writes data/state/bridge.csv). pull skips the CSV.
# Env: SYNC_ROOT (default: repo root), GH_REPO / GH_TOKEN (read by gh).
set -euo pipefail
# command substitutions must not swallow die/errexit (bash clears -e in them by default)
shopt -s inherit_errexit 2>/dev/null || true

ROOT=${SYNC_ROOT:-$(cd "$(dirname "$0")/.." && pwd)}
STATE=$ROOT/data/state
RAW=$ROOT/data/raw
PERIOD=2025_1   # periode_bps; raw files live under $RAW/$PERIOD/<level>/<key>.json.gz
TARBALL=raw-$PERIOD.tar.gz
STATE_FILES=(bridge.parquet bridge.csv run_log.parquet)
NOTES="Sumber: Badan Pusat Statistik (BPS), Sistem Informasi Geografis — Kode Relasi Wilayah. Bukan produk resmi BPS; tidak berafiliasi."

die() { echo "sync.sh: $*" >&2; exit 1; }

# Release id for a tag: prints the id, prints nothing on a confirmed 404, dies on anything else
# (auth, network, 5xx, unparsable). Never guess "absent" from error text.
release_id() {
  local out first status
  out=$(gh api -i "repos/{owner}/{repo}/releases/tags/$1" 2>/dev/null) || true
  # Pure bash, no pipe: `printf | head -n1` makes head exit on the first line, and with
  # `set -o pipefail` that SIGPIPE fails the whole script on Linux (it did on the first
  # Actions run of harga-pangan; Git Bash on Windows tolerated it).
  first=${out%%$'\n'*}        # first line, e.g. "HTTP/2.0 404 Not Found"
  first=${first%$'\r'}        # strip CR
  status=${first#* }          # drop "HTTP/x.y "
  status=${status%% *}        # keep the code
  case $status in
    200) gh api "repos/{owner}/{repo}/releases/tags/$1" --jq .id ;;
    404) return 0 ;;
    *) die "release lookup for tag '$1' failed (HTTP ${status:-none}); refusing to guess" ;;
  esac
}

# All asset names of a release id, paginated (`gh release view --json assets` may cap at 100).
list_assets() { gh api --paginate "repos/{owner}/{repo}/releases/$1/assets?per_page=100" --jq '.[].name'; }

# Id of a release, creating it first only if the lookup confirmed 404.
ensure_release() { # tag title
  local id
  id=$(release_id "$1") || exit 1
  if [ -z "$id" ]; then
    gh release create "$1" --title "$2" --notes "$NOTES" --latest=false >/dev/null
    id=$(release_id "$1") || exit 1
    [ -n "$id" ] || die "created release '$1' but cannot look it up"
  fi
  printf '%s\n' "$id"
}

pull() {
  local id names f rid rnames
  mkdir -p "$STATE" "$RAW"
  # The data release must be seeded (local `sync.sh push`) before CI runs: an empty or partial state
  # would give the checks no baseline and the next push would publish a short dataset.
  id=$(release_id data)
  [ -n "$id" ] || die "release 'data' does not exist; seed it first with a local 'scripts/sync.sh push'"
  names=$(list_assets "$id")
  for f in "${STATE_FILES[@]}"; do
    grep -qxF "$f" <<<"$names" || die "release 'data' lacks $f; seed it first with a local 'scripts/sync.sh push'"
  done
  gh release download data --pattern '*.parquet' --clobber --dir "$STATE"
  rid=$(release_id raw)
  if [ -n "$rid" ]; then
    rnames=$(list_assets "$rid")
    if grep -qxF "$TARBALL" <<<"$rnames"; then
      gh release download raw --pattern "$TARBALL" --clobber --dir "$RAW"
      tar -xzf "$RAW/$TARBALL" -C "$RAW"
      rm -f "$RAW/$TARBALL"
    else
      echo "pull: no $TARBALL yet"
    fi
  else
    echo "pull: no raw release yet"
  fi
}

push() {
  local only_log=0 f did rid have tmp
  while [ $# -gt 0 ]; do
    case $1 in
      --run-log-only) only_log=1 ;;
      *) die "unknown push arg: $1" ;;
    esac
    shift
  done

  if [ "$only_log" = 1 ]; then
    # Never creates `data`: a release holding only run_log would look seeded.
    if [ ! -s "$STATE/run_log.parquet" ]; then
      echo "push: no run_log.parquet, nothing to record" >&2
      return 0
    fi
    did=$(release_id data)
    [ -n "$did" ] || die "release 'data' does not exist; run_log not uploaded"
    gh release upload data "$STATE/run_log.parquet" --clobber
    return 0
  fi

  # Guard: never publish an empty dataset. Only a full push passing this may create releases.
  for f in "${STATE_FILES[@]}"; do
    [ -s "$STATE/$f" ] || die "refusing to push: $STATE/$f missing or empty"
  done

  rid=$(ensure_release raw "raw responses")
  did=$(ensure_release data "data (rolling state)")
  have=$(list_assets "$rid")   # paginated; a failure here aborts before any upload

  # Raw first, state last: a failure midway leaves the published state untouched and a rerun redoes the rest.
  if [ -d "$RAW/$PERIOD" ]; then
    tmp=$(mktemp -d)
    trap "rm -rf '$tmp'" EXIT
    # pull restored the whole period, so a plain re-tar is complete. `have` is the full paginated
    # listing: --clobber only when the remote copy is confirmed present.
    tar -czf "$tmp/$TARBALL" --exclude='*.tmp' -C "$RAW" "$PERIOD"
    if grep -qxF "$TARBALL" <<<"$have"; then
      gh release upload raw "$tmp/$TARBALL" --clobber
    else
      gh release upload raw "$tmp/$TARBALL"
    fi
  else
    echo "push: no $RAW/$PERIOD, raw archive not uploaded" >&2
  fi

  # ponytail: not atomic. Assets are replaced one by one; a mid-upload failure can leave bridge.csv
  # from a different generation than bridge.parquet. A missing state file stops the next `pull`
  # (it requires all three). Upgrade: a versioned release per run plus a pointer asset.
  for f in "${STATE_FILES[@]}"; do
    gh release upload data "$STATE/$f" --clobber
  done
}

cmd=${1:-}; [ $# -eq 0 ] || shift
case $cmd in
  pull) pull "$@" ;;
  push) push "$@" ;;
  *) die "usage: sync.sh pull | push [--run-log-only]" ;;
esac
