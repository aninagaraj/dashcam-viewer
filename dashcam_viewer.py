#!/usr/bin/env python3
"""Side-by-side dashcam video and MapLibre route viewer."""

from __future__ import annotations

import argparse
import bisect
import datetime as dt
import hashlib
import json
import math
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from concurrent.futures import ThreadPoolExecutor, as_completed
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from tqdm import tqdm

DEFAULT_FFMPEG = "/opt/homebrew/opt/ffmpeg-full/bin/ffmpeg"
DEFAULT_FFPROBE = "/opt/homebrew/opt/ffmpeg-full/bin/ffprobe"
GPS_STREAM_CANDIDATES = (4, 5, 6)
GPS_STREAM_INDEX = GPS_STREAM_CANDIDATES[0]
VIEWER_DIR = Path(__file__).with_name("viewer")
TRACK_CACHE_VERSION = 3
TRACK_CACHE_DIR = Path(tempfile.gettempdir()) / f"dashcam-viewer-{os.getuid()}"
ALLOWED_HOSTS = {"127.0.0.1", "localhost", "::1"}
WILDCARD_HOSTS = {"0.0.0.0", "::"}
MAX_SSE_CLIENTS = 16
MAX_GPS_GAP_SECONDS = 3.0


def find_tool(name: str, fallback: str) -> str:
    found = shutil.which(name)
    if found:
        return found
    if Path(fallback).is_file():
        return fallback
    raise FileNotFoundError(f"{name} not found")


def probe_duration(ffprobe: str, path: Path) -> float:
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
            "default=nw=1:nk=1",
            str(path),
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    if result.returncode != 0:
        raise RuntimeError(f"ffprobe failed for {path.name}")
    try:
        duration = float(result.stdout.strip())
    except ValueError as exc:
        raise RuntimeError(f"invalid duration for {path.name}") from exc
    if not math.isfinite(duration) or duration <= 0:
        raise RuntimeError(f"invalid duration for {path.name}")
    return duration


def probe_packet_times(
    ffprobe: str, path: Path, stream_index: int = GPS_STREAM_INDEX
) -> list[float]:
    result = subprocess.run(
        [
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
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    if result.returncode != 0:
        raise RuntimeError(f"ffprobe packet scan failed for {path.name}")
    times: list[float] = []
    for line in result.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            times.append(float(line))
        except ValueError as exc:
            if line == "N/A":
                continue
            raise RuntimeError(f"invalid packet time for {path.name}") from exc
    return times


def read_gps_payload(
    ffmpeg: str, path: Path, stream_index: int = GPS_STREAM_INDEX
) -> bytes:
    result = subprocess.run(
        [
            ffmpeg,
            "-nostdin",
            "-v",
            "error",
            "-i",
            str(path),
            "-map",
            f"0:{stream_index}",
            "-c",
            "copy",
            "-f",
            "data",
            "-",
        ],
        check=False,
        capture_output=True,
        timeout=180,
    )
    if result.returncode != 0:
        raise RuntimeError(f"ffmpeg GPS extraction failed for {path.name}")
    return result.stdout


def dd_coord(value: float) -> float:
    degrees = int(value / 100)
    return degrees + (value - degrees * 100) / 60


def ssmd_timestamp(raw: bytes) -> str | None:
    if len(raw) < 6:
        return None
    year, month, day, hour, minute, second = raw[:6]
    if year > 99:
        return None
    try:
        dt.datetime(2000 + year, month, day, hour, minute, second)
    except ValueError:
        return None
    return f"20{year:02d}-{month:02d}-{day:02d}T{hour:02d}:{minute:02d}:{second:02d}"


def decode_records(raw: bytes, packet_times: list[float], source: str) -> list[dict]:
    if len(raw) % 32 != 0:
        raise ValueError(f"invalid GPS payload length for {source}")
    count = len(raw) // 32
    if len(packet_times) != count:
        raise ValueError(
            f"GPS packet/time mismatch for {source}: {count} records, "
            f"{len(packet_times)} timestamps"
        )
    points: list[dict] = []
    for index, packet_time in enumerate(packet_times):
        record = raw[index * 32 : (index + 1) * 32]
        lat_raw = struct.unpack_from("<d", record, 0)[0]
        lon_raw = struct.unpack_from("<d", record, 8)[0]
        if lat_raw == 4294967295.0 or lon_raw == 4294967295.0:
            continue
        if not (abs(lat_raw) < 9000 and abs(lon_raw) < 18000):
            continue
        lat = dd_coord(lat_raw)
        lon = dd_coord(lon_raw)
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            continue
        speed_kn = int.from_bytes(record[20:22], "little")
        if speed_kn == 0xFFFF:
            continue
        timestamp = ssmd_timestamp(record[22:28])
        if not timestamp:
            continue
        points.append(
            {
                "t": packet_time,
                "timestamp": timestamp,
                "lat": lat,
                "lon": lon,
                "speed_kmh": speed_kn * 1.852,
                "source": source,
            }
        )
    return points


def manifest_path_for(video: Path) -> Path:
    return video.with_name(video.name + ".dashcam.json")


def sources_from_manifest(path: Path) -> list[Path]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"cannot read manifest {path}: {exc}") from exc
    if payload.get("version") != 1:
        raise ValueError(f"unsupported manifest version in {path}")
    sources = payload.get("sources")
    if not isinstance(sources, list) or not sources:
        raise ValueError(f"manifest has no sources: {path}")
    files: list[Path] = []
    manifest_dir = path.parent
    for source in sources:
        if isinstance(source, str):
            raw = source
        elif isinstance(source, dict):
            raw = source.get("path")
        else:
            raw = None
        if not isinstance(raw, str) or not raw:
            raise ValueError(f"manifest has an invalid source entry: {path}")
        source_path = Path(raw).expanduser()
        if not source_path.is_absolute():
            source_path = (manifest_dir / source_path).resolve()
        if not source_path.is_file():
            raise ValueError(f"manifest source missing: {source_path}")
        files.append(source_path)
    return files


def track_cache_path(video: Path, manifest_path: Path, sources: list[Path]) -> Path:
    digest = hashlib.sha256()
    digest.update(f"dashcam-track-v{TRACK_CACHE_VERSION}\0".encode())
    digest.update(str(manifest_path.resolve()).encode())
    digest.update(manifest_path.read_bytes())
    digest.update(str(video.resolve()).encode())
    video_stat = video.stat()
    digest.update(f"{video_stat.st_size}:{video_stat.st_mtime_ns}".encode())
    for source in sources:
        source_resolved = source.resolve()
        stat = source_resolved.stat()
        digest.update(str(source_resolved).encode())
        digest.update(f"{stat.st_size}:{stat.st_mtime_ns}".encode())
        sidecar = source_resolved.with_suffix(".ass")
        if sidecar.is_file():
            sidecar_stat = sidecar.stat()
            digest.update(f"{sidecar_stat.st_size}:{sidecar_stat.st_mtime_ns}".encode())
        else:
            digest.update(b"no-sidecar")
    return TRACK_CACHE_DIR / f"track-{digest.hexdigest()}.json"


def prune_track_cache(max_age: float = 14 * 86400) -> None:
    cutoff = time.time() - max_age
    try:
        entries = list(TRACK_CACHE_DIR.glob("track-*.json"))
    except OSError:
        return
    for path in entries:
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink(missing_ok=True)
        except OSError:
            pass


def load_track_cache(path: Path) -> dict | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if payload.get("cache_version") != TRACK_CACHE_VERSION:
        return None
    track = payload.get("track")
    if not isinstance(track, dict):
        return None
    duration = track.get("duration")
    points = track.get("points")
    sources = track.get("sources")
    annotations = track.get("annotations", [])
    if (
        not isinstance(duration, (int, float))
        or not math.isfinite(float(duration))
        or float(duration) <= 0
        or not isinstance(points, list)
        or not isinstance(sources, list)
        or not isinstance(annotations, list)
    ):
        return None
    track["annotations"] = annotations
    return track


def save_track_cache(path: Path, track: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
    )
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(
                {"cache_version": TRACK_CACHE_VERSION, "track": track},
                fh,
                separators=(",", ":"),
            )
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(temp_path, path)
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise


DEFAULT_ASS_FIELDS = [
    "Layer",
    "Start",
    "End",
    "Style",
    "Name",
    "MarginL",
    "MarginR",
    "MarginV",
    "Effect",
    "Text",
]


def parse_ass_time(value: str) -> float | None:
    parts = value.strip().split(":")
    if len(parts) != 3:
        return None
    try:
        hours = int(parts[0])
        minutes = int(parts[1])
        seconds = float(parts[2])
    except ValueError:
        return None
    return hours * 3600 + minutes * 60 + seconds


def clean_ass_text(value: str) -> str:
    value = re.sub(r"\{[^}]*\}", "", value)
    value = value.replace("\\N", "\n").replace("\\n", "\n").replace("\\h", " ")
    lines = [line.strip() for line in value.splitlines()]
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines)


def parse_ass_events(payload: str) -> list[dict]:
    events = []
    fields = None
    in_events = False
    for raw_line in payload.splitlines():
        line = raw_line.strip()
        if line.startswith("["):
            in_events = line == "[Events]"
            fields = None
            continue
        if not in_events:
            continue
        if line.startswith("Format:"):
            fields = [field.strip() for field in line.split(":", 1)[1].split(",")]
            continue
        if not line.startswith("Dialogue:"):
            continue
        if not fields:
            fields = list(DEFAULT_ASS_FIELDS)
        body = raw_line.split("Dialogue:", 1)[1]
        parts = body.split(",", len(fields) - 1)
        if len(parts) < len(fields):
            continue
        try:
            start = parse_ass_time(parts[fields.index("Start")])
            end = parse_ass_time(parts[fields.index("End")])
        except (ValueError, IndexError):
            continue
        text = clean_ass_text(parts[fields.index("Text")])
        if start is None or end is None or not text or end <= start:
            continue
        events.append({"start": start, "end": end, "text": text})
    return events


def build_annotation_timeline(events: list[dict]) -> list[dict]:
    merged: list[dict] = []
    for event in sorted(events, key=lambda item: item["start"]):
        if (
            merged
            and event["text"] == merged[-1]["text"]
            and event["start"] <= merged[-1]["end"] + 0.01
        ):
            merged[-1]["end"] = max(merged[-1]["end"], event["end"])
            continue
        merged.append(dict(event))
    return merged


def annotation_at(annotations: list[dict], t: float | None) -> str:
    if not annotations or t is None:
        return ""
    starts = [item["start"] for item in annotations]
    index = bisect.bisect_right(starts, t) - 1
    if index < 0:
        return ""
    item = annotations[index]
    return item["text"] if t < item["end"] else ""


def extract_source_annotations(
    sources: list[Path], source_info: list[dict]
) -> tuple[list[dict], list[str]]:
    events: list[dict] = []
    missing: list[str] = []
    for source, info in zip(sources, source_info):
        sidecar = source.with_suffix(".ass")
        if not sidecar.is_file():
            missing.append(str(sidecar))
            continue
        try:
            payload = sidecar.read_text(encoding="utf-8", errors="replace")
        except OSError:
            missing.append(str(sidecar))
            continue
        offset = float(info.get("start", 0.0))
        for event in parse_ass_events(payload):
            event["start"] += offset
            event["end"] += offset
            events.append(event)
    return build_annotation_timeline(events), missing


def build_track(
    files: list[Path],
    ffmpeg: str,
    ffprobe: str,
    progress=None,
    workers: int = 1,
) -> dict:
    def analyze(path: Path) -> tuple[float, list[dict]]:
        duration = probe_duration(ffprobe, path)
        last_error = None
        for stream_index in GPS_STREAM_CANDIDATES:
            try:
                packet_times = probe_packet_times(ffprobe, path, stream_index)
                if not packet_times:
                    continue
                raw = read_gps_payload(ffmpeg, path, stream_index)
                if len(raw) < 32:
                    continue
                points = decode_records(raw, packet_times, path.name)
                if points:
                    return duration, points
            except (RuntimeError, ValueError) as exc:
                last_error = exc
        if last_error is not None:
            raise last_error
        raise RuntimeError(f"no GPS data stream found for {path.name}")

    results: list[tuple[float, list[dict]] | None] = [None] * len(files)
    worker_count = max(1, min(workers, len(files) or 1))
    if worker_count == 1:
        for index, path in enumerate(files):
            results[index] = analyze(path)
            if progress:
                progress(index + 1, len(files), path.name)
    else:
        completed = 0
        with ThreadPoolExecutor(max_workers=worker_count) as executor:
            futures = {
                executor.submit(analyze, path): index
                for index, path in enumerate(files)
            }
            for future in as_completed(futures):
                index = futures[future]
                results[index] = future.result()
                completed += 1
                if progress:
                    progress(completed, len(files), files[index].name)

    points: list[dict] = []
    sources: list[dict] = []
    offset = 0.0
    for path, result in zip(files, results):
        duration, file_points = result
        for point in file_points:
            point["t"] += offset
        points.extend(file_points)
        sources.append(
            {
                "name": path.name,
                "start": offset,
                "duration": duration,
            }
        )
        offset += duration
    points.sort(key=lambda point: (point["t"], point["source"], point["lat"]))
    return {"duration": offset, "points": points, "sources": sources}


def sample_track(points: list[dict], t: float | None) -> dict | None:
    if not points or t is None:
        return None
    times = [point["t"] for point in points]
    index = bisect.bisect_left(times, t)
    if index <= 0:
        return points[0]
    if index >= len(points):
        return points[-1]
    left, right = points[index - 1], points[index]
    span = right["t"] - left["t"]
    if span <= 0:
        return right
    if span > MAX_GPS_GAP_SECONDS:
        return {
            "t": t,
            "timestamp": left["timestamp"],
            "lat": left["lat"],
            "lon": left["lon"],
            "speed_kmh": left["speed_kmh"],
            "source": left["source"],
            "heading": None,
        }
    fraction = (t - left["t"]) / span
    return {
        "t": t,
        "timestamp": left["timestamp"],
        "lat": left["lat"] + (right["lat"] - left["lat"]) * fraction,
        "lon": left["lon"] + (right["lon"] - left["lon"]) * fraction,
        "speed_kmh": left["speed_kmh"]
        + (right["speed_kmh"] - left["speed_kmh"]) * fraction,
        "source": left["source"],
    }


def empty_mpv_state() -> dict:
    return {
        "time": None,
        "paused": None,
        "connected": False,
    }


class MpvClient:
    def __init__(self, socket_path: Path):
        self.socket_path = socket_path
        self.sock = None
        self.reader = None

    def close(self):
        if self.reader is not None:
            try:
                self.reader.close()
            except OSError:
                pass
            self.reader = None
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
            self.sock = None

    def connect(self) -> bool:
        self.close()
        if not self.socket_path.exists():
            return False
        try:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(0.25)
            sock.connect(str(self.socket_path))
            self.sock = sock
            self.reader = sock.makefile("rb")
            return True
        except OSError:
            self.close()
            return False

    def query(self) -> dict:
        if self.sock is None and not self.connect():
            return empty_mpv_state()
        properties = {1: "time", 2: "paused"}
        try:
            for request_id, prop in (
                (1, "time-pos"),
                (2, "pause"),
            ):
                payload = {
                    "command": ["get_property", prop],
                    "request_id": request_id,
                }
                self.sock.sendall(json.dumps(payload).encode() + b"\n")
        except OSError:
            self.close()
            return empty_mpv_state()

        responses = {}
        deadline = time.monotonic() + 0.25
        while len(responses) < 2:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            self.sock.settimeout(remaining)
            try:
                line = self.reader.readline()
            except (OSError, TimeoutError):
                self.close()
                return empty_mpv_state()
            if not line:
                self.close()
                return empty_mpv_state()
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                continue
            request_id = message.get("request_id")
            if request_id not in properties:
                continue
            responses[properties[request_id]] = (
                message.get("data") if message.get("error") == "success" else None
            )

        result = empty_mpv_state()
        result.update(responses)
        result["connected"] = True
        return result


class MpvMonitor:
    def __init__(self, socket_path: Path):
        self.client = MpvClient(socket_path)
        self.stop_event = threading.Event()
        self.lock = threading.Lock()
        self.state = empty_mpv_state()
        self.thread = None

    def start(self):
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        while not self.stop_event.is_set():
            state = self.client.query()
            with self.lock:
                self.state = state
            self.stop_event.wait(0.1)

    def snapshot(self) -> dict:
        with self.lock:
            return dict(self.state)

    def stop(self):
        self.stop_event.set()
        if self.thread is not None:
            self.thread.join(timeout=2)
        self.client.close()


def build_mpv_command(
    mpv: str, video: Path, socket_path: Path, extra_args: list[str] | None = None
) -> list[str]:
    return [
        mpv,
        "--force-window=yes",
        "--keep-open=yes",
        "--pause=no",
        *(extra_args or []),
        f"--input-ipc-server={socket_path}",
        str(video),
    ]


def launch_mpv(
    mpv: str,
    video: Path,
    socket_path: Path,
    extra_args: list[str] | None = None,
) -> subprocess.Popen:
    socket_path.unlink(missing_ok=True)
    process = subprocess.Popen(build_mpv_command(mpv, video, socket_path, extra_args))
    for _ in range(50):
        if socket_path.exists():
            break
        time.sleep(0.1)
    return process


class ViewerServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64
    allow_reuse_address = True

    def __init__(self, address, track: dict, monitor: MpvMonitor, allowed_hosts=None):
        super().__init__(address, ViewerHandler)
        self.track = track
        self.track_bytes = json.dumps(track, separators=(",", ":")).encode()
        self.monitor = monitor
        self.started = time.time()
        self.allowed_hosts = set(allowed_hosts or ALLOWED_HOSTS)
        self._static_cache = {}
        self._static_lock = threading.Lock()
        self._sse_lock = threading.Lock()
        self._sse_clients = 0

    def static_bytes(self, path: Path) -> bytes:
        stat = path.stat()
        key = str(path)
        with self._static_lock:
            cached = self._static_cache.get(key)
            if cached and cached[0] == (stat.st_mtime_ns, stat.st_size):
                return cached[1]
        payload = path.read_bytes()
        with self._static_lock:
            self._static_cache[key] = ((stat.st_mtime_ns, stat.st_size), payload)
        return payload

    def begin_sse(self) -> bool:
        with self._sse_lock:
            if self._sse_clients >= MAX_SSE_CLIENTS:
                return False
            self._sse_clients += 1
            return True

    def end_sse(self):
        with self._sse_lock:
            self._sse_clients = max(0, self._sse_clients - 1)


class ViewerServerV6(ViewerServer):
    address_family = socket.AF_INET6


class ViewerHandler(BaseHTTPRequestHandler):
    server: ViewerServer
    timeout = 30

    def handle(self):
        try:
            super().handle()
        except (BrokenPipeError, ConnectionResetError, OSError):
            self.close_connection = True

    def host_allowed(self) -> bool:
        raw = self.headers.get("Host", "").strip()
        if not raw:
            return False
        if raw.startswith("["):
            host = raw[1 : raw.find("]")]
        else:
            host = raw.split(":", 1)[0]
        return host.lower() in self.server.allowed_hosts

    def do_GET(self):
        if not self.host_allowed():
            self.send_error(403)
            return
        path = urlparse(self.path).path
        if path == "/":
            self.send_file(VIEWER_DIR / "index.html", "text/html; charset=utf-8")
        elif path == "/navigation-arrow.svg":
            self.send_file(
                VIEWER_DIR / "navigation-arrow.svg",
                "image/svg+xml",
            )
        elif path == "/clock.js":
            self.send_file(
                VIEWER_DIR / "clock.js",
                "text/javascript; charset=utf-8",
            )
        elif path == "/labels.js":
            self.send_file(
                VIEWER_DIR / "labels.js",
                "text/javascript; charset=utf-8",
            )
        elif path == "/road-abbreviations.json":
            self.send_file(
                VIEWER_DIR / "road-abbreviations.json",
                "application/json",
            )
        elif path == "/route-markers.js":
            self.send_file(
                VIEWER_DIR / "route-markers.js",
                "text/javascript; charset=utf-8",
            )
        elif path.startswith("/route-markers/templates/"):
            name = path.rsplit("/", 1)[-1]
            if not re.fullmatch(r"[A-Za-z0-9_.()\-]+\.svg", name):
                self.send_error(404)
                return
            self.send_file(
                VIEWER_DIR / "route-markers" / "templates" / name,
                "image/svg+xml",
            )
        elif path == "/track":
            self.send_bytes(self.server.track_bytes, "application/json")
        elif path == "/events":
            self.send_events()
        elif path == "/health":
            self.send_json({"ok": True})
        elif path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
        else:
            self.send_error(404)

    def send_security_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Permissions-Policy", "geolocation=(), microphone=(), camera=()")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline' https://unpkg.com; "
            "style-src 'self' 'unsafe-inline' https://unpkg.com; "
            "img-src 'self' data: https://tile.openstreetmap.org; "
            "connect-src 'self' https://tile.openstreetmap.org; "
            "worker-src 'self' blob:; "
            "font-src 'self' https://unpkg.com; "
            "frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
        )

    def send_file(self, path: Path, content_type: str):
        try:
            payload = self.server.static_bytes(path)
        except OSError:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-cache")
        self.send_security_headers()
        self.end_headers()
        self.wfile.write(payload)

    def send_json(self, payload):
        self.send_bytes(json.dumps(payload, separators=(",", ":")).encode(), "application/json")

    def send_bytes(self, body, content_type):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_security_headers()
        self.end_headers()
        self.wfile.write(body)

    def send_events(self):
        if not self.server.begin_sse():
            self.send_error(503)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.send_security_headers()
        self.end_headers()
        try:
            next_tick = time.monotonic()
            while True:
                payload = self.server.monitor.snapshot()
                self.wfile.write(
                    b"data: " + json.dumps(payload, separators=(",", ":")).encode() + b"\n\n"
                )
                self.wfile.flush()
                next_tick += 0.1
                delay = next_tick - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
                else:
                    next_tick = time.monotonic()
        except (BrokenPipeError, ConnectionResetError, OSError):
            return
        finally:
            self.server.end_sse()

    def log_message(self, format, *args):
        return


def trim_minutes_to_seconds(minutes: float) -> float:
    return minutes * 60.0


def validate_trim(seconds: float, duration: float) -> float:
    if not math.isfinite(seconds):
        raise ValueError("--trim must be a finite number")
    if seconds < 0:
        raise ValueError("--trim must be non-negative")
    if seconds == 0:
        return 0.0
    if seconds * 2 >= duration:
        raise ValueError("--trim must be less than half the track duration")
    return seconds


def split_mpv_args(argv: list[str]) -> tuple[list[str], list[str]]:
    if "--" not in argv:
        return list(argv), []
    index = argv.index("--")
    return list(argv[:index]), list(argv[index + 1 :])


def port_number(value: str) -> int:
    try:
        port = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("port must be an integer") from exc
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("port must be between 1 and 65535")
    return port


def normalize_bind_host(value: str) -> str:
    host = value.strip().strip("[]").lower()
    if not host:
        raise ValueError("host must not be empty")
    if host in WILDCARD_HOSTS:
        raise ValueError(
            "wildcard binds are not supported; use an explicit loopback or LAN address"
        )
    return host


def validate_bind_host(value: str, allow_remote: bool = False) -> str:
    host = normalize_bind_host(value)
    if host not in ALLOWED_HOSTS and not allow_remote:
        raise ValueError(
            f"non-loopback host {host!r} requires --allow-remote "
            "(the viewer has no authentication)"
        )
    return host


def server_class_for_host(host: str):
    return ViewerServerV6 if ":" in host else ViewerServer


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Play a dashcam video beside a synchronized MapLibre map.",
        epilog=(
            "Arguments after `--` are passed directly to mpv.\n"
            "Example: dashcam_viewer.py --video trip.mkv -- --fullscreen --volume=80"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--video", required=True, type=Path)
    parser.add_argument("--manifest", type=Path, default=None)
    parser.add_argument(
        "--workers",
        type=int,
        default=os.cpu_count() or 1,
        help="parallel source-clip extraction workers (default: %(default)s)",
    )
    parser.add_argument(
        "--trim",
        type=float,
        default=0.0,
        help="trim GPS overlay data from the first/last MINUTES",
    )
    parser.add_argument("--port", type=port_number, default=8765)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument(
        "--allow-remote",
        action="store_true",
        help="allow an explicit non-loopback bind (no authentication is provided)",
    )
    parser.add_argument("--version", action="version", version="dashcam-viewer 1.0.0")
    return parser


def main(argv=None) -> int:
    raw_argv = sys.argv[1:] if argv is None else list(argv)
    viewer_argv, mpv_args = split_mpv_args(raw_argv)
    args = build_parser().parse_args(viewer_argv)
    try:
        bind_host = validate_bind_host(args.host, args.allow_remote)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    allowed_hosts = set(ALLOWED_HOSTS)
    if bind_host not in ALLOWED_HOSTS:
        allowed_hosts.add(bind_host)
        print(
            "warning: non-loopback bind enabled with --allow-remote; "
            "the viewer has no authentication",
            file=sys.stderr,
        )
    video = args.video.expanduser().resolve()
    if not video.is_file():
        print(f"error: video not found: {video}", file=sys.stderr)
        return 1
    manifest_path = (
        args.manifest.expanduser() if args.manifest else manifest_path_for(video)
    )
    if not manifest_path.is_file():
        print(
            f"error: manifest not found: {manifest_path}; "
            "extract_trips must create the .dashcam.json sidecar",
            file=sys.stderr,
        )
        return 1
    try:
        sources = sources_from_manifest(manifest_path)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"using manifest: {manifest_path}", file=sys.stderr)
    prune_track_cache()
    cache_path = None
    try:
        cache_path = track_cache_path(video, manifest_path, sources)
    except OSError as exc:
        print(f"warning: cannot compute track cache key: {exc}", file=sys.stderr)
    track = load_track_cache(cache_path) if cache_path else None
    if track is not None:
        print(f"using cached track: {cache_path}", file=sys.stderr)
    else:
        try:
            ffmpeg = find_tool("ffmpeg", DEFAULT_FFMPEG)
            ffprobe = find_tool("ffprobe", DEFAULT_FFPROBE)
            with tqdm(
                total=len(sources),
                desc="Building track",
                unit="clip",
                file=sys.stderr,
            ) as bar:

                def progress(index, total, name):
                    bar.set_postfix_str(name)
                    bar.update(1)

                track = build_track(
                    sources,
                    ffmpeg,
                    ffprobe,
                    progress=progress,
                    workers=args.workers,
                )
            track["video_name"] = video.name
            print("Loading annotations from source sidecars...", file=sys.stderr)
            annotations, missing_sidecars = extract_source_annotations(
                sources, track["sources"]
            )
            track["annotations"] = annotations
            if missing_sidecars:
                print(
                    f"warning: {len(missing_sidecars)} source sidecar(s) missing; "
                    "annotations will have gaps",
                    file=sys.stderr,
                )
            if cache_path is not None:
                try:
                    save_track_cache(cache_path, track)
                except OSError as exc:
                    print(f"warning: cannot write track cache: {exc}", file=sys.stderr)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    try:
        track["trim_seconds"] = validate_trim(
            trim_minutes_to_seconds(args.trim), track["duration"]
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(
        f"track: {len(track['points'])} GPS points over {track['duration']:.1f}s",
        file=sys.stderr,
    )
    socket_path = (
        Path(tempfile.gettempdir()) / f"dashcam-viewer-{os.getpid()}.sock"
    )
    mpv_process = None
    try:
        print("Starting mpv...", file=sys.stderr)
        mpv_path = find_tool("mpv", "mpv")
        mpv_process = launch_mpv(mpv_path, video, socket_path, mpv_args)
    except (OSError, FileNotFoundError) as exc:
        print(f"warning: could not launch mpv: {exc}", file=sys.stderr)

    monitor = MpvMonitor(socket_path)
    try:
        server = server_class_for_host(bind_host)(
            (bind_host, args.port),
            track,
            monitor,
            allowed_hosts=allowed_hosts,
        )
    except OSError as exc:
        print(f"error: cannot start viewer server: {exc}", file=sys.stderr)
        if mpv_process is not None:
            mpv_process.terminate()
            mpv_process.wait(timeout=3)
        socket_path.unlink(missing_ok=True)
        return 1
    browser_host = bind_host
    if ":" in browser_host and not browser_host.startswith("["):
        browser_host = f"[{browser_host}]"
    url = f"http://{browser_host}:{args.port}/"
    server_thread = None
    try:
        monitor.start()
        print(f"viewer: {url}", file=sys.stderr)
        try:
            webbrowser.open(url)
        except OSError as exc:
            print(f"warning: could not open browser: {exc}", file=sys.stderr)
        if mpv_process is not None:
            server_thread = threading.Thread(target=server.serve_forever, daemon=True)
            server_thread.start()
            mpv_process.wait()
        else:
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()
        monitor.stop()
        if mpv_process is not None and mpv_process.poll() is None:
            mpv_process.terminate()
            try:
                mpv_process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                mpv_process.kill()
        socket_path.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
