# osm-roads — Architecture

This document describes the optional PostGIS road-index component under
`contrib/osm-roads/`. Operational commands and schema details are in
[`README.md`](README.md).

## 1. Purpose and scope

`osm-roads` stores drivable through-road segments from OpenStreetMap extracts.
It supplies candidate road names for dashcam GPS points. The annotation script
decides sampling, stability, abbreviation, and final sidecar text; the database
only stores and queries the road index.

```text
Geofabrik state PBF
  → refresh_osm_roads.sh (optional lock/log wrapper)
  → update_osm_roads.py (download, MD5, pyogrio, filter, segments)
  → PostgreSQL/PostGIS schema osm_roads
        ├─ road_segments
        └─ road_db_meta
  → scripts/dashcam_annotations.py
        └─ road labels in .ass sidecars
```

No dashcam brand is assumed in the schema or updater.

## 2. Components

| Path | Role |
|---|---|
| `refresh_osm_roads.sh` | Optional scheduled wrapper: lock, timestamped logs, retention, default `--all`. |
| `update_osm_roads.py` | Core updater: schema initialization, remote MD5 check, PBF download/resume/verification, extraction, segmentation, stage-table load, metadata update, and cleanup. |
| `update_osm_roads.sh` | Convenience wrapper that selects `.venv/bin/python` and passes `OSM_ROADS_*` configuration through. |
| `schema.sql` | PostGIS extension, `road_segments`, `road_db_meta`, indexes, and state checks. |
| `requirements.txt` | Pinned geospatial and PostgreSQL dependencies. |
| `data/` | Transient downloads; ignored by Git and normally removed after a successful load. |

## 3. Update flow

- Source feed:
  `https://download.geofabrik.de/north-america/us/<slug>-latest.osm.pbf`
  with a companion `<url>.md5`.
- Supported selectors cover all 50 US states plus DC, PR, and VI. An explicit
  state list or `--init --states ...` chooses states; `--all` selects states
  already recorded in `road_db_meta`.
- The Python updater's no-argument default is `PA`; the shell refresh wrapper
  defaults to `--all` unless `OSM_ROADS_STATES` is set.
- One outer transaction handles the selected state loads. `--init` applies the
  schema on a separate connection before loading.
- For each state:
  1. Take `pg_advisory_xact_lock(hashtext('osm_roads_load'))`.
  2. Fetch and validate the remote MD5 (a failed checksum lookup aborts);
     compare it with `road_db_meta.source_md5`.
  3. Skip unchanged states unless forced or `--download-only`; remove a
     leftover PBF only when skipping a load.
  4. Download with curl resume/retry, require a matching remote MD5, then
     atomically rename `.pbf.tmp` to `.pbf`.
  5. Read layer `lines` with pyogrio/GeoPandas and keep drivable classes:
     `motorway`, `trunk`, `primary`, `secondary`, `tertiary`, `unclassified`,
     `residential`, `living_street`, and their `_link` variants.
  6. Require a non-empty `name` or `ref`; parse `oneway` from `other_tags`.
  7. Reproject to EPSG:5070 and split each way into consecutive two-point
     segments, skipping zero-length segments.
  8. Bulk-load a state-specific UNLOGGED stage table and run count guards:
     reject zero segments, large count deltas without `--force`, and counts
     outside 0.5–1.5× the previous state count.
  9. Replace the state's rows and update `road_db_meta` in the same
     transaction.
- After all states, `ANALYZE road_segments`, commit, and remove loaded PBFs.
- `--download-only` ensures a verified PBF is present for `--load-only`, even
  if `road_db_meta` already records the matching remote hash; those flags are
  mutually exclusive. `--force` bypasses hash skipping and load-count guards;
  `--force-download` forces download only.
- `source_md5` is the remote MD5 for downloaded extracts. `--load-only` stores
  the local PBF MD5. `source_date` is the local PBF modification time in UTC;
  `loaded_at` uses the database clock.

### Concurrency caveat

`apply_schema()` may execute `ALTER TABLE road_db_meta ...` inside the main
transaction. PostgreSQL takes an `AccessExclusiveLock` for the rest of the run,
which can block readers of `road_db_meta`. The dashcam annotator reads that
table before browsing segments and sets a 30-second statement timeout, so a
refresh can temporarily make road-name lookup fail with a lock timeout.

## 4. Schema and indexes

`road_segments`:

- `id bigserial PRIMARY KEY`
- `osm_id bigint`
- `state text NOT NULL` with a CHECK constraint for supported state codes
- `name text`, `ref text`, `highway text`, `oneway text`
- `length_m double precision`
- `geom geometry(LineString, 5070) NOT NULL`

`road_db_meta`:

- `state text PRIMARY KEY` (state CHECK)
- `source_file text`, `source_date timestamptz`, `source_md5 text`,
  `loaded_at timestamptz`, `segment_count bigint`

Indexes: primary keys, a unique index on `road_segments(state, osm_id, geom)`,
a B-tree index on `road_segments(state)`, and a GiST index on `geom`.

## 5. Consumer contract

- Consumer: `scripts/dashcam_annotations.py`.
- Connection settings come from environment variables:
  - `OSM_ROADS_HOST` (default `127.0.0.1`)
  - `OSM_ROADS_PORT` (default `5433`)
  - `OSM_ROADS_DB` (default `osm_roads`)
  - `OSM_ROADS_USER` (default current OS user)
  - `OSM_ROADS_DSN` (optional full DSN; takes precedence for updater and annotator)
  - `PGPASSFILE` / `PGPASSWORD` for credentials
- The annotator reads loaded states from `road_db_meta`, batches GPS points
  (`ROAD_BATCH_SIZE=1000`) through `unnest` and `LATERAL` queries, transforms
  points to EPSG:5070, and searches within 20 metres (`ROAD_TOLERANCE_M`).
- Candidate roads receive a small distance preference for
  `motorway`/`trunk`/`primary`. Labels are accepted after three consecutive
  matching samples and cleared after three blank samples.
- The database does not write sidecars; the annotation script owns the final
  label and file output.

## 6. Operations and verification

- `refresh_osm_roads.sh` writes logs under `OSM_ROADS_LOG_DIR` (default
  `./logs`), prunes logs older than `OSM_ROADS_KEEP_DAYS` (default 365), and
  exports `OSM_ROADS_LOCK`; the updater acquires a non-blocking Python
  `fcntl` lock there. Lock contention exits 2; updater failures return the
  updater's exit code.
- Database failures roll back the multi-state transaction. Leftover
  `.pbf`/`.pbf.tmp` files remain for diagnosis or resume; success removes them.
- There is no automated test suite for this component. Verify changes with:
  - updater guards and dry runs,
  - SQL checks documented in [`README.md`](README.md), and
  - read-only inspection of generated sidecars from a small synthetic clip set.
