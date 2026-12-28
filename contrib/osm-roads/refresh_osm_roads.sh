#!/usr/bin/env bash
set -euo pipefail
umask 077

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
UPDATER="$ROOT/update_osm_roads.sh"
LOG_DIR="${OSM_ROADS_LOG_DIR:-$ROOT/logs}"
LOCK_FILE="${OSM_ROADS_LOCK:-$ROOT/.osm_roads_refresh.lock}"
KEEP_DAYS="${OSM_ROADS_KEEP_DAYS:-365}"

if [[ ! -x "$UPDATER" ]]; then
  echo "error: updater not executable: $UPDATER" >&2
  exit 1
fi

mkdir -p "$LOG_DIR"
find "$LOG_DIR" -maxdepth 1 -type f -name 'osm_roads_refresh_*.log' \
  -mtime +"$KEEP_DAYS" -delete 2>/dev/null || true

LOG_FILE="$LOG_DIR/osm_roads_refresh_$(date +%Y%m%d_%H%M%S).log"
export OSM_ROADS_LOCK="$LOCK_FILE"

ARGS=("$@")
HAS_SELECTOR=0
for arg in "$@"; do
  case "$arg" in
    --all|--all=*|--states|--state|--states=*|--state=*)
      HAS_SELECTOR=1
      ;;
  esac
done
if [[ "$HAS_SELECTOR" -eq 0 ]]; then
  if [[ -n "${OSM_ROADS_STATES:-}" ]]; then
    ARGS=(--states "$OSM_ROADS_STATES" "${ARGS[@]}")
  else
    ARGS=(--all "${ARGS[@]}")
  fi
fi

{
  printf '%s  osm-roads refresh starting\n' "$(date '+%Y-%m-%d %H:%M:%S %Z')"
  printf 'updater: %s\n' "$UPDATER"
  printf 'args: %s\n' "${ARGS[*]}"
} | tee -a "$LOG_FILE"

set +e
"$UPDATER" "${ARGS[@]}" 2>&1 | tee -a "$LOG_FILE"
RC=${PIPESTATUS[0]}
set -e

if [[ "$RC" -eq 0 ]]; then
  printf '%s  osm-roads refresh complete\n' \
    "$(date '+%Y-%m-%d %H:%M:%S %Z')" | tee -a "$LOG_FILE"
else
  printf '%s  osm-roads refresh FAILED (exit %d)\n' \
    "$(date '+%Y-%m-%d %H:%M:%S %Z')" "$RC" | tee -a "$LOG_FILE" >&2
fi
exit "$RC"
