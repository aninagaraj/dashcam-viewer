# dashcam-viewer

A side-by-side dashcam video and map viewer: play a merged dashcam trip in
`mpv` beside a synchronized MapLibre/OpenStreetMap view. The map can follow a
heading-oriented navigation arrow, draws the route line, and overlays city,
county, state, road name, and route-shield annotations from the source clips.

[![Arlington, Virginia — I-395](docs/screenshots/02-arlington-i395-side-by-side.png)](docs/screenshots/02-arlington-i395-side-by-side.png)

[![Centreville, Virginia — VA-28](docs/screenshots/03-centreville-va28-side-by-side.png)](docs/screenshots/03-centreville-va28-side-by-side.png)

## 1. Features

- Side-by-side video and synchronized map with optional Follow vehicle auto-centering
- Heading-aware vehicle marker that tracks playback, seeking, and pauses
- Automatic location and road labels: city, county, state, road name, and compass bearing
- Automatic route shields for interstate, US, state, and local route types
- Live driving overlay with flip clock, speed gauge, compass, and movable cards
- Turns 3-minute loop clips into continuous trip videos
- Local viewer and local generated files; annotation sends GPS coordinates to
  the U.S. Census geocoder by default (see section 7)

## 2. Supported recording profile

This viewer is currently optimized for the tested **SigmaStar/SStarMeta 4K
looping-dashcam profile**, rather than arbitrary dashcam recordings:

- Clips are recorded in roughly **3-minute loops** (about 180 seconds each).
  The final clip of a trip may be shorter if recording stops before a loop
  completes.
- Filenames use the format `RECYYYYMMDD-HHMMSS-N.mp4`, where the timestamp is
  the local recording start time and `N` is a sequence number (for example
  `REC20261203-110917-21.mp4`).
- The tested clips contain this stream layout:
  - stream 0: main video, 3840×2160 HEVC at 30 fps
  - stream 1: secondary/preview video, 640×360 H.264 at 30 fps
  - stream 2: AAC audio
  - stream 3: `SStarMeta` data stream (present in the tested clips)
  - stream 4: `SStarMeta` data stream; GPS candidate probed by the viewer
  - stream 5: `SStarMeta` data stream; GPS candidate probed by the viewer
  - stream 6: GPS candidate stream probed by the viewer when present
- GPS records are expected to be **32-byte `ssmd` records** paired with packet
  timestamps. The viewer does not parse GPS from generic MP4 metadata or other
  dashcam formats.

`extract_trips.py` builds merged videos from the **main dashcam video track**
(stream 0); the 640×360 secondary/preview video track is ignored. The viewer
reads GPS from the source clips listed in the manifest. Rear/interior camera
streams and non-`SStarMeta` GPS formats are not supported without adapters. Other dashcam brands or firmware revisions may require
changes to the filename assumptions, stream selection, or GPS decoder.

## 3. Requirements

- macOS or Linux with Python 3.10+
- `ffmpeg` and `ffprobe`
- `mpv`
- `curl` (used by the annotator for Census requests)
- `uv`
- Node.js for route-marker/clock tests and syntax checks (the viewer itself
  does not require Node)
- Internet access for the Census geocoder, MapLibre JS, and OpenStreetMap
  raster tiles

Python dependencies for the viewer and tests are managed by `uv`. The base
environment does not include PostgreSQL drivers; road-name lookup uses the
optional `roads` extra (`uv sync --extra roads`). The optional
`contrib/osm-roads/` backend has its own dependency list and
PostgreSQL/PostGIS requirements. This repository is run from a checkout and is
not published as an installable Python package.

## 4. Quick start

> **Starting state:** you have only a clip directory containing
> `RECYYYYMMDD-HHMMSS-N.mp4` files. You do not yet have `.ass` sidecars,
> `trips.csv`, a merged MKV, or a `.dashcam.json` manifest.
>
> Optional city data and `osm-roads` are **not** required for the minimum
> path below.

> The viewer binds to `127.0.0.1` by default and `/track` contains GPS data. See [Security and privacy](#7-security-and-privacy).

> **Already have a merged MKV and `.dashcam.json` manifest?** Skip to [4.5 Launch the viewer](#45-launch-the-viewer).

| Stage | Required before stage | Produced by stage |
|---|---|---|
| [Prepare](#41-prepare) | Clip repo; `ffmpeg`/`ffprobe`; `mpv`; `curl`; `uv`; internet | Viewer environment ready |
| [Annotate](#42-annotate-clips) | Raw `REC...mp4` clips | `<clip>.ass` sidecars |
| [Group](#43-group-clips-into-trips) | Raw clips and measured clip durations | `trips.csv` |
| [Merge](#44-extract-and-merge-trips) | `trips.csv`, source clips, and sidecars | `trips_*.mkv` + `.dashcam.json` |
| [View](#45-launch-the-viewer) | Merged MKV, manifest, source clips, and sidecars | Synchronized map/video viewer |

### 4.1 Prepare

Install the viewer environment and confirm the required tools:

```sh
uv sync
```

**Why:** `uv sync` installs the Python environment used by the viewer and
pipeline. `ffmpeg` and `ffprobe` decode the dashcam GPS data and build/merge
videos, `mpv` handles video playback, and internet access lets the annotator
query the Census geocoder and the browser load MapLibre and OpenStreetMap map
tiles.

Confirm that `ffmpeg`, `ffprobe`, `mpv`, and `curl` are available, and that the
machine has internet access for the Census geocoder and map tiles.

### 4.2 Annotate clips

Create per-clip annotation sidecars:

```sh
uv run python scripts/dashcam_annotations.py \
  -r /path/to/clips --no-roads --no-city
```

**Why:** The `.ass` sidecars are where the viewer gets its visible labels.
They are time-indexed ASS subtitle files containing the city, county, state,
road name, and compass bearing for each point in the clip; when
`--gps-comments` is used, they also contain non-rendering latitude/longitude
comments. The dashcam stores GPS in `SStarMeta` data tracks rather than
standard MP4 metadata, so `dashcam_annotations.py` decodes those GPS packets,
resolves locations, and writes the timeline the viewer reads at playback time.
Without `.ass` sidecars, the video still plays but the annotation display is
blank.

Only files named `RECYYYYMMDD-HHMMSS-N.mp4` are processed; other MP4s in the
directory tree are ignored. This writes `<clip-stem>.ass` beside each source
clip. `--no-roads` skips the optional PostGIS road database and `--no-city`
skips the optional local SimpleMaps CSV; Census geocoding still runs for
state/county, sends clip GPS coordinates to the U.S. Census Bureau, and
requires network access. City and road-name enrichment can be added later via
section 9 by rerunning with `-f` to replace existing sidecars. Existing
sidecars are skipped unless `-f` is passed.

Useful annotator options:

- `-n` / `--dry-run` — report counts and planned work without writing files or
  making network requests.
- `-f` / `--force` — overwrite existing sidecars.
- `--workers N` — parallel decode workers (default 6).
- `--no-roads`, `--no-city`, `--no-bearing`, `--no-abbreviate` — disable the
  corresponding optional enrichment. Bearings are blank below 1.5 m/s, after
  GPS gaps longer than 3 seconds, or after jumps over 120 metres.
- `--gps-comments` — include non-rendering `lat=...,lon=...` comments.
- `--road-batch-size N` and `--census-workers N` — tune lookup batch/worker
  sizes (defaults 1000 and 2).
- `--verbose` — print per-video progress.

### 4.3 Group clips into trips

This is a separate metadata step; neither `dashcam_annotations.py` nor
`extract_trips.py` creates this file. Run the Python trip builder:

```sh
uv run python tools/build_trips_csv.py \
  --repo /path/to/clips \
  --output /path/to/trips.csv
```

**Why:** A single drive is split across multiple 3-minute loop files.
`trips.csv` records which consecutive clips belong to each trip, including the
first and last filenames and expected clip count, so `extract_trips.py` can
resolve trip selections predictably without guessing from the directory
contents. It is separate from the `.ass` sidecars, which hold visible labels,
and from the `.dashcam.json` manifest, which records the source clips used by
the viewer.

It recursively finds matching `REC` clips, and the annotator and extractor use
the same recursive discovery. Groups use filename timestamps and a gap rule of
more than 200 seconds, and the builder writes the full metadata schema. Clip
basenames must be unique across subdirectories. See section 5 for the column
definitions and options.

### 4.4 Extract and merge trips

Extract the selected trips and merge them into trip video files:

```sh
uv run python scripts/extract_trips.py \
  -t 2,4 \
  -r /path/to/clips \
  -c /path/to/trips.csv \
  -o /path/to/output \
  -m
```

**Why:** This combines the selected source clips into a continuous trip video,
merges and shifts the per-clip sidecars, and writes the `.dashcam.json`
manifest that tells the viewer which source clips provide GPS and annotations.
The merged MKV is for playback; it does not carry the original GPS payload, so
the viewer still reads GPS from the source clips listed in the manifest.

What the switches do in this example:

- `-t 2,4` selects trips **2 and 4** from the `trip` column in
  `trips.csv`. `-t` accepts comma-separated trip numbers and inclusive
  ranges, such as `-t 1,4,7` or `-t 19-23`.
- `-r /path/to/clips` is the source-clip directory containing the
  `RECYYYYMMDD-HHMMSS-N.mp4` files.
- `-c /path/to/trips.csv` is the trip manifest to read; it defaults to
  `~/tmp/trips.csv`.
- `-o /path/to/output` is the output directory.
- `-m` merges all selected trips into one file. Without `-m`, each trip is
  written separately as `trip_<N>.mkv`; with `-m`, the default output is
  `trips_<spec>.mkv`, here `trips_2_4.mkv`.

This produces:

- `/path/to/output/trips_2_4.mkv`
- `/path/to/output/trips_2_4.mkv.dashcam.json`

Other useful switches:

- `--output-name NAME` — custom merged filename; requires `-m` and must be a
  filename, not a path. When sidecars will be embedded (the default when any
  source sidecar exists), `NAME` must end in `.mkv`; other extensions are
  allowed when no sidecars are present or with `--separate-sidecar`.
- `--separate-sidecar` — write the merged `.ass` beside the output instead of
  embedding it as a subtitle stream.
- `-f` / `--force` — overwrite existing output files.
- `-n` / `--dry-run` — resolve and list the files for each trip without
  running `ffmpeg`.
- `-l LEVEL` / `--loglevel LEVEL` — set the `ffmpeg` log level
  (`quiet`, `panic`, `fatal`, `error`, `warning`, `info`, `verbose`, `debug`,
  `trace`).

Source clips may have sidecars named `<video-stem>.ass` or
`<video>.mp4.<suffix>` (for example `.en.ass`). With `--separate-sidecar`,
each detected suffix is written beside the output as `<output-stem><suffix>`;
embedding uses the first sorted suffix. The generated `.dashcam.json` manifest
references source clips by absolute resolved path, so keep the clips and their
sidecars available; moving or renaming sources requires regenerating the
manifest.

### 4.5 Launch the viewer

Start the video and synchronized map viewer:

```sh
uv run python dashcam_viewer.py --video /path/to/output/trips_2_4.mkv
```

**Why:** The viewer needs a local bridge between `mpv`'s playback position and
the browser map. The launcher reads the track and annotations from the
manifest/source clips, exchanges playback position and state with `mpv` over
the IPC socket, and serves the synchronized map UI at a loopback-only address.

The launcher finds the manifest beside the MKV, starts `mpv` with a private
JSON IPC socket, serves the map on `http://127.0.0.1:8765/`, and opens a
browser. Quitting `mpv` stops the viewer. If `mpv` cannot launch, the launcher
warns and continues serving the map without video until interrupted.

**Follow vehicle** is off by default; enable it to auto-center the map on the
vehicle. Dragging overlay cards reveals **Reset layout**; card positions are
not persisted across reloads. Road labels appear in the fixed top-right
road-sign panel.

### 4.6 Viewer options

These flags adjust the viewer launch; `--video` is required, while the others
are optional overrides.

```text
--video PATH          output MKV to play
--manifest PATH       manifest path (default <video>.dashcam.json)
--workers N           parallel workers (default: logical CPU count)
--trim MINUTES        trim GPS overlay data from first/last MINUTES
--port PORT           local viewer port (default 8765)
--host HOST           bind address (default 127.0.0.1; loopback only)
--allow-remote        allow an explicit non-loopback bind (no authentication)
--version             print the version
```

**Why:** These switches control local track processing, GPS-overlay trimming,
and where the synchronized browser UI is bound and exposed.

`--host` accepts loopback names (`127.0.0.1`, `localhost`, `::1`). Wildcard
binds (`0.0.0.0`, `::`) are always rejected. With `--allow-remote`, use an
explicit non-loopback address; clients must address the server with that same
bind host/IP because Host validation accepts only loopback names plus the
exact bind host. `--trim` must be non-negative, finite, and less than half the
track duration.

Pass arguments after `--` directly to `mpv`:

```sh
uv run python dashcam_viewer.py --video trip.mkv -- --fullscreen --volume=80
```

Persistent `mpv` options can also live in `~/.config/mpv/mpv.conf`.

## 5. `trips.csv` reference

`trips.csv` is the trip manifest consumed by `extract_trips.py`; the viewer
does not infer trip boundaries from clips at runtime. The trip builder,
`tools/build_trips_csv.py`, generates it from the recording directory:

```sh
uv run python tools/build_trips_csv.py \
  --repo /path/to/clips \
  --output ~/tmp/trips.csv
```

Options:

```text
--repo PATH        clip directory to scan recursively (required)
--output PATH      CSV output path (default: ~/tmp/trips.csv)
--gap-seconds N    gap between consecutive clip starts that starts a new trip (default: 200)
--timezone TZ      camera local timezone (default: US/Eastern)
```

The builder performs these steps:

1. Scan recursively for MP4 files and keep only names matching
   `RECYYYYMMDD-HHMMSS-N.mp4`.
2. Parse the local recording timestamp from each filename and get the
   video-stream duration with `ffprobe` on `PATH` (`-select_streams v:0`).
3. Sort by naive filename timestamp and filename, then localize to the camera's
   local timezone. Assign sequential trip numbers starting at `1`. A gap of
   **more than 200 seconds (~3 minutes 20 seconds)** between consecutive clip
   start timestamps starts a new trip.
4. Aggregate each trip into the full metadata row:

```text
trip,num_vids,trip_dur,first_vid,first_vid_fname,last_vid,last_vid_fname,dow,gap_prev_trip
```

`trip_dur` is the sum of the clip video durations; `first_vid` and `last_vid`
are the recording start timestamps encoded in the first and last filenames;
`dow` is the weekday of the first clip. `gap_prev_trip` is the idle time between
the previous trip's end and the current trip's start, computed as:

```text
current first_vid - (previous last_vid + previous last clip duration)
```

The first trip has a blank `gap_prev_trip`. Example:

```csv
trip,num_vids,trip_dur,first_vid,first_vid_fname,last_vid,last_vid_fname,dow,gap_prev_trip
1,3,0 days 00:09:00.000000000,2026-06-01 08:00:00-04:00,REC20260601-080000-1.mp4,2026-06-01 08:06:00-04:00,REC20260601-080600-3.mp4,Mon,
2,2,0 days 00:06:00.000000000,2026-06-01 09:12:00-04:00,REC20260601-091200-4.mp4,2026-06-01 09:15:00-04:00,REC20260601-091500-5.mp4,Mon,0 days 01:03:00.000000000
```

Place the file wherever convenient and pass `-c PATH`; `extract_trips.py`
defaults to `~/tmp/trips.csv`. Only four columns are required:

```text
trip,num_vids,first_vid_fname,last_vid_fname
```

The remaining metadata columns are preserved for inspection and reporting.
Because filename timestamps are local wall-clock times, set `--timezone` to
the camera's recording timezone (for example `US/Eastern`); spring-forward
gaps are shifted forward, while ambiguous fall-back timestamps cause an error
instead of being guessed. File modification times are not used for grouping,
so copying clips does not alter trip boundaries.
`extract_trips.py` resolves each trip by taking the inclusive filename range
from `first_vid_fname` through `last_vid_fname`, verifies that the number of
matched clips equals `num_vids`, and writes either `trip_N.mkv` or a merged
`trips_<spec>.mkv` plus the `.dashcam.json` manifest. Source clips and their
`.ass` sidecars must remain alongside the manifest for the viewer.

## 6. Architecture

```text
dashcam clips (REC*.mp4)
  ├─ GPS data stream (4, 5, or 6)
  ├─ scripts/dashcam_annotations.py   build <clip>.ass sidecars
  └─ tools/build_trips_csv.py         build trips.csv
          │
          ├─ scripts/extract_trips.py   merge trips + write <trip>.mkv.dashcam.json
          └─ dashcam_viewer.py + viewer/  serve map/track UI
                         │
                         └─ optional contrib/osm-roads/
                              PostGIS road-name index (ODbL)
```

The viewer needs the manifest, the source clips it references, and the
per-source `.ass` sidecars. A merged MKV contains video/audio/sidecar data but
does not carry the GPS payload.

### 6.1 Manifest schema

```json
{
  "version": 1,
  "video": "trips_2_4.mkv",
  "trips": [2, 4],
  "sources": [
    {"name": "REC20260101-000000-001.mp4", "path": "/path/to/REC20260101-000000-001.mp4"}
  ]
}
```

Relative source paths are resolved against the manifest directory; absolute
paths are used as written. Generated manifests write absolute resolved source
paths, so moving or renaming source clips requires regenerating the manifest.
Sample manifest and sidecar files are in [`examples/`](examples/).

### 6.2 Sidecar contract

Each source clip may have a sibling `<video-stem>.ass`. The visible annotation
uses fixed lines:

```text
city
county
state
road + bearing
```

Example:

```ass
Dialogue: 0,0:00:02.00,0:00:03.00,Label,,0,0,0,,Arlington\NArlington County\NVirginia\NUS 29 · Langston Blvd. (WSW)
```

When no city is matched, the first line is blank:

```ass
Dialogue: 0,0:00:02.00,0:00:03.00,Label,,0,0,0,,\NArlington County\NVirginia\NUS 29 · Langston Blvd. (WSW)
```

Two-line sidecars (`County, State\Nroad`) are also supported. Generated
sidecars can include non-rendering GPS comments with `--gps-comments`:

```ass
Comment: 0,0:01:23.00,0:01:24.00,Label,,0,0,0,,lat=38.881234,lon=-77.102345
```

Generated sidecars may also contain `No GPS data`, `Unknown State`, or
`Unknown County` when fixes or Census lookups are unavailable. State/county
values are carried forward on later missing lookups. A bearing-only fourth
line is emitted when a bearing exists but no road matched. The viewer hides
the road-sign panel for `No GPS data` and unknown-state/county values.

The road-name separator is exactly ` · `. The viewer strips a trailing compass
bearing and renders route shields from `viewer/route-markers.js`. Missing
sidecars create annotation gaps; they do not stop playback.

## 7. Security and privacy

The viewer binds to `127.0.0.1` by default. `/track` contains timestamps and GPS
coordinates, so the server validates the `Host` header as a DNS-rebinding
mitigation and sends a restrictive CSP, frame-deny, no-referrer, and no-sniff
headers. Host validation is not authentication: non-loopback binds require the
explicit `--allow-remote` flag and have no access control. Do not expose the
viewer to an untrusted network.

Annotation is not offline: `scripts/dashcam_annotations.py` sends clip GPS
coordinates to the U.S. Census geocoder to resolve state and county unless a
run is skipped entirely. The viewer itself does not call a geocoder. MapLibre
is loaded from `unpkg.com` with Subresource Integrity, and map tiles are loaded
directly from OpenStreetMap.

## 8. Road abbreviations and route markers

`viewer/road-abbreviations.json` contains lower-case word replacements used for
compact road-sign labels (`street` → `St.`, `memorial` → `Mem.`, `parkway` →
`Pkwy.`). Direction words map to `N/S/E/W/NE/NW/SE/SW`.

The annotation generator uses the same mapping by default when writing source
`.ass` sidecars; the viewer also applies the mapping to externally generated
sidecars. Set `DASHCAM_ROAD_ABBREVIATIONS` or pass `--abbreviations
PATH` to use another mapping; pass `--no-abbreviate` to keep full names in new
sidecars.

`viewer/route-markers.js` parses route tokens from the annotation street line
and renders route numbers into blank SVG templates under
`viewer/route-markers/templates/`. It supports interstate, US, state, county,
forest, BIA, and generic special routes, including multiple routes and
qualifiers such as `Truck` or `EXPR`.

## 9. Optional enrichment

The core viewer and trip pipeline work without the integrations below; they
are optional enhancements. Annotation skips existing sidecars by default, so
pass `-f` when rerunning to add optional city or road enrichment.

### 9.1 City lookup

City lookup uses a local SimpleMaps US Cities CSV. **The CSV is not bundled in
this repository** because its license restricts public redistribution. Place
your own licensed copy at:

```text
data/simplemaps_uscities_basicv1/uscities.csv
```

Use `--cities PATH` or set `DASHCAM_CITIES` to select another CSV, or
`--no-city` to skip city lookup entirely. The viewer displays the required
SimpleMaps attribution link in the map attribution control.

**How matching works**

- `dashcam_annotations.py` resolves state and county first through the U.S.
  Census geocoder. For each timeline point with a known state and GPS
  coordinates, it converts the state name to its two-letter code and queries a
  state-specific `CityIndex` built from the SimpleMaps CSV.
- `CityIndex` uses a 0.1° latitude/longitude grid and haversine distance to
  search nearby cells and return the nearest city record in that state.
- The selected city name is written into the sidecar timeline alongside the
  county and state labels.

**Limitations**

- City lookup is state-constrained; an unknown state, missing GPS coordinates,
  or a state absent from the CSV leaves the city line blank.
- It returns the nearest city record without population weighting, a distance
  cutoff, or municipal-boundary checks. Small or edge municipalities can win,
  and the displayed city can change near borders.
- States come from Census lookup; Census failures can produce unknown or
  carried-forward state/county labels and therefore an incorrect or blank city.
- The SimpleMaps CSV must be supplied locally and is not bundled because its
  license restricts public redistribution.

`tools/city_lookup_poc.py` remains an audit/demo tool for inspecting city
transitions and unmatched points. It reads sidecars containing GPS comments
(`--gps-comments`), defaults `--video-dir` to the current directory, and writes
`dashcam_city_lookup_poc.html` (ignored by Git) unless `--output` is given.

### 9.2 Optional road names: `osm-roads`

Road names are an optional enhancement. The annotator can run without the road
database using `--no-roads`; city/county/state annotations and the viewer work
without PostGIS.

To enable road names, run a local PostgreSQL/PostGIS road index and configure
the annotator to connect to it. See
[`contrib/osm-roads/README.md`](contrib/osm-roads/README.md) for schema,
import, and refresh instructions.

```sh
uv sync --extra roads
uv run --extra roads python scripts/dashcam_annotations.py -r /path/to/clips --no-city
uv run python scripts/dashcam_annotations.py -r /path/to/clips --no-roads --no-city
```

These minimum examples pass `--no-city` because the optional SimpleMaps CSV is
not bundled. Remove `--no-city` after placing a local city CSV if city labels
are also wanted.

Configuration uses environment values rather than hardcoded hosts:

```text
OSM_ROADS_DSN        # full PostgreSQL DSN (takes precedence)
OSM_ROADS_HOST       # default 127.0.0.1
OSM_ROADS_PORT       # default 5433 in the example setup
OSM_ROADS_DB         # default osm_roads
OSM_ROADS_USER       # database user
PGPASSFILE           # optional path to .pgpass
```

Credentials belong in `~/.pgpass` with mode `0600` (or a DSN supplied through
the environment), never in the repository. The road index is built from
Geofabrik OpenStreetMap extracts and is subject to ODbL attribution
requirements.

**How matching works**

- The annotator connects to the optional PostGIS `osm_roads` database and
  reads the loaded states from `road_db_meta`. States not loaded in the
  database are skipped.
- For each GPS point, it transforms the coordinate into the database geometry
  projection and queries `road_segments` for the same state within 20 metres.
  It considers up to five nearby candidates, prefers `motorway`, `trunk`, and
  `primary` classes by adding a small penalty to other road classes, and
  selects the best-scoring match.
- A road label is activated only after the same match persists for three
  consecutive seconds; three consecutive blanks clear it. Labels use the form
  `ref · name`, with the optional abbreviation mapping applied.

**Limitations**

- Road naming requires a populated PostGIS database with the expected schema
  and loaded state extracts. If the database is unavailable, road labels are
  left blank and the rest of the sidecar still builds.
- The 20-metre tolerance can mislabel parallel lanes, ramps, service roads, or
  complex interchanges, and points in tunnels, parking areas, or unmapped
  roads may have no match.
- Sampling and the three-second stability rule delay road changes and can
  briefly retain the previous road. OSM naming/ref completeness and segment
  splitting also affect accuracy.
- Road labels are descriptive overlays, not navigation-grade routing data,
  and require ODbL attribution for OpenStreetMap data.

## 10. Runtime behavior

### 10.1 Synchronization and duration

The viewer reads GPS packets from data stream 4, 5, or 6 and pairs each 32-byte
`ssmd` record with its packet PTS; `ssmd` timestamps are UTC and the flip clock
converts them to the browser's local timezone. Candidates without packet PTS or
valid records are skipped. A source clip with no valid GPS records still
contributes its duration to the timeline but produces no points, so GPS overlays
remain hidden before the first valid fix. The annotator also prefers packet PTS but
falls back to 32-byte record-index timing when PTS probing returns no values.
Sidecar annotations are shifted by each source clip's video-stream duration
(`v:0`), matching `extract_trips.py` and avoiding the longer container data
track.

The browser interpolates between GPS fixes as `mpv` reports `time-pos`, so the
arrow moves smoothly and follows seeks and pauses. GPS gaps longer than three
seconds hold the last fix and suppress heading instead of inventing movement.

Use `--trim MINUTES` to remove GPS-derived overlay data from the first and last
`MINUTES`. Decimal values are accepted; values must be non-negative, finite,
and less than half the track duration. The video is not trimmed: edge GPS
points are excluded from the route and marker, and edge annotations are removed
or clipped. During trimmed edge playback the marker and clock card are hidden,
speed and heading show `--`, and the route remains visible using the retained
points.

Audio tracks are preserved in merged trip outputs. The merge maps the first
video stream, all audio streams, and the generated subtitle stream.

### 10.2 Cache

Track results are cached under the per-user temp directory
`$TMPDIR/dashcam-viewer-<uid>/`. The cache key covers the manifest, output video
metadata, source clip metadata, and source sidecars. Entries older than 14 days
are pruned automatically. Bump `TRACK_CACHE_VERSION` in `dashcam_viewer.py`
after changing the track schema or parser.

## 11. Repository layout

```text
.
├── README.md
├── LICENSE
├── THIRD_PARTY_NOTICES.md
├── pyproject.toml
├── uv.lock
├── .gitignore
├── dashcam_viewer.py          # viewer launcher + server + track builder
├── scripts/
│   ├── dashcam_annotations.py # GPS/Census/city/road sidecar generator
│   ├── build_annotations.py   # compatibility entrypoint
│   ├── city_lookup.py         # offline nearest-city lookup
│   └── extract_trips.py       # trip extraction and merging
├── viewer/
│   ├── index.html
│   ├── clock.js
│   ├── labels.js
│   ├── route-markers.js
│   ├── road-abbreviations.json
│   ├── navigation-arrow.svg
│   └── route-markers/
│       ├── README.md
│       └── templates/
├── contrib/osm-roads/
│   ├── README.md
│   ├── ARCHITECTURE.md
│   ├── schema.sql
│   ├── requirements.txt
│   ├── update_osm_roads.py
│   ├── update_osm_roads.sh
│   ├── refresh_osm_roads.sh
│   └── .gitignore
├── tools/
│   ├── build_trips_csv.py     # build trips.csv from clip metadata
│   └── city_lookup_poc.py     # city lookup audit/demo tool
├── tests/
│   ├── test_build_trips_csv.py
│   ├── test_city_lookup.py
│   ├── test_dashcam_pipeline.py
│   ├── test_dashcam_viewer.py
│   └── test_media_integration.py
├── examples/
│   ├── REC20260101-080000-1.ass
│   └── trip_1.mkv.dashcam.json
├── docs/screenshots/
├── data/README.md             # local data instructions (no city CSV bundled)
└── .github/workflows/ci.yml
```

## 12. Tests

```sh
uv run python -m unittest discover -s tests -v
uvx ruff check dashcam_viewer.py scripts tests tools contrib/osm-roads
node --check viewer/route-markers.js
node --check viewer/clock.js
node --check viewer/labels.js
```

Runner tests do not require PostgreSQL or the optional city data file. City
lookup uses temporary fixtures; the optional PostgreSQL backend and
`contrib/osm-roads/` updater are not covered by the automated suite. Media
integration tests use real `ffmpeg`/`ffprobe` when available and are skipped
otherwise. Node is optional locally and the JavaScript test/syntax checks are
skipped when unavailable.

## 13. Limitations

- Compatibility is limited to the recording profile in section 2; GPS records
  are 32-byte `ssmd` records in data streams 4–6.
- MapLibre and OSM tiles require network access; there is no offline tile cache.
- No window auto-tiling; place `mpv` and the browser windows side by side.
- GPS dropouts hold the last position and do not invent movement.
- The viewer does not modify the video.
- Annotation display depends on source `.ass` sidecars.
- City and road-name matching have accuracy and coverage limits described in
  sections 9.1 and 9.2.
- The viewer is intended for local loopback use, not public hosting.

## 14. License and third-party notices

The project is MIT-licensed; see [`LICENSE`](LICENSE) and
[`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).

Notable third-party components include MapLibre GL JS, OpenStreetMap data and
tiles, SimpleMaps city data (user-supplied, attribution required),
public-domain route-marker template sources, and optional OSM/Geofabrik road
data. The navigation marker is original artwork created for this project. See
[`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md) for details and review the
relevant upstream licenses before redistributing or deploying publicly.
