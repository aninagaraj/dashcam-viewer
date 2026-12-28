# osm-roads

Optional PostGIS road-name backend for dashcam GPS annotation.

This component builds a compact road index from OpenStreetMap extracts. The
dashcam annotator can query it for the nearest named or numbered road and then
add that road name to the generated `.ass` sidecar. The core viewer and trip
pipeline work without this component; use `--no-roads` to skip it.

## Layout

```text
contrib/osm-roads/
├── README.md
├── ARCHITECTURE.md
├── schema.sql
├── requirements.txt
├── update_osm_roads.py
├── update_osm_roads.sh
└── refresh_osm_roads.sh
```

`update_osm_roads.sh` runs the Python updater from `.venv`.
`refresh_osm_roads.sh` is an optional wrapper for a scheduler: it acquires a
portable Python `fcntl` lock, writes retained logs, defaults to `--all`, and
exits nonzero on failure.

Runtime and downloaded files (`.venv/`, `data/`, `logs/`, and the lock file)
are ignored by Git.

## Requirements

- Python 3.10+
- PostgreSQL with PostGIS
- `curl`
- network access to Geofabrik

Install the pinned Python dependencies:

```bash
cd contrib/osm-roads
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

## Database setup

Create a database and initialize the schema:

```bash
createdb -h 127.0.0.1 -p 5433 osm_roads
./update_osm_roads.sh --init --states PA,MD,NY,VA
```

The updater reads connection settings from the environment:

```text
OSM_ROADS_HOST       # default 127.0.0.1
OSM_ROADS_PORT       # default 5433
OSM_ROADS_DB         # default osm_roads
OSM_ROADS_USER       # default current OS user
OSM_ROADS_DSN        # full PostgreSQL DSN (takes precedence over the fields above)
PGPASSFILE           # optional non-default .pgpass path
```

Credentials can come from a mode-`0600` `~/.pgpass`, `PGPASSWORD`, or a DSN.
Never commit passwords or connection strings containing secrets.

## Loading and refreshing

```bash
# Initial load of selected states
./update_osm_roads.sh --init --states PA,MD,NY,VA

# Refresh selected states (hash-skip unchanged extracts)
./update_osm_roads.sh --states PA,MD,NY,VA

# Refresh every state currently recorded in road_db_meta
./update_osm_roads.sh --all

# Keep a downloaded extract for a later load
./update_osm_roads.sh --states PA --download-only
./update_osm_roads.sh --states PA --load-only

# Bypass the remote hash check or reload guards
./update_osm_roads.sh --states PA --force

# Show the expected local extract paths without connecting
./update_osm_roads.sh --states PA --dry-run
```

The updater supports all 50 US states plus DC, Puerto Rico, and the U.S. Virgin
Islands. `--all` is dynamic: it selects the states present in `road_db_meta`.
If nothing is loaded yet, use `--init --states ...` first.

The loader:

1. Fetches and validates the remote Geofabrik MD5 (failure aborts the run).
2. Skips unchanged states unless a force flag or `--download-only` is given.
3. Downloads and verifies the state PBF extract when needed.
4. Reads the OSM `lines` layer and keeps drivable through-road classes.
5. Keeps ways with a name, route ref, or both.
6. Splits ways into straight segments, projects to EPSG:5070, and computes
   metric lengths.
7. Bulk-loads a state-specific stage table and validates the segment count.
8. Replaces the state's rows and updates `road_db_meta` in one transaction.
9. Deletes the loaded PBF after a successful transaction.

## Database schema

`schema.sql` creates:

- `road_segments`: one row per straight segment with `osm_id`, `state`,
  `name`, `ref`, `highway`, `oneway`, `length_m`, and `geom`.
- `road_db_meta`: per-state load metadata including source filename, source
  date, source MD5, load time, and segment count.

Indexes support nearest-road queries and state reloads. Geometry and lengths
use EPSG:5070 for metric distance calculations.

## Matching query

The dashcam annotator batches GPS points through a query shaped like this:

```sql
WITH points AS (
    SELECT *
    FROM unnest(:ids, :lats, :lons, :states)
         AS p(idx, lat, lon, state)
)
SELECT p.idx, r.name, r.ref, r.highway,
       ST_Distance(
           r.geom,
           ST_Transform(ST_SetSRID(ST_MakePoint(p.lon, p.lat), 4326), 5070)
       ) AS distance
FROM points p
CROSS JOIN LATERAL (
    SELECT name, ref, highway, geom
    FROM road_segments
    WHERE state = p.state
      AND ST_DWithin(
          geom,
          ST_Transform(ST_SetSRID(ST_MakePoint(p.lon, p.lat), 4326), 5070),
          20
      )
    ORDER BY geom <-> ST_Transform(
        ST_SetSRID(ST_MakePoint(p.lon, p.lat), 4326), 5070
    )
    LIMIT 5
) r;
```

The annotator accepts a road after consecutive matching samples within 20 metres
and applies a small distance preference for motorway/trunk/primary classes.
See [`ARCHITECTURE.md`](ARCHITECTURE.md) for details.

## Scheduling

`refresh_osm_roads.sh` can be run manually or by cron, systemd, or another
scheduler:

```bash
./refresh_osm_roads.sh --states PA,MD
./refresh_osm_roads.sh --all
```

Environment overrides:

```text
OSM_ROADS_STATES       # default state list when no --states/--all is passed
OSM_ROADS_LOG_DIR      # default contrib/osm-roads/logs
OSM_ROADS_LOCK         # default contrib/osm-roads/.osm_roads_refresh.lock
OSM_ROADS_KEEP_DAYS    # default 365 days of logs
OSM_ROADS_PYTHON       # optional Python interpreter override
```

Concurrent runs exit with status 2 using a cross-platform Python `fcntl` lock
on `OSM_ROADS_LOCK`. The wrapper returns the updater's exit code and writes a
timestamped log under `logs/`.

## Attribution

Road data comes from OpenStreetMap via Geofabrik extracts.

- OpenStreetMap: ODbL, https://www.openstreetmap.org/copyright
- Geofabrik: https://download.geofabrik.de/

## Troubleshooting

- Slow download: inspect the `.pbf.tmp` file and updater output.
- Partial download: remove the `.tmp` file and rerun the state download.
- Authentication failure: verify `OSM_ROADS_USER`, the host/port, and the
  matching `~/.pgpass` entry permissions.
- Missing PostGIS: run the schema initialization with `--init` or apply
  `schema.sql` manually.
- Empty stage table: inspect the OSM `highway`, `name`, and `ref` filters.
- Stale road names: reload the affected state and rerun annotation.
