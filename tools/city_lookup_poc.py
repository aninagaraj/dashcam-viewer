#!/usr/bin/env python3
"""Match dashcam sidecar GPS comments to the nearest SimpleMaps city."""

from __future__ import annotations

import argparse
import bisect
import csv
import html
import math
import re
from collections import namedtuple
from pathlib import Path

EARTH_RADIUS_KM = 6371.0088
DEFAULT_VIDEO_DIR = Path.cwd()
DEFAULT_CITIES = (
    Path(__file__).resolve().parents[1]
    / "data"
    / "simplemaps_uscities_basicv1"
    / "uscities.csv"
)
DEFAULT_OUTPUT = Path("dashcam_city_lookup_poc.html")
STATE_ABBR = {
    "Alabama": "AL", "Alaska": "AK", "Arizona": "AZ", "Arkansas": "AR",
    "California": "CA", "Colorado": "CO", "Connecticut": "CT", "Delaware": "DE",
    "District of Columbia": "DC", "Florida": "FL", "Georgia": "GA", "Hawaii": "HI",
    "Idaho": "ID", "Illinois": "IL", "Indiana": "IN", "Iowa": "IA",
    "Kansas": "KS", "Kentucky": "KY", "Louisiana": "LA", "Maine": "ME",
    "Maryland": "MD", "Massachusetts": "MA", "Michigan": "MI", "Minnesota": "MN",
    "Mississippi": "MS", "Missouri": "MO", "Montana": "MT", "Nebraska": "NE",
    "Nevada": "NV", "New Hampshire": "NH", "New Jersey": "NJ", "New Mexico": "NM",
    "New York": "NY", "North Carolina": "NC", "North Dakota": "ND", "Ohio": "OH",
    "Oklahoma": "OK", "Oregon": "OR", "Pennsylvania": "PA", "Rhode Island": "RI",
    "South Carolina": "SC", "South Dakota": "SD", "Tennessee": "TN", "Texas": "TX",
    "Utah": "UT", "Vermont": "VT", "Virginia": "VA", "Washington": "WA",
    "West Virginia": "WV", "Wisconsin": "WI", "Wyoming": "WY",
}
COORD_RE = re.compile(r"lat=(-?\d+(?:\.\d+)?),lon=(-?\d+(?:\.\d+)?)")

City = namedtuple(
    "City",
    "city state_id state_name county_name population incorporated lat lon "
    "radlat radlon coslat",
)


def parse_ass_time(value: str) -> float:
    hours, minutes, seconds = value.split(":")
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def clean_ass_text(value: str) -> str:
    value = re.sub(r"\{[^}]*\}", "", value)
    return value.replace("\\N", "\n").replace("\\n", "\n")


def parse_sidecar(path: Path):
    dialogues: list[tuple[float, str]] = []
    comments: list[tuple[float, float, float]] = []
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if raw.startswith("Dialogue:"):
            parts = raw.split(",", 9)
            if len(parts) < 10:
                continue
            try:
                start = parse_ass_time(parts[1])
            except ValueError:
                continue
            dialogues.append((start, clean_ass_text(parts[9]).strip()))
        elif raw.startswith("Comment:"):
            parts = raw.split(",", 9)
            if len(parts) < 10:
                continue
            match = COORD_RE.search(parts[9])
            if not match:
                continue
            try:
                start = parse_ass_time(parts[1])
            except ValueError:
                continue
            comments.append((start, float(match.group(1)), float(match.group(2))))
    dialogues.sort(key=lambda item: item[0])
    comments.sort(key=lambda item: item[0])
    return dialogues, comments


def annotation_at(dialogues, t):
    if not dialogues:
        return ""
    starts = [item[0] for item in dialogues]
    index = bisect.bisect_right(starts, t) - 1
    return dialogues[index][1] if index >= 0 else ""


def sidecar_fields(text):
    lines = [line.strip() for line in text.splitlines()]
    while lines and not lines[-1]:
        lines.pop()
    city = ""
    county = ""
    state = ""
    road = ""
    if len(lines) >= 3:
        city = lines[0]
        county = lines[1]
        state = lines[2]
        road = lines[3] if len(lines) > 3 else ""
    elif lines:
        county = lines[0]
        if "," in county:
            county, state = [part.strip() for part in county.rsplit(",", 1)]
        road = lines[1] if len(lines) > 1 else ""
    road = re.sub(
        r"\s+\((?:N|NNE|NE|ENE|E|ESE|SE|SSE|S|SSW|SW|WSW|W|WNW|NW|NNW)\)\s*$",
        "",
        road,
        flags=re.IGNORECASE,
    )
    return city, county, state, road


def load_cities(path: Path):
    cities = []
    with path.open(newline="", encoding="utf-8-sig") as fh:
        for row in csv.DictReader(fh):
            try:
                lat = float(row["lat"])
                lon = float(row["lng"])
            except (KeyError, TypeError, ValueError):
                continue
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                continue
            radlat = math.radians(lat)
            cities.append(
                City(
                    row.get("city", ""),
                    row.get("state_id", ""),
                    row.get("state_name", ""),
                    row.get("county_name", ""),
                    int(float(row.get("population") or 0)),
                    row.get("incorporated", ""),
                    lat,
                    lon,
                    radlat,
                    math.radians(lon),
                    math.cos(radlat),
                )
            )
    return cities


def haversine_km(lat, lon, city: City):
    dlat = city.radlat - math.radians(lat)
    dlon = city.radlon - math.radians(lon)
    a = (
        math.sin(dlat / 2) ** 2
        + math.cos(math.radians(lat)) * city.coslat * math.sin(dlon / 2) ** 2
    )
    return 2 * EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(a)))


class CityIndex:
    def __init__(self, cities, cell_degrees=0.1):
        self.cities = cities
        self.cell = cell_degrees
        self.buckets = {}
        self.by_state = {}
        self.state_indexes = {}
        for city in cities:
            key = (math.floor(city.lat / self.cell), math.floor(city.lon / self.cell))
            self.buckets.setdefault(key, []).append(city)
            self.by_state.setdefault(city.state_id, []).append(city)
        self.cache = {}

    def nearest(self, lat, lon, state_id=None):
        if state_id is not None:
            state_index = self.state_indexes.get(state_id)
            if state_index is None:
                cities = self.by_state.get(state_id)
                if not cities:
                    return None, None
                state_index = CityIndex(cities, self.cell)
                self.state_indexes[state_id] = state_index
            return state_index.nearest(lat, lon)
        key = (round(lat, 5), round(lon, 5))
        if key in self.cache:
            return self.cache[key]
        lat_cell = math.floor(lat / self.cell)
        lon_cell = math.floor(lon / self.cell)
        best_city = None
        best_distance = math.inf
        for ring in range(40):
            candidates = []
            for dx in range(-ring, ring + 1):
                for dy in range(-ring, ring + 1):
                    if max(abs(dx), abs(dy)) != ring:
                        continue
                    candidates.extend(
                        self.buckets.get((lat_cell + dx, lon_cell + dy), ())
                    )
            for city in candidates:
                distance = haversine_km(lat, lon, city)
                if distance < best_distance:
                    best_city = city
                    best_distance = distance
            if best_city is not None:
                lower_deg = ring * self.cell
                lower_km = (
                    lower_deg
                    * 111.32
                    * math.cos(math.radians(min(89.0, abs(lat) + lower_deg)))
                )
                if best_distance <= lower_km:
                    break
        result = (best_city, best_distance) if best_city is not None else (None, None)
        self.cache[key] = result
        return result


def build_rows(video_dir: Path, index: CityIndex):
    rows = []
    clips = []
    for sidecar in sorted(video_dir.glob("*.ass")):
        dialogues, comments = parse_sidecar(sidecar)
        clips.append((sidecar.name, len(comments)))
        for time, lat, lon in comments:
            sidecar_city, county, state, road = sidecar_fields(
                annotation_at(dialogues, time)
            )
            state_id = STATE_ABBR.get(state, "")
            if state_id and state_id in index.by_state:
                city, distance = index.nearest(lat, lon, state_id)
            else:
                city, distance = None, None
            rows.append(
                {
                    "clip": sidecar.name,
                    "time": time,
                    "lat": lat,
                    "lon": lon,
                    "city": city,
                    "distance": distance,
                    "sidecar_city": sidecar_city,
                    "county": county,
                    "state": state,
                    "state_id": state_id,
                    "road": road,
                    "unmatched": city is None,
                }
            )
    return rows, clips


def city_key(row):
    city = row["city"]
    return (city.city, city.state_id) if city else ("", "")


def transitions(rows):
    segments = []
    for row in rows:
        key = city_key(row)
        if (
            segments
            and segments[-1]["clip"] == row["clip"]
            and segments[-1]["key"] == key
        ):
            segment = segments[-1]
            segment["end"] = row["time"]
            segment["count"] += 1
            if row["distance"] is not None:
                if segment["distance"] is None:
                    segment["distance"] = row["distance"]
                else:
                    segment["distance"] = max(segment["distance"], row["distance"])
            continue
        segments.append(
            {
                "clip": row["clip"],
                "key": key,
                "city": row["city"],
                "start": row["time"],
                "end": row["time"],
                "count": 1,
                "distance": row["distance"],
            }
        )
    return segments


def format_time(seconds):
    hours, remainder = divmod(int(seconds), 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}"


def esc(value):
    return html.escape(str(value), quote=True)


def format_distance(value):
    return f"{value:.2f}" if value is not None else "—"


def build_html(rows, clips, cities_count):
    segments = transitions(rows)
    distances = [row["distance"] for row in rows if row["distance"] is not None]
    unique_cities = len({city_key(row) for row in rows if row["city"]})
    unmatched = sum(1 for row in rows if row["unmatched"])
    constrained = len(rows) - unmatched
    mismatches = sum(
        1
        for row in rows
        if row["city"] and row["city"].state_id != row["state_id"]
    )
    max_distance = max(distances, default=0.0)
    within = {
        limit: sum(1 for value in distances if value <= limit)
        for limit in (1, 5, 10, 25)
    }
    rows_html = []
    for row in rows:
        city = row["city"]
        distance = row["distance"]
        mismatch = city and city.state_id != row["state_id"]
        flag = "unmatched" if row["unmatched"] else ("state mismatch" if mismatch else "")
        rows_html.append(
            "<tr>"
            f"<td>{esc(row['clip'])}</td>"
            f"<td>{esc(format_time(row['time']))}</td>"
            f"<td>{row['lat']:.6f}, {row['lon']:.6f}</td>"
            f"<td>{esc(city.city) if city else ''}</td>"
            f"<td>{esc(city.state_id) if city else ''}</td>"
            f"<td>{esc(city.county_name) if city else ''}</td>"
            f"<td>{format_distance(distance)}</td>"
            f"<td>{esc(row['sidecar_city'])}</td>"
            f"<td>{esc(row['county'])}</td>"
            f"<td>{esc(row['state'])}</td>"
            f"<td>{esc(row['road'])}</td>"
            f"<td>{flag}</td>"
            "</tr>"
        )
    segment_html = []
    for segment in segments:
        city = segment["city"]
        segment_html.append(
            "<tr>"
            f"<td>{esc(segment['clip'])}</td>"
            f"<td>{esc(format_time(segment['start']))}–{esc(format_time(segment['end']))}</td>"
            f"<td>{esc(city.city) if city else ''}</td>"
            f"<td>{esc(city.state_id) if city else ''}</td>"
            f"<td>{esc(city.county_name) if city else ''}</td>"
            f"<td>{format_distance(segment['distance'])}</td>"
            f"<td>{segment['count']}</td>"
            "</tr>"
        )
    clip_html = "".join(
        f"<tr><td>{esc(name)}</td><td>{count}</td></tr>" for name, count in clips
    )
    kpis = [
        ("Clips", len(clips)),
        ("GPS points", len(rows)),
        ("Cities indexed", cities_count),
        ("Unique nearest cities", unique_cities),
        ("State-constrained matches", constrained),
        ("Unmatched points", unmatched),
        ("Within 1 km", within[1]),
        ("Within 5 km", within[5]),
        ("Within 10 km", within[10]),
        ("Within 25 km", within[25]),
        ("Max distance", f"{max_distance:.2f} km"),
        ("State mismatches", mismatches),
    ]
    kpi_html = "".join(
        f'<div class="kpi"><span>{esc(label)}</span><strong>{esc(value)}</strong></div>'
        for label, value in kpis
    )
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<title>Dashcam City Lookup POC</title>
<style>
:root {{ color-scheme: dark; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; }}
body {{ margin: 0; padding: 24px; background: #0c141d; color: #e6edf5; }}
h1, h2 {{ margin: 0 0 12px; }}
.kpis {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 10px; margin: 18px 0; }}
.kpi {{ padding: 12px; border: 1px solid #25384a; border-radius: 10px; background: #111e2a; }}
.kpi span {{ display: block; color: #8ca3b8; font-size: 11px; text-transform: uppercase; letter-spacing: .06em; }}
.kpi strong {{ display: block; margin-top: 6px; font-size: 20px; }}
table {{ width: 100%; border-collapse: collapse; margin: 10px 0 28px; font-size: 12px; }}
th, td {{ padding: 7px 8px; border-bottom: 1px solid #1c2c3b; text-align: left; vertical-align: top; }}
th {{ position: sticky; top: 0; background: #132231; color: #a9c0d5; }}
tr:hover td {{ background: #10202d; }}
details {{ margin-top: 16px; }}
summary {{ cursor: pointer; color: #8fc8ff; font-weight: 600; }}
.muted {{ color: #8ca3b8; }}
</style></head><body>
<h1>Dashcam City Lookup POC</h1>
<p class="muted">Nearest SimpleMaps city for GPS comments in source sidecars. Candidates are constrained to the sidecar state; unmatched points have no city.</p>
<div class="kpis">{kpi_html}</div>
<h2>City transitions</h2>
<table><thead><tr><th>Clip</th><th>Time</th><th>City</th><th>State</th><th>County</th><th>Max km</th><th>Points</th></tr></thead><tbody>{''.join(segment_html)}</tbody></table>
<h2>Per-clip GPS comments</h2>
<table><thead><tr><th>Clip</th><th>Points</th></tr></thead><tbody>{clip_html}</tbody></table>
<details><summary>All GPS points ({len(rows)})</summary>
<table><thead><tr><th>Clip</th><th>Time</th><th>GPS</th><th>City</th><th>State</th><th>County</th><th>km</th><th>Sidecar city</th><th>Sidecar county</th><th>Sidecar state</th><th>Road</th><th>Flag</th></tr></thead><tbody>{''.join(rows_html)}</tbody></table>
</details>
</body></html>"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--video-dir",
        type=Path,
        default=DEFAULT_VIDEO_DIR,
        help="directory containing REC clips and .ass sidecars (default: cwd)",
    )
    parser.add_argument(
        "--cities",
        type=Path,
        default=DEFAULT_CITIES,
        help="SimpleMaps cities CSV (default: repository data path)",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help="HTML report output path (default: ./dashcam_city_lookup_poc.html)",
    )
    args = parser.parse_args()
    cities = load_cities(args.cities)
    index = CityIndex(cities)
    rows, clips = build_rows(args.video_dir, index)
    args.output.write_text(build_html(rows, clips, len(cities)), encoding="utf-8")
    print(f"cities={len(cities)} clips={len(clips)} gps={len(rows)} output={args.output}")


if __name__ == "__main__":
    main()
