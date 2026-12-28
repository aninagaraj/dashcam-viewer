#!/usr/bin/env python3
"""Create city/county/state, road, and bearing ASS sidecars for dashcam videos.

Run normally from the project environment:
    uv run python scripts/dashcam_annotations.py -r /path/to/videos

Road lookup requires the optional dependencies:
    uv run --extra roads python scripts/dashcam_annotations.py -r /path/to/videos

Plain python3 is sufficient only with --no-roads.
"""

import argparse
import atexit
import csv
import getpass
import io
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from city_lookup import CityIndex, load_cities

DEFAULT_FFMPEG = "/opt/homebrew/opt/ffmpeg-full/bin/ffmpeg"
DEFAULT_FFPROBE = "/opt/homebrew/opt/ffmpeg-full/bin/ffprobe"
VIDEO_PATTERN = "*.mp4"
REC_RE = re.compile(r"^REC\d{8}-\d{6}-\d{1,4}\.mp4$")
SIDECAR_SUFFIX = ".ass"
REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ROAD_ABBREVIATIONS = REPO_ROOT / "viewer" / "road-abbreviations.json"
DEFAULT_CITIES = (
    REPO_ROOT / "data" / "simplemaps_uscities_basicv1" / "uscities.csv"
)
BATCH_URL = "https://geocoding.geo.census.gov/geocoder/geographies/coordinatesbatch"
POINT_URL = "https://geocoding.geo.census.gov/geocoder/geographies/coordinates"
SENTINEL = 4294967295.0
CHUNK = 9000
NO_GPS = "No GPS data"
UNKNOWN_STATE = "Unknown State"
UNKNOWN_COUNTY = "Unknown County"
ROAD_TOLERANCE_M = 20.0
ROAD_STABLE_SECONDS = 3
ROAD_BATCH_SIZE = 1000
BEARING_LOW_SPEED_MPS = 1.5
BEARING_MAX_GAP_SECONDS = 3.0
BEARING_MAX_JUMP_M = 120.0
COMPASS = (
    "N",
    "NNE",
    "NE",
    "ENE",
    "E",
    "ESE",
    "SE",
    "SSE",
    "S",
    "SSW",
    "SW",
    "WSW",
    "W",
    "WNW",
    "NW",
    "NNW",
)
STATE_ABBR = {
    "Alabama": "AL",
    "Alaska": "AK",
    "Arizona": "AZ",
    "Arkansas": "AR",
    "California": "CA",
    "Colorado": "CO",
    "Connecticut": "CT",
    "Delaware": "DE",
    "District of Columbia": "DC",
    "Florida": "FL",
    "Georgia": "GA",
    "Hawaii": "HI",
    "Idaho": "ID",
    "Illinois": "IL",
    "Indiana": "IN",
    "Iowa": "IA",
    "Kansas": "KS",
    "Kentucky": "KY",
    "Louisiana": "LA",
    "Maine": "ME",
    "Maryland": "MD",
    "Massachusetts": "MA",
    "Michigan": "MI",
    "Minnesota": "MN",
    "Mississippi": "MS",
    "Missouri": "MO",
    "Montana": "MT",
    "Nebraska": "NE",
    "Nevada": "NV",
    "New Hampshire": "NH",
    "New Jersey": "NJ",
    "New Mexico": "NM",
    "New York": "NY",
    "North Carolina": "NC",
    "North Dakota": "ND",
    "Ohio": "OH",
    "Oklahoma": "OK",
    "Oregon": "OR",
    "Pennsylvania": "PA",
    "Rhode Island": "RI",
    "South Carolina": "SC",
    "South Dakota": "SD",
    "Tennessee": "TN",
    "Texas": "TX",
    "Utah": "UT",
    "Vermont": "VT",
    "Virginia": "VA",
    "Washington": "WA",
    "West Virginia": "WV",
    "Wisconsin": "WI",
    "Wyoming": "WY",
    "American Samoa": "AS",
    "Guam": "GU",
    "Northern Mariana Islands": "MP",
    "Puerto Rico": "PR",
    "U.S. Virgin Islands": "VI",
}
ROAD_BATCH_SQL = """
WITH points AS (
    SELECT *
    FROM unnest(
        %s::integer[],
        %s::double precision[],
        %s::double precision[],
        %s::text[]
    ) AS p(idx, lat, lon, state)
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
          %s
      )
    ORDER BY geom <-> ST_Transform(
        ST_SetSRID(ST_MakePoint(p.lon, p.lat), 4326), 5070
    )
    LIMIT 5
) r
"""

FIPS_TO_STATE = {
    "01": "Alabama",
    "02": "Alaska",
    "04": "Arizona",
    "05": "Arkansas",
    "06": "California",
    "08": "Colorado",
    "09": "Connecticut",
    "10": "Delaware",
    "11": "District of Columbia",
    "12": "Florida",
    "13": "Georgia",
    "15": "Hawaii",
    "16": "Idaho",
    "17": "Illinois",
    "18": "Indiana",
    "19": "Iowa",
    "20": "Kansas",
    "21": "Kentucky",
    "22": "Louisiana",
    "23": "Maine",
    "24": "Maryland",
    "25": "Massachusetts",
    "26": "Michigan",
    "27": "Minnesota",
    "28": "Mississippi",
    "29": "Missouri",
    "30": "Montana",
    "31": "Nebraska",
    "32": "Nevada",
    "33": "New Hampshire",
    "34": "New Jersey",
    "35": "New Mexico",
    "36": "New York",
    "37": "North Carolina",
    "38": "North Dakota",
    "39": "Ohio",
    "40": "Oklahoma",
    "41": "Oregon",
    "42": "Pennsylvania",
    "44": "Rhode Island",
    "45": "South Carolina",
    "46": "South Dakota",
    "47": "Tennessee",
    "48": "Texas",
    "49": "Utah",
    "50": "Vermont",
    "51": "Virginia",
    "53": "Washington",
    "54": "West Virginia",
    "55": "Wisconsin",
    "56": "Wyoming",
    "60": "American Samoa",
    "66": "Guam",
    "69": "Northern Mariana Islands",
    "72": "Puerto Rico",
    "78": "U.S. Virgin Islands",
}

ASS_HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Label,Arial,42,&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,3,2,0,9,40,40,40,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def find_exe(explicit, candidates):
    if explicit:
        path = Path(explicit).expanduser()
        if path.is_file():
            return str(path)
        raise FileNotFoundError(f"executable not found: {explicit}")
    for candidate in candidates:
        if not candidate:
            continue
        found = shutil.which(candidate) if not os.path.isabs(candidate) else None
        if found:
            return found
        if os.path.isabs(candidate) and Path(candidate).is_file():
            return candidate
    return None


def find_ffmpeg(explicit):
    return find_exe(explicit, ["ffmpeg", DEFAULT_FFMPEG, "/opt/homebrew/bin/ffmpeg"])


def find_ffprobe(explicit, ffmpeg):
    sibling = str(Path(ffmpeg).with_name("ffprobe"))
    return find_exe(
        explicit, [sibling, "ffprobe", DEFAULT_FFPROBE, "/opt/homebrew/bin/ffprobe"]
    )


def dd(value):
    deg = int(value / 100)
    return deg + (value - deg * 100) / 60


def decode(data, packet_times=None):
    out = []
    count = len(data) // 32
    if packet_times is not None and len(packet_times) != count:
        raise ValueError(
            f"GPS packet/time mismatch: {count} records, {len(packet_times)} timestamps"
        )
    for index, i in enumerate(range(0, len(data) - 31, 32)):
        lat_raw, lon_raw = struct.unpack_from("<dd", data, i)
        if lat_raw == SENTINEL or lon_raw == SENTINEL:
            continue
        if not (abs(lat_raw) < 9000 and abs(lon_raw) < 18000):
            continue
        lat = dd(lat_raw)
        lon = dd(lon_raw)
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            continue
        y, mo, d, h, mi, s = data[i + 22 : i + 28]
        if not (
            0 <= y <= 99
            and 1 <= mo <= 12
            and 1 <= d <= 31
            and h <= 23
            and mi <= 59
            and s <= 59
        ):
            continue
        offset = packet_times[index] if packet_times is not None else i // 32
        out.append(
            (offset, lat, lon, f"20{y:02d}-{mo:02d}-{d:02d} {h:02d}:{mi:02d}:{s:02d}")
        )
    return out


def extract_track(path, idx, ffmpeg):
    cmd = [
        ffmpeg,
        "-v",
        "error",
        "-i",
        str(path),
        "-map",
        f"0:{idx}",
        "-c",
        "copy",
        "-f",
        "data",
        "-",
    ]
    p = subprocess.run(cmd, capture_output=True, timeout=180, check=False)
    return p.stdout


def probe_packet_times(path, ffprobe, stream_index):
    cmd = [
        ffprobe,
        "-v",
        "error",
        "-select_streams",
        str(stream_index),
        "-show_entries",
        "packet=pts_time",
        "-of",
        "csv=p=0",
        str(path),
    ]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=120, check=False)
    if p.returncode != 0:
        return []
    times = []
    for line in p.stdout.splitlines():
        line = line.strip()
        if not line or line == "N/A":
            continue
        try:
            times.append(float(line))
        except ValueError:
            return []
    return times


def extract_samples(path, ffmpeg, ffprobe):
    for idx in (4, 5, 6):
        data = extract_track(path, idx, ffmpeg)
        if len(data) < 32:
            continue
        times = probe_packet_times(path, ffprobe, idx)
        if times:
            try:
                samples = decode(data, times)
            except ValueError:
                continue
        else:
            samples = decode(data)
        if samples:
            return samples, True
    return [], False


def probe_duration(path, ffprobe):
    cmd = [
        ffprobe,
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=duration",
        "-of",
        "default=nw=1:nk=1",
        str(path),
    ]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False)
    try:
        value = float(p.stdout.strip())
    except ValueError:
        return None
    return value if math.isfinite(value) and value > 0 else None


def curl_text(args, timeout=300, data=None):
    cmd = ["curl", "-sS", "-L", "--max-time", str(timeout)] + args
    p = subprocess.run(
        cmd,
        input=data,
        capture_output=True,
        text=True,
        timeout=timeout + 30,
        check=False,
    )
    return p.returncode, p.stdout, p.stderr


def parse_batch(text):
    out = {}
    for row in csv.reader(text.splitlines()):
        if not row:
            continue
        pid = row[0].strip().strip('"')
        if pid.lower() in ("unique id", "id"):
            continue
        match = row[3].strip().strip('"').lower() if len(row) >= 4 else ""
        if match == "tie":
            out[pid] = {"kind": "tie"}
        elif match == "match" and len(row) >= 6:
            county_raw = row[5].strip().strip('"')
            out[pid] = {
                "kind": "match",
                "state_fips": row[4].strip().strip('"').zfill(2),
                "county_fips": county_raw.zfill(3) if county_raw else "",
            }
        else:
            out[pid] = {"kind": "no_match"}
    return out


def json_lookup(lon, lat):
    url = f"{POINT_URL}?x={lon}&y={lat}&benchmark=Public_AR_Current&vintage=Current_Current&format=json"
    rc, body, _ = curl_text([url, "-w", "\n__HTTP_CODE__:%{http_code}\n"], timeout=90)
    if rc != 0:
        return None
    marker = "__HTTP_CODE__:"
    if marker not in body:
        return None
    response, code = body.rsplit(marker, 1)
    if code.strip() != "200":
        return None
    try:
        data = json.loads(response)
    except json.JSONDecodeError:
        return None
    geos = data.get("result", {}).get("geographies", {})
    states = geos.get("States", [])
    counties = geos.get("Counties", [])
    state_fips = ""
    state_name = ""
    if states:
        state_fips = str(states[0].get("STATE") or states[0].get("GEOID") or "").zfill(
            2
        )
        state_name = states[0].get("NAME") or states[0].get("STUSAB") or ""
    county_fips = ""
    county_name = ""
    if counties:
        county_fips = str(counties[0].get("COUNTY") or "").zfill(3)
        county_name = counties[0].get("NAME") or ""
        if not state_fips:
            state_fips = str(counties[0].get("STATE") or "").zfill(2)
    if not state_name:
        state_name = FIPS_TO_STATE.get(state_fips, UNKNOWN_STATE)
    if not county_name and county_fips:
        county_name = f"County {county_fips}"
    return {
        "state_fips": state_fips,
        "county_fips": county_fips,
        "state": state_name,
        "county": county_name,
    }


def run_batch(points):
    rows = [["Unique ID", "Longitude", "Latitude"]]
    for pid, lon, lat in points:
        rows.append([pid, lon, lat])
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerows(rows)
    text = buf.getvalue()
    last_error = "unknown error"
    for attempt in range(3):
        rc, body, err = curl_text(
            [
                "--form",
                "coordinatesFile=@-;filename=points.csv",
                "--form",
                "benchmark=Public_AR_Current",
                "--form",
                "vintage=Current_Current",
                "-w",
                "\n__HTTP_CODE__:%{http_code}\n",
                BATCH_URL,
            ],
            timeout=300,
            data=text,
        )
        if rc != 0:
            last_error = err.strip() or f"curl exit {rc}"
        else:
            marker = "__HTTP_CODE__:"
            if marker not in body:
                last_error = "response missing HTTP code"
            else:
                response, code = body.rsplit(marker, 1)
                if code.strip() != "200":
                    last_error = f"HTTP {code.strip()}"
                else:
                    return parse_batch(response)
        if attempt < 2:
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"Census batch request failed after 3 attempts: {last_error}")


def json_lookup_many(points, cache, workers=4):
    unique = []
    seen = set()
    for pid, lon, lat in points:
        key = (round(float(lon), 5), round(float(lat), 5))
        if key in cache or key in seen:
            continue
        seen.add(key)
        unique.append((key, float(lon), float(lat)))
    if not unique:
        return
    worker_count = max(1, min(workers, len(unique)))

    def fetch(item):
        key, lon, lat = item
        return key, json_lookup(lon, lat)

    with ThreadPoolExecutor(max_workers=worker_count) as executor:
        for key, result in executor.map(fetch, unique):
            cache[key] = result


def resolve_census(points, census, workers=1):
    point_lookup = census["points"]
    county_lookup = census["counties"]
    batch_results = {}
    json_failures = 0
    chunks = [points[start : start + CHUNK] for start in range(0, len(points), CHUNK)]
    for index, chunk in enumerate(chunks, start=1):
        print(f"census: batch {index} ({len(chunk)} points)", file=sys.stderr)

    def record_batch(batch, chunk):
        expected = {pid for pid, _, _ in chunk}
        batch_results.update(batch)
        for pid in expected - set(batch):
            batch_results[pid] = {"kind": "no_match"}

    worker_count = max(1, min(workers, len(chunks) or 1))
    if worker_count == 1:
        for chunk in chunks:
            record_batch(run_batch(chunk), chunk)
    else:
        with ThreadPoolExecutor(max_workers=worker_count) as executor:
            futures = [executor.submit(run_batch, chunk) for chunk in chunks]
            for future, chunk in zip(futures, chunks):
                record_batch(future.result(), chunk)

    json_points = []
    for pid, lon, lat in points:
        rec = batch_results.get(pid, {"kind": "no_match"})
        if rec["kind"] == "match":
            key = f"{rec['state_fips']}:{rec['county_fips']}"
            county_lookup.setdefault(
                key,
                {
                    "state_fips": rec["state_fips"],
                    "county_fips": rec["county_fips"],
                    "state": FIPS_TO_STATE.get(rec["state_fips"], UNKNOWN_STATE),
                    "county": "",
                },
            )
            point_lookup[pid] = {
                "state_fips": rec["state_fips"],
                "county_fips": rec["county_fips"],
                "state": FIPS_TO_STATE.get(rec["state_fips"], UNKNOWN_STATE),
                "county": "",
                "source": "batch",
            }
            continue
        json_points.append((pid, lon, lat))

    json_cache = {}
    json_lookup_many(json_points, json_cache, workers=max(1, min(4, workers)))
    for pid, lon, lat in json_points:
        key = (round(float(lon), 5), round(float(lat), 5))
        j = json_cache.get(key)
        if j:
            point_lookup[pid] = {
                "state_fips": j["state_fips"],
                "county_fips": j["county_fips"],
                "state": j["state"],
                "county": j["county"],
                "source": "json",
            }
        else:
            json_failures += 1
            point_lookup[pid] = {
                "state_fips": "",
                "county_fips": "",
                "state": UNKNOWN_STATE,
                "county": UNKNOWN_COUNTY,
                "source": "missing",
            }

    for key, rec in list(county_lookup.items()):
        if rec.get("county") or not rec.get("county_fips"):
            continue
        representative = next(
            (
                (lon, lat)
                for pid, lon, lat in points
                if point_lookup.get(pid, {}).get("state_fips") == rec["state_fips"]
                and point_lookup[pid].get("county_fips") == rec["county_fips"]
            ),
            None,
        )
        if not representative:
            continue
        key = (round(float(representative[0]), 5), round(float(representative[1]), 5))
        j = json_cache.get(key)
        if j is None:
            j = json_lookup(representative[0], representative[1])
            json_cache[key] = j
        if j:
            rec["county"] = j.get("county") or rec["county"]
            rec["state"] = j.get("state") or rec["state"]
        else:
            json_failures += 1

    for pid, _, _ in points:
        rec = point_lookup.get(pid)
        if not rec:
            continue
        key = f"{rec.get('state_fips', '')}:{rec.get('county_fips', '')}"
        county = county_lookup.get(key, {})
        rec["state"] = (
            rec.get("state")
            or county.get("state")
            or FIPS_TO_STATE.get(rec.get("state_fips", ""), UNKNOWN_STATE)
        )
        rec["county"] = (
            rec.get("county")
            or county.get("county")
            or (
                f"County {rec['county_fips']}"
                if rec.get("county_fips")
                else UNKNOWN_COUNTY
            )
        )
    return json_failures


def format_duration(seconds):
    total = round(seconds)
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}"


def ass_time(seconds):
    total = round(float(seconds) * 100)
    hours, remainder = divmod(total, 360000)
    minutes, remainder = divmod(remainder, 6000)
    secs, centis = divmod(remainder, 100)
    return f"{hours}:{minutes:02d}:{secs:02d}.{centis:02d}"


def load_road_abbreviations(path=None):
    raw = path or os.environ.get("DASHCAM_ROAD_ABBREVIATIONS")
    target = Path(raw).expanduser() if raw else DEFAULT_ROAD_ABBREVIATIONS
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"cannot read road abbreviations {target}: {exc}") from exc
    if not isinstance(payload, dict) or not all(
        isinstance(key, str) and isinstance(value, str)
        for key, value in payload.items()
    ):
        raise RuntimeError(f"invalid road abbreviations mapping: {target}")
    return {key.lower(): value for key, value in payload.items()}


def abbreviate_road_name(value, abbreviations):
    if not value or not abbreviations:
        return value or ""
    keys = sorted(abbreviations, key=len, reverse=True)
    pattern = re.compile(
        r"\b(?:" + "|".join(re.escape(key) for key in keys) + r")\b",
        re.IGNORECASE,
    )
    return pattern.sub(
        lambda match: abbreviations.get(match.group(0).lower(), match.group(0)),
        value,
    )


def road_label_for(name, ref, abbreviations=None):
    name = abbreviate_road_name(name, abbreviations)
    if ref and name:
        return f"{ref} · {name}"
    if ref:
        return ref
    return name or ""


def road_db_label(dsn=None):
    if dsn or os.environ.get("OSM_ROADS_DSN"):
        return "OSM_ROADS_DSN"
    host = os.environ.get("OSM_ROADS_HOST", "127.0.0.1")
    port = os.environ.get("OSM_ROADS_PORT", "5433")
    dbname = os.environ.get("OSM_ROADS_DB", "osm_roads")
    user = os.environ.get("OSM_ROADS_USER", getpass.getuser())
    return f"{host}:{port}/{dbname} as {user}"


def env_int(name, default):
    try:
        return int(os.environ.get(name, str(default)))
    except ValueError as exc:
        raise RuntimeError(f"{name} must be an integer") from exc


def pgpass_path():
    return Path(os.environ.get("PGPASSFILE") or (Path.home() / ".pgpass"))


def validate_pgpass_permissions(dsn=None):
    if os.environ.get("PGPASSWORD"):
        return
    if dsn and "password=" in dsn:
        return
    path = pgpass_path()
    try:
        full_mode = path.stat().st_mode & 0o7777
    except FileNotFoundError:
        return
    except OSError as exc:
        raise RuntimeError(f"cannot inspect {path}: {exc}") from exc
    if full_mode & 0o077:
        raise RuntimeError(
            f"insecure permissions on {path} ({full_mode:04o}); run chmod 600 {path}"
        )


class RoadNamer:
    def __init__(self, dsn=None, batch_size=ROAD_BATCH_SIZE, abbreviations=None):
        self.dsn = dsn or os.environ.get("OSM_ROADS_DSN")
        self.batch_size = max(1, int(batch_size))
        self.abbreviations = abbreviations or {}
        self.con = None
        self.error_type = None
        self.states = set()

    def connect(self):
        validate_pgpass_permissions(self.dsn)
        try:
            import psycopg
            from psycopg import Error as PsycopgError
            from psycopg.rows import dict_row
        except ImportError as exc:
            raise RuntimeError(
                "psycopg is required for road naming; run `uv sync --extra roads` "
                "or use --no-roads"
            ) from exc
        self.error_type = PsycopgError
        try:
            if self.dsn:
                self.con = psycopg.connect(
                    self.dsn, row_factory=dict_row, connect_timeout=15
                )
            else:
                self.con = psycopg.connect(
                    host=os.environ.get("OSM_ROADS_HOST", "127.0.0.1"),
                    port=env_int("OSM_ROADS_PORT", 5433),
                    dbname=os.environ.get("OSM_ROADS_DB", "osm_roads"),
                    user=os.environ.get("OSM_ROADS_USER", getpass.getuser()),
                    row_factory=dict_row,
                    connect_timeout=15,
                )
            with self.con.cursor() as cur:
                cur.execute("SET statement_timeout = '30s'")
                cur.execute("SELECT state FROM road_db_meta ORDER BY 1")
                self.states = {row["state"] for row in cur.fetchall()}
        except PsycopgError as exc:
            raise RuntimeError(f"road database connection failed: {exc}") from exc

    def close(self):
        if self.con is not None:
            self.con.close()
            self.con = None

    def _query_many(self, ids, lats, lons, states):
        with self.con.cursor() as cur:
            cur.execute(
                ROAD_BATCH_SQL,
                (ids, lats, lons, states, ROAD_TOLERANCE_M),
            )
            return cur.fetchall()

    def lookup_many(self, points):
        if not points:
            return {}
        ids = [p[0] for p in points]
        lats = [p[1] for p in points]
        lons = [p[2] for p in points]
        states = [p[3] for p in points]
        try:
            rows = self._query_many(ids, lats, lons, states)
        except self.error_type:
            try:
                self.close()
                self.connect()
                rows = self._query_many(ids, lats, lons, states)
            except (self.error_type, RuntimeError) as exc:
                raise RuntimeError(
                    f"road batch lookup failed after reconnect: {exc}"
                ) from exc
        best = {}
        for c in rows:
            distance = float(c["distance"])
            if distance > ROAD_TOLERANCE_M:
                continue
            idx = int(c["idx"])
            score = distance + (
                0.0 if c["highway"] in ("motorway", "trunk", "primary") else 4.0
            )
            if idx not in best or score < best[idx][0]:
                best[idx] = (score, c)
        return {
            idx: road_label_for(c["name"], c["ref"], self.abbreviations)
            for idx, (_, c) in best.items()
        }

    def annotate(self, timeline):
        points = []
        offsets = {}
        for row in timeline:
            raw_state = row.get("state", "")
            state = STATE_ABBR.get(raw_state, "")
            if raw_state in (NO_GPS, UNKNOWN_STATE, ""):
                continue
            if state not in self.states:
                continue
            lat = row.get("lat")
            lon = row.get("lon")
            if lat in ("", None) or lon in ("", None):
                continue
            idx = len(points)
            points.append((idx, float(lat), float(lon), state))
            offsets[idx] = int(row["offset"])

        labels = {}
        for start in range(0, len(points), self.batch_size):
            batch = points[start : start + self.batch_size]
            for idx, label in self.lookup_many(batch).items():
                labels[offsets[idx]] = label

        active = ""
        candidate = ""
        candidate_count = 0
        blank_count = 0
        events = []

        def mark_blank():
            nonlocal active, candidate, candidate_count, blank_count
            blank_count += 1
            if blank_count >= ROAD_STABLE_SECONDS:
                active = ""
                candidate = ""
                candidate_count = 0

        for row in timeline:
            road = ""
            raw_state = row.get("state", "")
            state = STATE_ABBR.get(raw_state, "")
            if raw_state in (NO_GPS, UNKNOWN_STATE, ""):
                row["road"] = ""
                mark_blank()
                continue
            if state not in self.states:
                active = ""
                candidate = ""
                candidate_count = 0
                blank_count = 0
                row["road"] = ""
                continue
            lat = row.get("lat")
            lon = row.get("lon")
            if lat in ("", None) or lon in ("", None):
                row["road"] = ""
                mark_blank()
                continue
            label = labels.get(int(row["offset"]), "")
            if not label:
                mark_blank()
            else:
                blank_count = 0
                if label == active:
                    candidate = ""
                    candidate_count = 0
                else:
                    if label != candidate:
                        candidate = label
                        candidate_count = 1
                    else:
                        candidate_count += 1
                    if candidate_count >= ROAD_STABLE_SECONDS:
                        active = label
                        candidate = ""
                        candidate_count = 0
                        events.append({"offset": int(row["offset"]), "road": active})
                road = active
            row["road"] = road
        return events


def ass_escape(text):
    return text.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}")


def haversine_m(lat1, lon1, lat2, lon2):
    radius = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * radius * math.asin(math.sqrt(h))


def initial_bearing(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360.0) % 360.0


def compass_dir(degrees):
    return COMPASS[int((degrees + 11.25) // 22.5) % 16]


def annotate_bearings(timeline):
    previous = None
    for row in timeline:
        row["bearing"] = ""
        lat = row.get("lat")
        lon = row.get("lon")
        if lat in ("", None) or lon in ("", None):
            previous = None
            continue
        current = (float(row["offset"]), float(lat), float(lon))
        if previous is not None:
            dt = current[0] - previous[0]
            distance = haversine_m(previous[1], previous[2], current[1], current[2])
            if (
                0 < dt <= BEARING_MAX_GAP_SECONDS
                and distance <= BEARING_MAX_JUMP_M
                and distance / dt >= BEARING_LOW_SPEED_MPS
            ):
                row["bearing"] = compass_dir(
                    initial_bearing(previous[1], previous[2], current[1], current[2])
                )
        previous = current


def annotate_cities(timeline, city_index):
    for row in timeline:
        state_id = STATE_ABBR.get(row.get("state", ""), "")
        lat = row.get("lat")
        lon = row.get("lon")
        row["city"] = ""
        if not state_id or lat in ("", None) or lon in ("", None):
            continue
        try:
            lat_value = float(lat)
            lon_value = float(lon)
        except (TypeError, ValueError):
            continue
        city, _ = city_index.nearest(lat_value, lon_value, state_id)
        if city is not None:
            row["city"] = city.city


def build_ass(timeline, duration, gps_samples=None, gps_comments=False):
    lines = [ASS_HEADER]
    for row in timeline:
        start = float(row["offset"])
        if start >= duration:
            continue
        end = min(start + 1.0, duration)
        if end <= start:
            continue
        if row.get("state") == NO_GPS:
            text = NO_GPS
        else:
            parts = [row.get("city", ""), row.get("county", ""), row.get("state", "")]
            road = row.get("road")
            bearing = row.get("bearing", "")
            line = ""
            if road:
                line = ass_escape(road)
                if bearing:
                    line += f" ({bearing})"
            elif bearing:
                line = bearing
            if line:
                parts.append(line)
            text = "\\N".join(parts)
        lines.append(
            f"Dialogue: 0,{ass_time(start)},{ass_time(end)},Label,,0,0,0,,{text}\n"
        )
        if gps_comments and gps_samples is None:
            lat = row.get("lat")
            lon = row.get("lon")
            if lat not in ("", None) and lon not in ("", None):
                try:
                    lat_value = float(lat)
                    lon_value = float(lon)
                except (TypeError, ValueError):
                    continue
                if math.isfinite(lat_value) and math.isfinite(lon_value):
                    lines.append(
                        f"Comment: 0,{ass_time(start)},{ass_time(end)},Label,,0,0,0,,"
                        f"lat={lat_value:.6f},lon={lon_value:.6f}\n"
                    )
    if gps_comments and gps_samples is not None:
        for offset, lat, lon, _ in gps_samples:
            start = float(offset)
            if start >= duration:
                continue
            end = min(start + 1.0, duration)
            if end <= start:
                continue
            lines.append(
                f"Comment: 0,{ass_time(start)},{ass_time(end)},Label,,0,0,0,,"
                f"lat={float(lat):.6f},lon={float(lon):.6f}\n"
            )
    return "".join(lines)


def sidecar_path(video, suffix):
    target = video.resolve()
    return target.with_name(target.stem + suffix)


def cleanup_stale_temps(path, max_age=3600):
    now = time.time()
    for temp in path.parent.glob(f".{path.name}.tmp-*"):
        try:
            if now - temp.stat().st_mtime > max_age:
                temp.unlink()
        except OSError:
            pass


def atomic_write(path, content):
    path = Path(path)
    try:
        existing_mode = path.stat().st_mode & 0o7777
    except OSError:
        existing_mode = None
    cleanup_stale_temps(path)
    fd, tmp_name = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.tmp-", text=True
    )
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        if existing_mode is None:
            mask = os.umask(0)
            os.umask(mask)
            existing_mode = 0o666 & ~mask
        os.chmod(tmp, existing_mode)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def build_timeline(samples, duration, point_lookup):
    rows_by_offset = {}
    prev_state = ""
    prev_county = ""
    for offset, lat, lon, utc in sorted(samples):
        key_offset = round(float(offset))
        point = point_lookup.get((key_offset, lat, lon, utc))
        state = point["state"] if point else ""
        county = point["county"] if point else ""
        if not state or state == UNKNOWN_STATE:
            state = prev_state or UNKNOWN_STATE
        if not county or county == UNKNOWN_COUNTY:
            county = prev_county or UNKNOWN_COUNTY
        rows_by_offset[key_offset] = {
            "offset": key_offset,
            "lat": lat,
            "lon": lon,
            "utc": utc,
            "state": state,
            "county": county,
            "match": point["source"] if point else "missing",
        }
        prev_state = state
        prev_county = county
    timeline = []
    for i in range(duration):
        if i in rows_by_offset:
            timeline.append(rows_by_offset[i])
        else:
            timeline.append(
                {
                    "offset": i,
                    "lat": "",
                    "lon": "",
                    "utc": "",
                    "state": NO_GPS,
                    "county": "",
                    "match": "no_gps",
                }
            )
    switches = []
    for i in range(1, len(timeline)):
        prev = timeline[i - 1]
        cur = timeline[i]
        if cur["state"] == prev["state"]:
            continue
        if prev["state"] in (NO_GPS, UNKNOWN_STATE) or cur["state"] in (
            NO_GPS,
            UNKNOWN_STATE,
        ):
            continue
        switches.append(
            {
                "switch_offset_s": cur["offset"],
                "from_state": prev["state"],
                "from_county": prev["county"],
                "to_state": cur["state"],
                "to_county": cur["county"],
            }
        )
    return timeline, switches



def main():
    parser = argparse.ArgumentParser(
        description="Create city/county/state, road, and bearing ASS sidecars for dashcam videos.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "-r", "--repo", required=True, help="directory containing videos"
    )
    parser.add_argument(
        "-n",
        "--dry-run",
        action="store_true",
        help="evaluate the task and report counts; no writes or network",
    )
    parser.add_argument(
        "-f", "--force", action="store_true", help="overwrite existing sidecars"
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=6,
        help="parallel decode workers (default: %(default)s)",
    )
    parser.add_argument(
        "--no-roads",
        dest="roads",
        action="store_false",
        help="skip road-name lookup from osm_roads",
    )
    parser.add_argument(
        "--no-bearing",
        dest="bearing",
        action="store_false",
        help="skip GPS-derived bearing labels",
    )
    parser.add_argument(
        "--abbreviations",
        type=Path,
        default=None,
        help=(
            "road abbreviation JSON (default: DASHCAM_ROAD_ABBREVIATIONS or "
            "viewer/road-abbreviations.json in this repository)"
        ),
    )
    parser.add_argument(
        "--no-abbreviate",
        dest="abbreviate",
        action="store_false",
        help="keep full road names in generated sidecars",
    )
    parser.add_argument(
        "--cities",
        type=Path,
        default=None,
        help=(
            "SimpleMaps cities CSV (default: DASHCAM_CITIES or "
            "data/simplemaps_uscities_basicv1/uscities.csv in this repository)"
        ),
    )
    parser.add_argument(
        "--no-city",
        dest="city",
        action="store_false",
        help="skip nearest-city lookup",
    )
    parser.add_argument(
        "--gps-comments",
        action="store_true",
        help="include non-rendering lat/lon comments in sidecars",
    )
    parser.add_argument(
        "--road-batch-size",
        type=int,
        default=ROAD_BATCH_SIZE,
        help="GPS points per road query batch (default: %(default)s)",
    )
    parser.add_argument(
        "--census-workers",
        type=int,
        default=2,
        help="parallel Census batch workers (default: %(default)s)",
    )
    parser.add_argument("--verbose", action="store_true", help="per-video output")
    args = parser.parse_args()

    road_dsn = os.environ.get("OSM_ROADS_DSN")
    road_abbreviations = {}
    if args.roads and args.abbreviate and not args.dry_run:
        try:
            road_abbreviations = load_road_abbreviations(args.abbreviations)
        except RuntimeError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1

    city_index = None
    if args.city:
        cities_path = Path(
            args.cities or os.environ.get("DASHCAM_CITIES") or DEFAULT_CITIES
        ).expanduser()
        try:
            city_index = CityIndex(load_cities(cities_path))
        except (OSError, ValueError) as exc:
            print(f"error: cannot load cities from {cities_path}: {exc}", file=sys.stderr)
            return 1
    repo = Path(args.repo).expanduser().resolve()
    if not repo.is_dir():
        print(f"error: repo path is not a directory: {repo}", file=sys.stderr)
        return 1

    if args.roads and not args.dry_run:
        try:
            validate_pgpass_permissions(road_dsn)
        except RuntimeError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1

    try:
        ffmpeg = find_ffmpeg(None)
        if not ffmpeg:
            raise FileNotFoundError("ffmpeg not found")
        ffprobe = find_ffprobe(None, ffmpeg)
        if not ffprobe:
            raise FileNotFoundError("ffprobe not found")
    except (FileNotFoundError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    census = {"points": {}, "counties": {}}

    files = sorted(
        p
        for p in repo.rglob(VIDEO_PATTERN)
        if p.is_file() and REC_RE.fullmatch(p.name)
    )
    videos = [p for p in files if not p.name.endswith(SIDECAR_SUFFIX)]
    if not videos:
        print(f"nothing to do: no videos matched {VIDEO_PATTERN!r} in {repo}")
        return 0

    samples_by_video = {}
    has_track_by_video = {}
    unsupported = []
    errors = []

    def load_video(path):
        samples, has_track = extract_samples(path, ffmpeg, ffprobe)
        duration = probe_duration(path, ffprobe)
        return samples, has_track, duration

    durations_by_video = {}
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
        futures = {ex.submit(load_video, path): path for path in videos}
        for future in as_completed(futures):
            path = futures[future]
            try:
                samples, has_track, duration = future.result()
                samples_by_video[path] = samples
                has_track_by_video[path] = has_track
                durations_by_video[path] = duration
                if not has_track:
                    unsupported.append(path)
                    print(
                        f"warning: {path}: no supported GPS data track; skipping",
                        file=sys.stderr,
                    )
                elif args.verbose:
                    print(f"decode: {path.name}: {len(samples)} samples")
            except (OSError, subprocess.SubprocessError, ValueError) as exc:
                errors.append((path, str(exc)))
                print(f"error: {path}: {exc}", file=sys.stderr)

    existing = 0
    eligible = []
    for path in videos:
        sidecar = sidecar_path(path, SIDECAR_SUFFIX)
        if sidecar.exists():
            existing += 1
        if not has_track_by_video.get(path, False):
            continue
        if args.force or not sidecar.exists():
            eligible.append(path)

    skipped = len(videos) - len(eligible) - len(unsupported) - len(errors)

    if args.dry_run:
        total_gps = sum(
            len(samples_by_video.get(path, []))
            for path in videos
            if has_track_by_video.get(path)
        )
        eligible_gps = sum(len(samples_by_video.get(path, [])) for path in eligible)
        total_batches = math.ceil(total_gps / CHUNK) if total_gps else 0
        needed_batches = math.ceil(eligible_gps / CHUNK) if eligible_gps else 0

        total_no_gps = 0
        no_gps_clips = 0
        partial_gap_clips = 0
        total_duration = 0.0
        for path in videos:
            if not has_track_by_video.get(path, False):
                continue
            samples = samples_by_video.get(path, [])
            duration = durations_by_video.get(path)
            if duration is None:
                errors.append((path, "duration unavailable"))
                print(f"error: {path}: duration unavailable", file=sys.stderr)
                continue
            max_valid = max((round(float(offset)) for offset, _, _, _ in samples), default=-1)
            duration = max(1, round(duration), max_valid + 1)
            total_duration += duration
            valid_offsets = {
                round(float(offset))
                for offset, _, _, _ in samples
                if 0 <= round(float(offset)) < duration
            }
            missing = duration - len(valid_offsets)
            total_no_gps += missing
            if not samples:
                no_gps_clips += 1
            elif missing:
                partial_gap_clips += 1

        print(f"videos matched: {len(videos)}")
        print(f"existing sidecars: {existing}")
        print(f"skipped: {skipped}")
        print(f"eligible: {len(eligible)}")
        print(f"would write: {len(eligible)}")
        print(f"gps coordinates: {total_gps}")
        print(f"gps coordinates eligible: {eligible_gps}")
        print(f"census batches total: {total_batches}")
        print(f"census batches needed: {needed_batches}")
        print(f"no-gps seconds: {total_no_gps}")
        print(f"no-gps clips: {no_gps_clips}")
        print(f"partial-gap clips: {partial_gap_clips}")
        print(f"total duration: {format_duration(total_duration)}")
        print(f"roads: {'on' if args.roads else 'off'}")
        print(f"cities: {'on' if args.city else 'off'}")
        if args.roads:
            print(f"road database: {road_db_label(road_dsn)}")
            print("road naming: not queried in dry-run")
        print(f"unsupported files: {len(unsupported)}")
        print(f"errors: {len(errors)}")
        return 1 if errors or unsupported else 0

    all_points = []
    for path in eligible:
        samples = samples_by_video.get(path, [])
        rel = path.relative_to(repo).as_posix()
        for offset, lat, lon, utc in samples:
            all_points.append((f"{rel}:{offset}", lon, lat))

    try:
        census_failures = resolve_census(
            all_points, census, workers=args.census_workers
        )
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"error: Census lookup failed: {exc}", file=sys.stderr)
        return 1

    if census_failures:
        print(
            f"warning: {census_failures} Census JSON lookups failed; "
            "sidecars may contain Unknown State/County",
            file=sys.stderr,
        )

    road_namer = None
    if args.roads and eligible:
        road_namer = RoadNamer(
            road_dsn, args.road_batch_size, road_abbreviations
        )
        try:
            road_namer.connect()
        except RuntimeError as exc:
            print(
                f"warning: road lookup disabled: {exc}", file=sys.stderr
            )
            road_namer = None
        if road_namer is not None:
            atexit.register(road_namer.close)
        if args.verbose:
            print(f"roads: {road_db_label(road_dsn)}", file=sys.stderr)

    total_samples = 0
    total_switches = 0
    total_no_gps = 0
    total_road_seconds = 0
    total_road_switches = 0
    written = 0

    for path in eligible:
        samples = samples_by_video.get(path, [])
        sidecar = sidecar_path(path, SIDECAR_SUFFIX)
        duration = durations_by_video.get(path)
        if duration is None:
            errors.append((path, "duration unavailable"))
            print(f"error: {path}: duration unavailable", file=sys.stderr)
            continue
        max_valid = max((round(float(offset)) for offset, _, _, _ in samples), default=-1)
        video_duration = duration
        duration = max(1, math.ceil(duration), max_valid + 1)
        points_for_video = {}
        rel = path.relative_to(repo).as_posix()
        for offset, lat, lon, utc in samples:
            pid = f"{rel}:{offset}"
            point = census["points"].get(pid)
            if point:
                points_for_video[(round(float(offset)), lat, lon, utc)] = point
        timeline, switches = build_timeline(samples, duration, points_for_video)
        if args.bearing:
            annotate_bearings(timeline)
        if city_index is not None:
            annotate_cities(timeline, city_index)
        road_switches = []
        if road_namer is not None:
            try:
                road_switches = road_namer.annotate(timeline)
            except (RuntimeError, OSError) as exc:
                print(
                    f"warning: {path}: road lookup failed; continuing without roads: {exc}",
                    file=sys.stderr,
                )
                road_namer.close()
                road_namer = None
        total_samples += len(samples)
        total_switches += len(switches)
        total_no_gps += sum(1 for row in timeline if row["state"] == NO_GPS)
        total_road_seconds += sum(1 for row in timeline if row.get("road"))
        total_road_switches += len(road_switches)
        try:
            atomic_write(
                sidecar,
                build_ass(
                    timeline,
                    video_duration,
                    samples,
                    gps_comments=args.gps_comments,
                ),
            )
        except OSError as exc:
            errors.append((path, str(exc)))
            print(f"error: {sidecar}: {exc}", file=sys.stderr)
            continue
        written += 1
        if args.verbose:
            print(
                f"write: {sidecar} ({len(samples)} samples, "
                f"{len(switches)} state switches, {len(road_switches)} road switches)"
            )

    if road_namer is not None:
        road_namer.close()

    print(
        f"videos: {len(videos)}  eligible: {len(eligible)}  samples: {total_samples}  "
        f"switches: {total_switches}  no-gps-seconds: {total_no_gps}  "
        f"roads: {'on' if args.roads else 'off'}  road-seconds: {total_road_seconds}  "
        f"road-switches: {total_road_switches}  written: {written}  "
        f"skipped: {skipped}  unsupported: {len(unsupported)}  errors: {len(errors)}  "
        f"census-json-failures: {census_failures}"
    )
    return 1 if errors or unsupported else 0


if __name__ == "__main__":
    raise SystemExit(main())
