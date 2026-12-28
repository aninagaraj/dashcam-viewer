#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PYTHON="${OSM_ROADS_PYTHON:-$ROOT/.venv/bin/python}"

if [[ ! -x "$PYTHON" ]]; then
  echo "error: Python environment not found at $PYTHON" >&2
  echo "create it with: python3 -m venv .venv && .venv/bin/pip install -r requirements.txt" >&2
  exit 1
fi

export OSM_ROADS_DB="${OSM_ROADS_DB:-osm_roads}"
export OSM_ROADS_HOST="${OSM_ROADS_HOST:-127.0.0.1}"
export OSM_ROADS_PORT="${OSM_ROADS_PORT:-5433}"
export OSM_ROADS_USER="${OSM_ROADS_USER:-$(id -un)}"

exec "$PYTHON" "$ROOT/update_osm_roads.py" "$@"
