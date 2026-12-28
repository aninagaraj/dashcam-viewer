#!/usr/bin/env python3
"""Extract trip videos from a dashcam repo and concatenate each trip into one file.

Usage:
    python3 extract_trips.py -t 1,4,7 -r /path/to/clips -o ~/tmp/concat [-c ~/tmp/trips.csv] [-f] [-n]
    python3 extract_trips.py -t 19-23 -r /path/to/clips -o ~/tmp/concat [-c ~/tmp/trips.csv] [-f] [-n]
    python3 extract_trips.py -t 19-23 -r /path/to/clips -o ~/tmp/concat -m [--output-name NAME]

    -t/--trips   : comma-separated trip numbers or inclusive ranges,
                   e.g. "1,4,7" or "19-23"
    -r/--repo    : dir containing RECYYYYMMDD-HHMMSS-N.mp4 files
    -o/--outdir  : where trip_N.mkv files are written
    -c/--csv     : trip details CSV (default: ~/tmp/trips.csv)
    -f/--force   : overwrite existing output files
    -l/--loglevel: ffmpeg log level (default: info)
    -n/--dry-run : list matched files per trip without running ffmpeg
    -m/--merge   : concatenate all selected trips into one file
    --output-name: requires -m/--merge; filename inside --outdir, not a path
                   (default: trips_<spec>.mkv)
    --separate-sidecar: write the ASS beside the output instead of embedding it
    ASS sidecars named <video-stem>.ass are embedded as a subtitle stream by
    default (language=eng). Missing sidecars create a gap and print a warning.
"""

import argparse
import bisect
import csv
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

DEFAULT_TRIPS_CSV = Path.home() / "tmp" / "trips.csv"
DEFAULT_FFMPEG = "/opt/homebrew/opt/ffmpeg-full/bin/ffmpeg"
DEFAULT_FFPROBE = "/opt/homebrew/opt/ffmpeg-full/bin/ffprobe"
FFMPEG_TIMEOUT = 3600
MAX_TRIP_RANGE = 10000
REC_RE = re.compile(r"^REC\d{8}-\d{6}-\d{1,4}\.mp4$")


def find_ffmpeg():
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    if Path(DEFAULT_FFMPEG).is_file():
        return DEFAULT_FFMPEG
    return None


def find_ffprobe(ffmpeg=None):
    exe = shutil.which("ffprobe")
    if exe:
        return exe
    if ffmpeg:
        sibling = Path(ffmpeg).with_name("ffprobe")
        if sibling.is_file():
            return str(sibling)
    if Path(DEFAULT_FFPROBE).is_file():
        return DEFAULT_FFPROBE
    return None


def load_trips(csv_path):
    trips = {}
    with csv_path.open(newline="", encoding="utf-8-sig") as f:
        for lineno, row in enumerate(csv.DictReader(f), start=2):
            try:
                trips[int(row["trip"])] = row
            except (KeyError, ValueError) as e:
                raise ValueError(f"bad trip row at line {lineno}: {e}") from e
    return trips


def build_index(repo_path):
    names = []
    path_by_name = {}
    for f in sorted(repo_path.rglob("*.mp4")):
        if not f.is_file() or not REC_RE.fullmatch(f.name):
            continue
        if f.name in path_by_name:
            raise ValueError(
                f"duplicate clip basename {f.name}: {path_by_name[f.name]} and {f}"
            )
        names.append(f.name)
        path_by_name[f.name] = f
    names.sort()
    return names, path_by_name


def build_sidecar_index(path_by_name):
    by_parent = {}
    for name, path in path_by_name.items():
        by_parent.setdefault(path.parent, set()).add(name)
    sidecars = {}
    for parent, names in by_parent.items():
        video_names = set(names)
        video_stems = {name[:-4]: name for name in names}
        for f in parent.iterdir():
            if not f.is_file() or not f.name.endswith(".ass"):
                continue
            marker = ".mp4."
            index = f.name.find(marker)
            if index >= 0:
                video_name = f.name[: index + 4]
                suffix = f.name[index + 4 :]
                if video_name in video_names and suffix.startswith("."):
                    sidecars.setdefault(video_name, {})[suffix] = f
                continue
            video_name = video_stems.get(f.name[:-4])
            if video_name is not None:
                sidecars.setdefault(video_name, {})[".ass"] = f
    return sidecars


def select_files(names, path_by_name, first_name, last_name):
    lo = bisect.bisect_left(names, first_name)
    hi = bisect.bisect_right(names, last_name)
    return [(n, path_by_name[n]) for n in names[lo:hi]]


def sidecar_suffixes(files, sidecars):
    suffixes = set()
    for name, _ in files:
        suffixes.update(sidecars.get(name, {}))
    return sorted(suffixes)


def sidecar_output_path(out_path, suffix):
    return out_path.with_name(out_path.stem + suffix)


def sidecar_outputs(out_path, suffixes):
    return [sidecar_output_path(out_path, suffix) for suffix in suffixes]


def is_ass_event(line):
    return line.startswith(("Dialogue:", "Comment:"))


def split_lf_lines(text):
    parts = text.split("\n")
    lines = []
    for index, part in enumerate(parts):
        if index < len(parts) - 1:
            lines.append(part + "\n")
        elif part:
            lines.append(part)
    return lines


def round_centiseconds(value):
    return math.floor(value * 100 + 0.5)


def parse_ass_time(value):
    hours, minutes, seconds = value.split(":")
    h = int(hours)
    m = int(minutes)
    s = float(seconds)
    if h < 0 or not 0 <= m < 60 or not 0 <= s < 60:
        raise ValueError(f"invalid ASS time: {value}")
    return h * 360000 + m * 6000 + math.floor(s * 100 + 0.5)


def format_ass_time(centiseconds):
    hours, remainder = divmod(centiseconds, 360000)
    minutes, remainder = divmod(remainder, 6000)
    seconds, fraction = divmod(remainder, 100)
    return f"{hours}:{minutes:02d}:{seconds:02d}.{fraction:02d}"


def shift_ass_event(line, offset_cs, limit_cs=None):
    prefix_end = line.index(":") + 1
    prefix = line[:prefix_end]
    rest = line[prefix_end:]
    comma1 = rest.index(",")
    comma2 = rest.index(",", comma1 + 1)
    comma3 = rest.index(",", comma2 + 1)
    start = parse_ass_time(rest[comma1 + 1 : comma2]) + offset_cs
    end = parse_ass_time(rest[comma2 + 1 : comma3]) + offset_cs
    if limit_cs is not None:
        if start >= limit_cs:
            return None
        end = min(end, limit_cs)
    if end <= start:
        return None
    return (
        prefix
        + rest[: comma1 + 1]
        + format_ass_time(start)
        + ","
        + format_ass_time(end)
        + rest[comma3:]
    )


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
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=True)
    raw = result.stdout.strip()
    try:
        duration = float(raw)
    except ValueError:
        duration = 0.0
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError(f"invalid video duration for {path}: {raw}")
    return duration


def merge_sidecars(files, sidecars, suffix, ffprobe, durations=None):
    header = None
    chunks = []
    offset_cs = 0
    durations = durations if durations is not None else {}
    for name, path in files:
        duration = durations.get(name)
        if duration is None:
            duration = probe_duration(path, ffprobe)
            durations[name] = duration
        sidecar = sidecars.get(name, {}).get(suffix)
        if sidecar and sidecar.stat().st_size > 0:
            text = sidecar.read_text(encoding="utf-8", errors="surrogateescape")
            lines = split_lf_lines(text)
            segment_header = "".join(line for line in lines if not is_ass_event(line))
            if not segment_header:
                sidecar = None
            elif header is None:
                header = segment_header
                chunks.append(header)
            elif segment_header != header:
                raise ValueError(f"incompatible ASS header in {sidecar.name}")
        if not sidecar:
            print(
                f"sidecar: WARN - missing {suffix} for {name}; gap inserted",
                file=sys.stderr,
            )
        else:
            limit_cs = offset_cs + round_centiseconds(duration)
            shifted = (
                shift_ass_event(line, offset_cs, limit_cs)
                for line in lines
                if is_ass_event(line)
            )
            chunks.extend(line for line in shifted if line is not None)
        offset_cs += round_centiseconds(duration)
    return "".join(chunks) if header is not None else None


def build_sidecar_outputs(files, sidecars, suffixes, out_path, ffprobe, durations=None):
    outputs = []
    if not suffixes:
        return outputs
    if not ffprobe:
        raise RuntimeError("ffprobe not found but ASS sidecars are present")
    for suffix in suffixes:
        content = merge_sidecars(files, sidecars, suffix, ffprobe, durations)
        if content is not None:
            outputs.append((sidecar_output_path(out_path, suffix), content))
    return outputs


def write_sidecar(path, content):
    fd, tmp_name = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.tmp-", text=True
    )
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", errors="surrogateescape") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        mask = os.umask(0)
        os.umask(mask)
        os.chmod(tmp, 0o666 & ~mask)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def print_sidecar_plan(files, sidecars, out_path, separate=True):
    suffixes = sidecar_suffixes(files, sidecars)
    for suffix in suffixes:
        if separate:
            target = sidecar_output_path(out_path, suffix)
            print(f"  sidecar: {suffix} -> {target}")
        else:
            print(f"  sidecar: {suffix} -> embedded (language=eng)")
        for name, _ in files:
            if suffix not in sidecars.get(name, {}):
                print(
                    f"sidecar: WARN - missing {suffix} for {name}; gap inserted",
                    file=sys.stderr,
                )
    return suffixes


def ensure_no_conflict(files, sidecars, out_path, sidecar_paths):
    inputs = {path.resolve() for _, path in files}
    for name, _ in files:
        for sidecar in sidecars.get(name, {}).values():
            inputs.add(sidecar.resolve())
    for path in [out_path, *sidecar_paths]:
        if path.resolve() in inputs:
            raise ValueError(f"output path conflicts with an input: {path}")


def sidecars_ready(sidecar_paths):
    return all(path.is_file() for path in sidecar_paths)


def write_sidecar_outputs(outputs):
    for path, content in outputs:
        write_sidecar(path, content)


def escape_concat_path(path):
    return str(path).replace("'", "'\\''")


def parse_trip_spec(spec):
    requested = []
    for raw in str(spec or "").split(","):
        item = raw.strip()
        if not item:
            continue
        match = re.fullmatch(r"(\d+)\s*-\s*(\d+)", item)
        if match:
            start, end = (int(part) for part in match.groups())
            if start < 1 or end < 1:
                raise ValueError("trip numbers must be positive")
            if start > end:
                raise ValueError(f"invalid range {item}: start must not exceed end")
            count = end - start + 1
            if len(requested) + count > MAX_TRIP_RANGE:
                raise ValueError(f"trip range exceeds {MAX_TRIP_RANGE} entries")
            requested.extend(range(start, end + 1))
            continue
        try:
            number = int(item)
        except ValueError as e:
            raise ValueError(
                f"trip numbers must be integers or ranges (e.g. 1,4,7 or 19-23): {item}"
            ) from e
        if number < 1:
            raise ValueError("trip numbers must be positive")
        if len(requested) + 1 > MAX_TRIP_RANGE:
            raise ValueError(f"trip range exceeds {MAX_TRIP_RANGE} entries")
        requested.append(number)
    if not requested:
        raise ValueError("no trip numbers given")
    return list(dict.fromkeys(requested))


def merge_output_name(spec):
    normalized = re.sub(r"\s+", "", str(spec or ""))
    normalized = normalized.replace(",", "_")
    normalized = re.sub(r"[^0-9A-Za-z._-]+", "_", normalized).strip("_")
    return f"trips_{normalized or 'merged'}.mkv"


DASHCAM_MANIFEST_SUFFIX = ".dashcam.json"


def manifest_path(out_path):
    return out_path.with_name(out_path.name + DASHCAM_MANIFEST_SUFFIX)


def manifest_payload(out_path, trips, files):
    return {
        "version": 1,
        "video": out_path.name,
        "trips": list(trips),
        "sources": [
            {"name": name, "path": str(path.resolve())} for name, path in files
        ],
    }


def write_manifest(out_path, trips, files):
    payload = manifest_payload(out_path, trips, files)
    fd, temp_name = tempfile.mkstemp(
        dir=out_path.parent,
        prefix=f".{out_path.name}.dashcam-",
        suffix=".tmp",
    )
    temp_path = Path(temp_name)
    try:
        os.fchmod(fd, 0o644)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(temp_path, manifest_path(out_path))
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise


def manifest_matches(out_path, trips, files):
    try:
        payload = json.loads(manifest_path(out_path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    return payload == manifest_payload(out_path, trips, files)


def write_manifest_safe(out_path, trips, files):
    try:
        write_manifest(out_path, trips, files)
    except OSError as exc:
        print(
            f"warning: could not write manifest for {out_path}: {exc}",
            file=sys.stderr,
        )


def write_manifest_current(out_path, trips, files):
    if manifest_path(out_path).exists() and not manifest_matches(
        out_path, trips, files
    ):
        print(
            f"error: manifest for {out_path} does not match this selection; "
            "use -f to rebuild the output",
            file=sys.stderr,
        )
        return False
    write_manifest_safe(out_path, trips, files)
    return True


def resolve_trip(trip, trips, trips_csv, names, path_by_name):
    if trip not in trips:
        raise ValueError(f"not found in {trips_csv}")
    row = trips[trip]
    try:
        first_name = row["first_vid_fname"]
        last_name = row["last_vid_fname"]
        expected = int(row["num_vids"])
        for name in (first_name, last_name):
            if not REC_RE.fullmatch(name):
                raise ValueError(f"unparseable filename: {name}")
    except (KeyError, ValueError) as e:
        raise ValueError(str(e)) from e
    if first_name > last_name:
        raise ValueError(
            f"first/last filenames out of order ({first_name} > {last_name})"
        )
    files = select_files(names, path_by_name, first_name, last_name)
    if len(files) != expected:
        raise ValueError(
            f"expected {expected} files, found {len(files)} "
            f"({first_name} .. {last_name})"
        )
    if not files:
        raise ValueError(f"no files matched ({first_name} .. {last_name})")
    if files[0][0] != first_name or files[-1][0] != last_name:
        raise ValueError(
            "selected files do not match endpoints "
            f"(found {files[0][0]} .. {files[-1][0]})"
        )
    return first_name, last_name, files


def concat_trip(
    files, out_path, loglevel, ffmpeg, ffprobe, sidecar_content=None, durations=None
):
    suffix = out_path.suffix or ".mkv"
    fd, temp_name = tempfile.mkstemp(
        dir=out_path.parent, prefix=f".{out_path.name}.tmp-", suffix=suffix
    )
    os.close(fd)
    temp_path = Path(temp_name)
    sidecar_path = None
    if sidecar_content is not None:
        fd, sidecar_name = tempfile.mkstemp(
            dir=out_path.parent,
            prefix=f".{out_path.name}.ass-",
            suffix=".ass",
            text=True,
        )
        with os.fdopen(fd, "w", encoding="utf-8", errors="surrogateescape") as fh:
            fh.write(sidecar_content)
        sidecar_path = Path(sidecar_name)
    if not ffprobe:
        raise RuntimeError("ffprobe is required to determine video durations")
    durations = durations if durations is not None else {}
    with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as tmp:
        for name, path in files:
            duration = durations.get(name)
            if duration is None:
                duration = probe_duration(path, ffprobe)
                durations[name] = duration
            tmp.write(f"file '{escape_concat_path(path)}'\n")
            tmp.write(f"duration {duration:.6f}\n")
        list_path = Path(tmp.name)
    try:
        cmd = [
            ffmpeg,
            "-nostdin",
            "-v",
            loglevel,
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(list_path),
        ]
        if sidecar_path is not None:
            cmd.extend(
                [
                    "-i",
                    str(sidecar_path),
                    "-map",
                    "0:v:0",
                    "-map",
                    "0:a?",
                    "-map",
                    "1:s:0",
                    "-c",
                    "copy",
                    "-c:s",
                    "ass",
                    "-metadata:s:s:0",
                    "language=eng",
                ]
            )
        else:
            cmd.extend(["-map", "0:v:0", "-map", "0:a?", "-c", "copy"])
        cmd.append(str(temp_path))
        subprocess.run(cmd, check=True, timeout=FFMPEG_TIMEOUT)
        if temp_path.stat().st_size == 0:
            raise OSError("ffmpeg produced an empty output")
        with temp_path.open("rb+") as fh:
            os.fsync(fh.fileno())
        mask = os.umask(0)
        os.umask(mask)
        os.chmod(temp_path, 0o666 & ~mask)
        os.replace(temp_path, out_path)
    finally:
        list_path.unlink(missing_ok=True)
        temp_path.unlink(missing_ok=True)
        if sidecar_path is not None:
            sidecar_path.unlink(missing_ok=True)


def parse_args(argv):
    parser = argparse.ArgumentParser(
        description="Extract trip videos from a dashcam repo and concatenate each trip into one file.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "examples:\n"
            "  extract_trips.py -t 19-23 -r /repo -o out -m\n"
            "  extract_trips.py -t 19-23 -r /repo -o out -m --output-name sunday-drive.mkv\n"
            "\n"
            "--output-name requires --merge and takes a filename only, not a path.\n"
            "  invalid: --output-name nested/file.mkv\n"
            "  invalid: --output-name file.mkv without -m\n"
        ),
    )
    parser.add_argument(
        "-t",
        "--trips",
        required=True,
        help="comma-separated trip numbers or inclusive ranges, e.g. '1,4,7' or '19-23'",
    )
    parser.add_argument(
        "-r",
        "--repo",
        required=True,
        help="dir containing RECYYYYMMDD-HHMMSS-N.mp4 files",
    )
    parser.add_argument(
        "-o",
        "--outdir",
        required=True,
        help="where trip_N.mkv files are written",
    )
    parser.add_argument(
        "-c",
        "--csv",
        default=str(DEFAULT_TRIPS_CSV),
        help="trip details CSV (default: %(default)s)",
    )
    parser.add_argument(
        "-f",
        "--force",
        action="store_true",
        help="overwrite existing output files",
    )
    parser.add_argument(
        "-m",
        "--merge",
        action="store_true",
        help="concatenate all selected trips into one output file",
    )
    parser.add_argument(
        "--output-name",
        help=(
            "merged output filename; requires --merge and must be a filename, "
            "not a path (default: trips_<spec>.mkv)"
        ),
    )
    parser.add_argument(
        "--separate-sidecar",
        action="store_true",
        help="write the merged ASS beside the output instead of embedding it",
    )
    parser.add_argument(
        "-l",
        "--loglevel",
        default="info",
        choices=[
            "quiet",
            "panic",
            "fatal",
            "error",
            "warning",
            "info",
            "verbose",
            "debug",
            "trace",
        ],
        help="ffmpeg log level (default: %(default)s)",
    )
    parser.add_argument(
        "-n",
        "--dry-run",
        action="store_true",
        help="resolve and list files per trip without running ffmpeg",
    )
    return parser.parse_args(argv[1:])


def main(argv):
    args = parse_args(argv)
    trips_csv = Path(args.csv).expanduser()
    repo_path = Path(args.repo).expanduser().resolve()
    output_dir = Path(args.outdir).expanduser().resolve()

    if args.output_name and not args.merge:
        print("error: --output-name requires --merge", file=sys.stderr)
        return 1

    ffmpeg = None
    ffprobe = None
    if not args.dry_run:
        ffmpeg = find_ffmpeg()
        if not ffmpeg:
            print(
                f"error: ffmpeg not found (tried PATH and {DEFAULT_FFMPEG})",
                file=sys.stderr,
            )
            return 1
        ffprobe = find_ffprobe(ffmpeg)

    try:
        trips = load_trips(trips_csv)
    except (OSError, ValueError) as e:
        print(f"error: cannot read {trips_csv}: {e}", file=sys.stderr)
        return 1
    if not repo_path.is_dir():
        print(f"error: repo path is not a directory: {repo_path}", file=sys.stderr)
        return 1
    try:
        requested = parse_trip_spec(args.trips)
    except ValueError as e:
        print(f"error: {e} (argument: {args.trips})", file=sys.stderr)
        return 1

    try:
        names, path_by_name = build_index(repo_path)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    if not names:
        print(f"error: no REC*.mp4 files found in {repo_path}", file=sys.stderr)
        return 1
    sidecar_by_video = build_sidecar_index(path_by_name)
    durations = {}

    if args.merge:
        early_name = args.output_name or merge_output_name(args.trips)
        if (
            not early_name
            or early_name in (".", "..")
            or Path(early_name).name != early_name
        ):
            print(
                "error: --output-name must be a filename, not a path",
                file=sys.stderr,
            )
            return 1

    def ensure_dirs():
        try:
            output_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            print(
                f"error: cannot create output directory {output_dir}: {exc}",
                file=sys.stderr,
            )
            return False
        return True

    if args.merge:
        resolved = []
        for trip in requested:
            try:
                first_name, last_name, files = resolve_trip(
                    trip, trips, trips_csv, names, path_by_name
                )
            except ValueError as e:
                print(f"merge aborted: trip {trip}: {e}", file=sys.stderr)
                return 1
            resolved.append((trip, first_name, last_name, files))
        resolved.sort(key=lambda item: item[3][0][0])
        merged_trips = [item[0] for item in resolved]

        all_files = []
        seen = set()
        for _, _, _, files in resolved:
            for name, path in files:
                if name in seen:
                    continue
                seen.add(name)
                all_files.append((name, path))
        all_files.sort(key=lambda item: item[0])

        output_name = args.output_name or merge_output_name(args.trips)
        if (
            not output_name
            or output_name in (".", "..")
            or Path(output_name).name != output_name
        ):
            print(
                "error: --output-name must be a filename, not a path",
                file=sys.stderr,
            )
            return 1
        out_path = output_dir / output_name
        suffixes = sidecar_suffixes(all_files, sidecar_by_video)
        if (
            not args.separate_sidecar
            and suffixes
            and out_path.suffix.lower() != ".mkv"
        ):
            print(
                "error: embedded sidecars require an .mkv output; "
                "use --output-name NAME.mkv or --separate-sidecar",
                file=sys.stderr,
            )
            return 1
        sidecar_paths = sidecar_outputs(out_path, suffixes)

        if args.dry_run:
            print(
                f"merge: DRY-RUN - {len(resolved)} trips, "
                f"{len(all_files)} files -> {out_path}"
            )
            for trip, first_name, last_name, files in resolved:
                print(f"trip {trip}: {len(files)} files ({first_name} .. {last_name})")
                for _, path in files:
                    print(f"  {path.name}")
            print_sidecar_plan(
                all_files,
                sidecar_by_video,
                out_path,
                separate=args.separate_sidecar,
            )
            return 0
        try:
            ensure_no_conflict(all_files, sidecar_by_video, out_path, sidecar_paths)
        except ValueError as e:
            print(f"merge: ERROR - {e}", file=sys.stderr)
            return 1
        if not args.dry_run and not ensure_dirs():
            return 1
        if not args.force and out_path.is_file() and out_path.stat().st_size > 0:
            if not args.separate_sidecar or sidecars_ready(sidecar_paths):
                print(
                    f"merge: SKIP - {out_path} exists "
                    f"({out_path.stat().st_size / 1e6:.1f} MB); use -f to overwrite"
                )
                if not write_manifest_current(out_path, merged_trips, all_files):
                    return 1
                return 0
            try:
                sidecar_contents = build_sidecar_outputs(
                    all_files, sidecar_by_video, suffixes, out_path, ffprobe, durations
                )
                write_sidecar_outputs(sidecar_contents)
            except (
                OSError,
                RuntimeError,
                ValueError,
                subprocess.SubprocessError,
            ) as e:
                print(
                    f"merge: ERROR - cannot refresh sidecars: {e}",
                    file=sys.stderr,
                )
                return 1
            print(f"merge: SIDECAR - refreshed sidecars for {out_path}")
            if not write_manifest_current(out_path, merged_trips, all_files):
                return 1
            return 0
        if (
            args.separate_sidecar
            and not args.force
            and any(path.is_file() for path in sidecar_paths)
        ):
            print("merge: SKIP - sidecar output exists; use -f to overwrite")
            if not write_manifest_current(out_path, merged_trips, all_files):
                return 1
            return 0
        try:
            sidecar_contents = build_sidecar_outputs(
                all_files, sidecar_by_video, suffixes, out_path, ffprobe, durations
            )
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as e:
            print(f"merge: ERROR - cannot build sidecars: {e}", file=sys.stderr)
            return 1
        embedded_content = None
        if not args.separate_sidecar and sidecar_contents:
            embedded_content = sidecar_contents[0][1]
        try:
            concat_trip(
                all_files,
                out_path,
                args.loglevel,
                ffmpeg,
                ffprobe,
                embedded_content,
                durations,
            )
        except subprocess.CalledProcessError as e:
            print(
                f"merge: ERROR - ffmpeg failed (rc {e.returncode})",
                file=sys.stderr,
            )
            return 1
        except subprocess.TimeoutExpired:
            print(
                f"merge: ERROR - ffmpeg timed out after {FFMPEG_TIMEOUT}s",
                file=sys.stderr,
            )
            return 1
        except (OSError, RuntimeError) as e:
            print(f"merge: ERROR - ffmpeg run failed: {e}", file=sys.stderr)
            return 1
        try:
            size = out_path.stat().st_size
        except OSError as e:
            print(
                f"merge: ERROR - ffmpeg exited 0 but output missing: {e}",
                file=sys.stderr,
            )
            return 1
        if size == 0:
            print("merge: ERROR - output is empty", file=sys.stderr)
            return 1
        try:
            if args.separate_sidecar:
                for path, content in sidecar_contents:
                    write_sidecar(path, content)
            else:
                for path in sidecar_paths:
                    path.unlink(missing_ok=True)
        except OSError as e:
            print(f"merge: ERROR - sidecar handling failed: {e}", file=sys.stderr)
            return 1
        write_manifest_safe(out_path, merged_trips, all_files)
        print(
            f"merge: OK - {len(resolved)} trips, {len(all_files)} files -> "
            f"{out_path} ({size / 1e6:.1f} MB)"
        )
        return 0

    ok = True
    for trip in requested:
        try:
            first_name, last_name, files = resolve_trip(
                trip, trips, trips_csv, names, path_by_name
            )
        except ValueError as e:
            print(f"trip {trip}: ERROR - {e}; skipped", file=sys.stderr)
            ok = False
            continue

        if not args.dry_run and not ensure_dirs():
            return 1

        out_path = output_dir / f"trip_{trip}.mkv"
        suffixes = sidecar_suffixes(files, sidecar_by_video)
        sidecar_paths = sidecar_outputs(out_path, suffixes)
        if args.dry_run:
            print(
                f"trip {trip}: DRY-RUN - {len(files)} files ({first_name} .. {last_name}) -> {out_path}"
            )
            for _, path in files:
                print(f"  {path.name}")
            print_sidecar_plan(
                files,
                sidecar_by_video,
                out_path,
                separate=args.separate_sidecar,
            )
            continue
        try:
            ensure_no_conflict(files, sidecar_by_video, out_path, sidecar_paths)
        except ValueError as e:
            print(f"trip {trip}: ERROR - {e}; skipped", file=sys.stderr)
            ok = False
            continue
        if not args.force and out_path.is_file() and out_path.stat().st_size > 0:
            if not args.separate_sidecar or sidecars_ready(sidecar_paths):
                print(
                    f"trip {trip}: SKIP - {out_path} exists ({out_path.stat().st_size / 1e6:.1f} MB); use -f to overwrite"
                )
                if not write_manifest_current(out_path, [trip], files):
                    ok = False
                continue
            try:
                sidecar_contents = build_sidecar_outputs(
                    files, sidecar_by_video, suffixes, out_path, ffprobe, durations
                )
                write_sidecar_outputs(sidecar_contents)
            except (
                OSError,
                RuntimeError,
                ValueError,
                subprocess.SubprocessError,
            ) as e:
                print(
                    f"trip {trip}: ERROR - cannot refresh sidecars: {e}; skipped",
                    file=sys.stderr,
                )
                ok = False
                continue
            print(f"trip {trip}: SIDECAR - refreshed sidecars for {out_path}")
            if not write_manifest_current(out_path, [trip], files):
                ok = False
            continue
        if (
            args.separate_sidecar
            and not args.force
            and any(path.is_file() for path in sidecar_paths)
        ):
            print(f"trip {trip}: SKIP - sidecar output exists; use -f to overwrite")
            if not write_manifest_current(out_path, [trip], files):
                ok = False
            continue
        try:
            sidecar_contents = build_sidecar_outputs(
                files, sidecar_by_video, suffixes, out_path, ffprobe, durations
            )
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as e:
            print(
                f"trip {trip}: ERROR - cannot build sidecars: {e}; skipped",
                file=sys.stderr,
            )
            ok = False
            continue
        embedded_content = None
        if not args.separate_sidecar and sidecar_contents:
            embedded_content = sidecar_contents[0][1]
        try:
            concat_trip(
                files,
                out_path,
                args.loglevel,
                ffmpeg,
                ffprobe,
                embedded_content,
                durations,
            )
        except subprocess.CalledProcessError as e:
            print(
                f"trip {trip}: ERROR - ffmpeg failed (rc {e.returncode}); skipped",
                file=sys.stderr,
            )
            ok = False
            continue
        except subprocess.TimeoutExpired:
            print(
                f"trip {trip}: ERROR - ffmpeg timed out after {FFMPEG_TIMEOUT}s; skipped",
                file=sys.stderr,
            )
            ok = False
            continue
        except (OSError, RuntimeError) as e:
            print(
                f"trip {trip}: ERROR - ffmpeg run failed: {e}; skipped", file=sys.stderr
            )
            ok = False
            continue
        try:
            size = out_path.stat().st_size
        except OSError as e:
            print(
                f"trip {trip}: ERROR - ffmpeg exited 0 but output missing: {e}; skipped",
                file=sys.stderr,
            )
            ok = False
            continue
        if size == 0:
            print(f"trip {trip}: ERROR - output is empty; skipped", file=sys.stderr)
            ok = False
            continue
        try:
            if args.separate_sidecar:
                for path, content in sidecar_contents:
                    write_sidecar(path, content)
            else:
                for path in sidecar_paths:
                    path.unlink(missing_ok=True)
        except OSError as e:
            print(
                f"trip {trip}: ERROR - sidecar handling failed: {e}; skipped",
                file=sys.stderr,
            )
            ok = False
            continue
        write_manifest_safe(out_path, [trip], files)
        print(
            f"trip {trip}: OK - {len(files)} files ({first_name} .. {last_name}) -> {out_path} ({size / 1e6:.1f} MB)"
        )

    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
