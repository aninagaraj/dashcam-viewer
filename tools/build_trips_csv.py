#!/usr/bin/env python3
"""Build trips.csv from REC dashcam clip names and ffprobe durations."""

from __future__ import annotations

import argparse
import csv
import math
import os
import re
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

REC_RE = re.compile(r"^REC(\d{8})-(\d{6})-\d{1,4}\.mp4$")
CSV_COLUMNS = [
    "trip",
    "num_vids",
    "trip_dur",
    "first_vid",
    "first_vid_fname",
    "last_vid",
    "last_vid_fname",
    "dow",
    "gap_prev_trip",
]
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
DAY_NS = 86_400_000_000_000
HOUR_NS = 3_600_000_000_000
MINUTE_NS = 60_000_000_000
SECOND_NS = 1_000_000_000


@dataclass(frozen=True)
class Clip:
    path: Path
    naive_ts: datetime
    duration: float


def parse_clip_timestamp(path: Path) -> datetime:
    match = REC_RE.fullmatch(path.name)
    if not match:
        raise ValueError(f"not a REC clip: {path.name}")
    return datetime.strptime(f"{match.group(1)}{match.group(2)}", "%Y%m%d%H%M%S")


def find_rec_clips(repo: Path) -> list[Path]:
    return sorted(
        (
            path
            for path in repo.rglob("*.mp4")
            if path.is_file() and REC_RE.fullmatch(path.name)
        ),
        key=lambda path: str(path),
    )


def probe_duration(path: Path, ffprobe: str) -> float:
    result = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip() or "ffprobe failed"
        raise RuntimeError(f"ffprobe failed for {path}: {detail}")
    lines = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    if not lines:
        raise RuntimeError(f"ffprobe returned no duration for {path}")
    try:
        duration = float(lines[0])
    except ValueError as exc:
        raise RuntimeError(f"invalid duration for {path}: {lines[0]}") from exc
    if not math.isfinite(duration) or duration < 0:
        raise RuntimeError(f"invalid duration for {path}: {duration}")
    return duration


def localize_naive(naive: datetime, tz: ZoneInfo) -> datetime:
    candidates = [
        naive.replace(tzinfo=tz, fold=0),
        naive.replace(tzinfo=tz, fold=1),
    ]
    valid = [
        candidate
        for candidate in candidates
        if candidate.astimezone(timezone.utc).astimezone(tz).replace(tzinfo=None) == naive
    ]
    if not valid:
        return candidates[0].astimezone(timezone.utc).astimezone(tz)
    if valid[0].utcoffset() != valid[1].utcoffset():
        raise ValueError(
            f"ambiguous local time during DST fall-back: {naive.isoformat()} "
            f"in {tz.key}; re-record with unambiguous timestamps or handle separately"
        )
    return valid[0]


def format_timedelta(seconds: float) -> str:
    total_ns = round(float(seconds) * SECOND_NS)
    days = total_ns // DAY_NS
    remainder = total_ns - days * DAY_NS
    hours, remainder = divmod(remainder, HOUR_NS)
    minutes, remainder = divmod(remainder, MINUTE_NS)
    whole_seconds, nanoseconds = divmod(remainder, SECOND_NS)
    sign = "+" if days < 0 else ""
    return (
        f"{days} days {sign}{hours:02}:{minutes:02}:{whole_seconds:02}."
        f"{nanoseconds:09}"
    )


def collect_clips(paths: list[Path], duration_probe) -> list[Clip]:
    if not paths:
        return []
    workers = min(8, max(1, os.cpu_count() or 1))

    def load(path: Path) -> Clip:
        return Clip(
            path=path,
            naive_ts=parse_clip_timestamp(path),
            duration=duration_probe(path),
        )

    with ThreadPoolExecutor(max_workers=workers) as executor:
        return list(executor.map(load, paths))


def build_trip_rows(
    clips: list[Clip],
    tz: ZoneInfo,
    gap_seconds: float = 200.0,
) -> list[dict[str, str]]:
    if not clips:
        raise ValueError("no REC clips found")

    sorted_clips = sorted(
        clips,
        key=lambda clip: (clip.naive_ts, clip.path.name, str(clip.path)),
    )
    localized: list[tuple[Clip, datetime]] = [
        (clip, localize_naive(clip.naive_ts, tz)) for clip in sorted_clips
    ]

    trips: list[list[tuple[Clip, datetime]]] = []
    previous_start: datetime | None = None
    for item in localized:
        aware = item[1]
        if previous_start is None or (aware - previous_start).total_seconds() > gap_seconds:
            trips.append([])
        trips[-1].append(item)
        previous_start = aware

    rows: list[dict[str, str]] = []
    previous_last: datetime | None = None
    previous_last_duration = 0.0
    for trip_number, trip in enumerate(trips, start=1):
        first_clip, first_ts = trip[0]
        last_clip, last_ts = trip[-1]
        trip_duration = sum(clip.duration for clip, _ in trip)
        gap = ""
        if previous_last is not None:
            previous_end = previous_last + timedelta(seconds=previous_last_duration)
            gap = format_timedelta((first_ts - previous_end).total_seconds())
        rows.append(
            {
                "trip": str(trip_number),
                "num_vids": str(len(trip)),
                "trip_dur": format_timedelta(trip_duration),
                "first_vid": first_ts.isoformat(sep=" "),
                "first_vid_fname": first_clip.path.name,
                "last_vid": last_ts.isoformat(sep=" "),
                "last_vid_fname": last_clip.path.name,
                "dow": WEEKDAYS[first_ts.weekday()],
                "gap_prev_trip": gap,
            }
        )
        previous_last = last_ts
        previous_last_duration = last_clip.duration
    return rows


def build_trips(
    repo: Path,
    tz: ZoneInfo,
    gap_seconds: float = 200.0,
    duration_probe=None,
) -> list[dict[str, str]]:
    paths = find_rec_clips(repo)
    if not paths:
        raise ValueError(f"no RECYYYYMMDD-HHMMSS-N.mp4 clips found in {repo}")
    if duration_probe is None:
        ffprobe = shutil.which("ffprobe")
        if not ffprobe:
            raise RuntimeError("ffprobe not found on PATH")

        def duration_probe(path: Path) -> float:
            return probe_duration(path, ffprobe)

    return build_trip_rows(collect_clips(paths, duration_probe), tz, gap_seconds)


def write_trips_csv(rows: list[dict[str, str]], output: Path) -> None:
    output = output.expanduser()
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_COLUMNS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--repo",
        type=Path,
        required=True,
        help="clip directory to scan recursively",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path.home() / "tmp" / "trips.csv",
        help="CSV output path (default: ~/tmp/trips.csv)",
    )
    parser.add_argument(
        "--gap-seconds",
        type=float,
        default=200.0,
        help="gap between consecutive clip starts that starts a new trip (default: 200)",
    )
    parser.add_argument(
        "--timezone",
        default="US/Eastern",
        help="camera local timezone (default: US/Eastern)",
    )
    args = parser.parse_args(argv)

    repo = args.repo.expanduser()
    if not repo.is_dir():
        parser.error(f"clip directory not found: {repo}")
    if not math.isfinite(args.gap_seconds) or args.gap_seconds < 0:
        parser.error("--gap-seconds must be a non-negative number")
    try:
        tz = ZoneInfo(args.timezone)
    except ZoneInfoNotFoundError:
        parser.error(f"unknown timezone: {args.timezone}")

    try:
        rows = build_trips(repo, tz, args.gap_seconds)
        write_trips_csv(rows, args.output)
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    total_clips = sum(int(row["num_vids"]) for row in rows)
    print(f"wrote {len(rows)} trips ({total_clips} clips) to {args.output.expanduser()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
