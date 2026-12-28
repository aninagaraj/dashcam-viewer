#!/usr/bin/env python3
"""Build or update the osm_roads PostGIS database from Geofabrik extracts."""

import argparse
import fcntl
import getpass
import hashlib
import itertools
import os
import re
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

import psycopg
import pyogrio
import shapely

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
DATA.mkdir(parents=True, exist_ok=True)

STATES = {
    "AL": ("alabama", "Alabama"),
    "AK": ("alaska", "Alaska"),
    "AZ": ("arizona", "Arizona"),
    "AR": ("arkansas", "Arkansas"),
    "CA": ("california", "California"),
    "CO": ("colorado", "Colorado"),
    "CT": ("connecticut", "Connecticut"),
    "DE": ("delaware", "Delaware"),
    "DC": ("district-of-columbia", "District of Columbia"),
    "FL": ("florida", "Florida"),
    "GA": ("georgia", "Georgia"),
    "HI": ("hawaii", "Hawaii"),
    "ID": ("idaho", "Idaho"),
    "IL": ("illinois", "Illinois"),
    "IN": ("indiana", "Indiana"),
    "IA": ("iowa", "Iowa"),
    "KS": ("kansas", "Kansas"),
    "KY": ("kentucky", "Kentucky"),
    "LA": ("louisiana", "Louisiana"),
    "ME": ("maine", "Maine"),
    "MD": ("maryland", "Maryland"),
    "MA": ("massachusetts", "Massachusetts"),
    "MI": ("michigan", "Michigan"),
    "MN": ("minnesota", "Minnesota"),
    "MS": ("mississippi", "Mississippi"),
    "MO": ("missouri", "Missouri"),
    "MT": ("montana", "Montana"),
    "NE": ("nebraska", "Nebraska"),
    "NV": ("nevada", "Nevada"),
    "NH": ("new-hampshire", "New Hampshire"),
    "NJ": ("new-jersey", "New Jersey"),
    "NM": ("new-mexico", "New Mexico"),
    "NY": ("new-york", "New York"),
    "NC": ("north-carolina", "North Carolina"),
    "ND": ("north-dakota", "North Dakota"),
    "OH": ("ohio", "Ohio"),
    "OK": ("oklahoma", "Oklahoma"),
    "OR": ("oregon", "Oregon"),
    "PA": ("pennsylvania", "Pennsylvania"),
    "PR": ("puerto-rico", "Puerto Rico"),
    "RI": ("rhode-island", "Rhode Island"),
    "SC": ("south-carolina", "South Carolina"),
    "SD": ("south-dakota", "South Dakota"),
    "TN": ("tennessee", "Tennessee"),
    "TX": ("texas", "Texas"),
    "UT": ("utah", "Utah"),
    "VT": ("vermont", "Vermont"),
    "VA": ("virginia", "Virginia"),
    "VI": ("us-virgin-islands", "U.S. Virgin Islands"),
    "WA": ("washington", "Washington"),
    "WV": ("west-virginia", "West Virginia"),
    "WI": ("wisconsin", "Wisconsin"),
    "WY": ("wyoming", "Wyoming"),
}
BASE_URL = "https://download.geofabrik.de/north-america/us"

THROUGH = {
    "motorway",
    "trunk",
    "primary",
    "secondary",
    "tertiary",
    "unclassified",
    "residential",
    "living_street",
    "motorway_link",
    "trunk_link",
    "primary_link",
    "secondary_link",
    "tertiary_link",
}
METRIC = "EPSG:5070"

SCHEMA = ROOT / "schema.sql"


def connect():
    dsn = os.environ.get("OSM_ROADS_DSN")
    if dsn:
        return psycopg.connect(dsn)
    return psycopg.connect(
        host=os.environ.get("OSM_ROADS_HOST", "127.0.0.1"),
        port=int(os.environ.get("OSM_ROADS_PORT", "5433")),
        dbname=os.environ.get("OSM_ROADS_DB", "osm_roads"),
        user=os.environ.get("OSM_ROADS_USER", getpass.getuser()),
    )


def apply_schema(con):
    sql = SCHEMA.read_text(encoding="utf-8")
    lines = [line for line in sql.splitlines() if not line.strip().startswith("--")]
    for statement in "\n".join(lines).split(";"):
        statement = statement.strip()
        if statement:
            con.execute(statement)
    con.execute(
        "ALTER TABLE road_db_meta ADD COLUMN IF NOT EXISTS source_md5 text"
    )
    allowed = ",".join(f"'{code}'" for code in sorted(STATES))
    for table, name in (
        ("road_segments", "road_segments_state_check"),
        ("road_db_meta", "road_db_meta_state_check"),
    ):
        row = con.execute(
            "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
            "WHERE conrelid = %s::regclass AND conname = %s",
            (table, name),
        ).fetchone()
        if not row or not all(f"'{code}'" in row[0] for code in STATES):
            con.execute(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {name}")
            con.execute(
                f"ALTER TABLE {table} ADD CONSTRAINT {name} "
                f"CHECK (state IN ({allowed}))"
            )


def init_db():
    with connect() as con:
        apply_schema(con)
    print("database initialized")


def pbf_path(code):
    slug, _ = STATES[code]
    return DATA / f"{slug}-latest.osm.pbf"


def pbf_url(code):
    slug, _ = STATES[code]
    return f"{BASE_URL}/{slug}-latest.osm.pbf"


def ts():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def human_bytes(n):
    value = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{n} B"


class Reporter:
    def __init__(self, label, total, unit, step=10, interval=30):
        self.label = label
        self.total = total
        self.unit = unit
        self.step = step
        self.interval = interval
        self.next = step
        self.started = time.monotonic()
        self.last = self.started

    def update(self, current, extra=""):
        now = time.monotonic()
        if self.total:
            pct = current * 100.0 / self.total
            if pct < self.next and now - self.last < self.interval:
                return
            while self.next <= pct:
                self.next += self.step
            elapsed = max(now - self.started, 0.001)
            rate = current / elapsed
            remaining = max(self.total - current, 0) / rate if rate else 0
            if self.unit == "bytes":
                progress = f"{human_bytes(current)}/{human_bytes(self.total)}"
                speed = f"{human_bytes(rate)}/s"
            else:
                progress = f"{current:,}/{self.total:,} {self.unit}"
                speed = f"{rate:,.0f} {self.unit}/s"
            line = (
                f"{ts()}  {self.label} {pct:3.0f}%  {progress}  "
                f"{speed}  ETA {int(remaining) // 60}m"
            )
        else:
            if now - self.last < self.interval:
                return
            line = f"{ts()}  {self.label} {current:,} {self.unit}  {extra}"
        print(line.rstrip(), flush=True)
        self.last = now

    def finish(self, current=None, extra="done"):
        value = self.total if current is None else current
        print(f"{ts()}  {self.label} 100%  {value:,}  {extra}", flush=True)


def remote_size(url):
    p = subprocess.run(
        ["curl", "-sIL", "--max-time", "30", url],
        capture_output=True,
        text=True,
        check=False,
    )
    for line in p.stdout.splitlines():
        if line.lower().startswith("content-length:"):
            try:
                return int(line.split(":", 1)[1].strip())
            except ValueError:
                return None
    return None


def md5_file(path):
    h = hashlib.md5()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def remote_md5(url):
    p = subprocess.run(
        ["curl", "-sSL", "--fail", "--max-time", "30", url + ".md5"],
        capture_output=True,
        text=True,
        check=False,
    )
    if p.returncode != 0:
        detail = p.stderr.strip() or f"curl exit {p.returncode}"
        raise RuntimeError(f"cannot fetch remote MD5 for {url}: {detail}")
    token = p.stdout.strip().split()
    if not token or not re.fullmatch(r"[0-9a-fA-F]{32}", token[0]):
        raise RuntimeError(f"invalid remote MD5 response for {url}")
    return token[0].lower()


def stored_md5(con, code):
    row = con.execute(
        "SELECT source_md5 FROM road_db_meta WHERE state = %s", (code,)
    ).fetchone()
    return row[0] if row else None


def loaded_states(con):
    try:
        rows = con.execute(
            "SELECT state FROM road_db_meta ORDER BY state"
        ).fetchall()
    except psycopg.errors.UndefinedTable as e:
        raise SystemExit(
            "--all: road_db_meta not found; run --init --states ... "
            "for the initial load"
        ) from e
    codes = [row[0] for row in rows if row[0]]
    if not codes:
        raise SystemExit(
            "--all: no loaded states; run --init --states ... "
            "for the initial load"
        )
    return codes


def download(code, force=False):
    slug, _ = STATES[code]
    path = pbf_path(code)
    url = f"{BASE_URL}/{slug}-latest.osm.pbf"
    print(f"{ts()}  download {code}: {url}", flush=True)
    remote = remote_md5(url)
    if path.is_file() and not force and md5_file(path) == remote:
        print(f"{ts()}  {code}: local PBF matches remote md5; skipping", flush=True)
        return remote
    tmp = path.with_suffix(".pbf.tmp")
    proc = subprocess.Popen(
        [
            "curl",
            "-L",
            "--fail",
            "--retry",
            "3",
            "--connect-timeout",
            "20",
            "--speed-time",
            "60",
            "--speed-limit",
            "1024",
            "-C",
            "-",
            "-o",
            str(tmp),
            url,
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    total = remote_size(url)
    reporter = Reporter(f"{code} download", total, "bytes")
    while proc.poll() is None:
        size = tmp.stat().st_size if tmp.is_file() else 0
        reporter.update(size)
        time.sleep(1)
    if proc.returncode != 0:
        raise RuntimeError(f"{code}: curl exit {proc.returncode}")
    size = tmp.stat().st_size if tmp.is_file() else 0
    reporter.finish(size)
    if md5_file(tmp) != remote:
        raise RuntimeError(f"{code}: downloaded PBF md5 mismatch")
    tmp.replace(path)
    print(f"{ts()}  downloaded {code}: {human_bytes(size)}", flush=True)
    return remote


def read_roads(code):
    path = pbf_path(code)
    if not path.is_file():
        raise FileNotFoundError(f"missing {path}")
    print(f"{ts()}  read {code}: {path}", flush=True)
    df = pyogrio.read_dataframe(str(path), layer="lines")
    df = df[df["highway"].isin(THROUGH)].copy()
    df["name"] = df["name"].fillna("").astype(str)
    df["ref"] = df.get("other_tags", "").map(extract_ref)
    df["oneway"] = df.get("other_tags", "").map(lambda v: extract_tag(v, "oneway"))
    df = df[(df["name"] != "") | (df["ref"] != "")]
    df = df.to_crs(METRIC)
    print(f"{ts()}  {code}: through ways {len(df):,}", flush=True)
    return df


def extract_tag(value, tag):
    if not isinstance(value, str):
        return ""
    marker = f'"{tag}"=>"'
    start = value.find(marker)
    if start < 0:
        return ""
    start += len(marker)
    end = value.find('"', start)
    return value[start:end] if end > start else ""


def extract_ref(value):
    return extract_tag(value, "ref")


def segments(df, code):
    for _, row in df.iterrows():
        geom = row.geometry
        if geom is None or geom.is_empty:
            continue
        coords = list(geom.coords)
        for a, b in itertools.pairwise(coords):
            if a == b:
                continue
            line = shapely.LineString([a, b])
            length = line.length
            if length <= 0:
                continue
            yield (
                row.get("osm_id"),
                code,
                row["name"],
                row["ref"],
                row["highway"],
                str(row.get("oneway", "")),
                float(length),
                shapely.to_wkb(line, hex=True),
            )


def load_state(code, con, force=False, source_md5=None):
    df = read_roads(code)
    stage = f"road_segments_stage_{code.lower()}"
    con.execute(f"DROP TABLE IF EXISTS {stage}")
    con.execute(
        f"CREATE UNLOGGED TABLE {stage} (LIKE road_segments INCLUDING DEFAULTS)"
    )
    sql = (
        f"COPY {stage} (osm_id,state,name,ref,highway,oneway,length_m,geom) "
        "FROM STDIN"
    )
    total_segments = sum(
        max(0, len(g.coords) - 1)
        for g in df.geometry
        if g is not None and not g.is_empty
    )
    reporter = Reporter(f"{code} segments", total_segments, "segments")
    count = 0
    with con.cursor() as cur, cur.copy(sql) as copy:
        for row in segments(df, code):
            copy.write_row(row)
            count += 1
            if count % 10000 == 0:
                reporter.update(count)
    reporter.finish(count)
    print(f"{ts()}  {code}: copied {count:,} segments", flush=True)
    if count == 0:
        raise RuntimeError(f"{code}: no road segments")
    if not force and abs(count - total_segments) > max(10, int(total_segments * 0.01)):
        raise RuntimeError(
            f"{code}: segment count {count} differs from expected {total_segments}"
        )
    previous = con.execute(
        "SELECT segment_count FROM road_db_meta WHERE state = %s", (code,)
    ).fetchone()
    if (
        previous
        and previous[0]
        and not force
        and (count < previous[0] * 0.5 or count > previous[0] * 1.5)
    ):
        raise RuntimeError(
            f"{code}: suspicious segment count {count} vs previous {previous[0]}; use --force"
        )
    con.execute("DELETE FROM road_segments WHERE state = %s", (code,))
    con.execute(
        f"INSERT INTO road_segments (osm_id,state,name,ref,highway,oneway,length_m,geom) "
        f"SELECT osm_id,state,name,ref,highway,oneway,length_m,geom FROM {stage}"
    )
    con.execute(f"DROP TABLE {stage}")
    source_date = datetime.fromtimestamp(
        pbf_path(code).stat().st_mtime, tz=timezone.utc
    )
    con.execute(
        "INSERT INTO road_db_meta "
        "(state,source_file,source_date,source_md5,loaded_at,segment_count) "
        "VALUES (%s,%s,%s,%s,clock_timestamp(),%s) "
        "ON CONFLICT (state) DO UPDATE SET source_file=EXCLUDED.source_file, "
        "source_date=EXCLUDED.source_date, source_md5=EXCLUDED.source_md5, "
        "loaded_at=EXCLUDED.loaded_at, segment_count=EXCLUDED.segment_count",
        (code, str(pbf_path(code)), source_date, source_md5, count),
    )
    print(f"{ts()}  {code}: swapped {count:,} segments", flush=True)


def acquire_lock(path_value):
    lock_path = Path(path_value).expanduser()
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = lock_path.open("a+")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    handle.seek(0)
    handle.truncate()
    handle.write(f"{os.getpid()}\n")
    handle.flush()
    return handle


def main():
    lock_handle = None
    if os.environ.get("OSM_ROADS_LOCK"):
        lock_handle = acquire_lock(os.environ["OSM_ROADS_LOCK"])
        if lock_handle is None:
            print(
                f"{ts()}  another osm-roads refresh is already running",
                flush=True,
            )
            raise SystemExit(2)
    parser = argparse.ArgumentParser()
    parser.add_argument("--states", "--state", default="PA")
    parser.add_argument(
        "--all",
        action="store_true",
        help="refresh every state recorded in road_db_meta",
    )
    parser.add_argument("--download-only", action="store_true")
    parser.add_argument("--load-only", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--init", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--force-download", action="store_true")
    args = parser.parse_args()
    if args.download_only and args.load_only:
        raise SystemExit("--download-only and --load-only are mutually exclusive")
    if args.init and not args.dry_run:
        init_db()

    if args.all:
        with connect() as con:
            codes = loaded_states(con)
    else:
        codes = [
            x.strip().upper() for x in args.states.split(",") if x.strip()
        ]
        codes = list(dict.fromkeys(codes))
        if not codes:
            raise SystemExit("no states selected")
    bad = [c for c in codes if c not in STATES]
    if bad:
        raise SystemExit(f"unknown state(s): {', '.join(bad)}")
    if args.dry_run:
        for code in codes:
            print(f"{code}: {pbf_path(code)} exists={pbf_path(code).is_file()}")
        return 0

    loaded_paths = []
    with connect() as con:
        con.execute("SELECT pg_advisory_xact_lock(hashtext('osm_roads_load'))")
        apply_schema(con)
        if args.load_only:
            for code in codes:
                path = pbf_path(code)
                if not path.is_file():
                    raise FileNotFoundError(f"missing {path} for --load-only")
                digest = md5_file(path)
                load_state(code, con, force=args.force, source_md5=digest)
                loaded_paths.append(path)
            con.execute("ANALYZE road_segments")
        else:
            for code in codes:
                path = pbf_path(code)
                url = pbf_url(code)
                remote = remote_md5(url)
                stored = stored_md5(con, code)
                if (
                    not args.force
                    and not args.force_download
                    and not args.download_only
                    and remote
                    and stored == remote
                ):
                    print(
                        f"{ts()}  {code}: source hash unchanged; skipping",
                        flush=True,
                    )
                    if path.is_file():
                        path.unlink(missing_ok=True)
                        print(f"{ts()}  {code}: removed unattached PBF", flush=True)
                    continue
                digest = download(code, force=args.force_download)
                if args.download_only:
                    print(
                        f"{ts()}  {code}: downloaded; kept for --load-only",
                        flush=True,
                    )
                    continue
                load_state(code, con, force=args.force, source_md5=digest)
                loaded_paths.append(path)
            if not args.download_only:
                con.execute("ANALYZE road_segments")

    for path in loaded_paths:
        path.unlink(missing_ok=True)
        print(f"{ts()}  deleted loaded PBF: {path}", flush=True)
    print("done")


if __name__ == "__main__":
    main()
