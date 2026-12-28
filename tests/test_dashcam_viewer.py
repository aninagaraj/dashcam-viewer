import importlib.util
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "dashcam_viewer", ROOT / "dashcam_viewer.py"
)
viewer = importlib.util.module_from_spec(SPEC)
sys.modules["dashcam_viewer"] = viewer
SPEC.loader.exec_module(viewer)


def record(lat, lon, speed, stamp):
    payload = bytearray(32)
    struct.pack_into("<dd", payload, 0, lat, lon)
    struct.pack_into("<H", payload, 20, speed)
    payload[22:28] = bytes(stamp)
    return bytes(payload)


class DashcamViewerTests(unittest.TestCase):

    def test_split_mpv_args(self):
        self.assertEqual(
            viewer.split_mpv_args(["--video", "trip.mkv"]),
            (["--video", "trip.mkv"], []),
        )
        self.assertEqual(
            viewer.split_mpv_args(
                ["--video", "trip.mkv", "--", "--fullscreen", "--volume=80"]
            ),
            (["--video", "trip.mkv"], ["--fullscreen", "--volume=80"]),
        )

    def test_mpv_passthrough_command_keeps_ipc_and_video_last(self):
        command = viewer.build_mpv_command(
            "mpv",
            Path("trip.mkv"),
            Path("/tmp/test.sock"),
            ["--fullscreen", "--input-ipc-server=/tmp/bad.sock"],
        )
        self.assertEqual(command[0], "mpv")
        self.assertIn("--fullscreen", command)
        self.assertEqual(command[-2], "--input-ipc-server=/tmp/test.sock")
        self.assertEqual(command[-1], "trip.mkv")

    def test_port_and_host_validation(self):
        for value in ("0", "65536", "-1", "abc"):
            with self.subTest(port=value), self.assertRaises(SystemExit):
                viewer.build_parser().parse_args(["--video", "trip.mkv", "--port", value])
        self.assertEqual(viewer.validate_bind_host("127.0.0.1"), "127.0.0.1")
        self.assertEqual(viewer.validate_bind_host("[::1]"), "::1")
        self.assertEqual(
            viewer.validate_bind_host("192.168.1.10", allow_remote=True),
            "192.168.1.10",
        )
        for host in ("192.168.1.10", "0.0.0.0", "::"):
            with self.subTest(host=host), self.assertRaises(ValueError):
                viewer.validate_bind_host(host)
        self.assertIs(viewer.server_class_for_host("::1"), viewer.ViewerServerV6)
        self.assertIs(viewer.server_class_for_host("127.0.0.1"), viewer.ViewerServer)

    def test_inline_scripts_syntax(self):
        if not shutil.which("node"):
            self.skipTest("node is not installed")
        html = (viewer.VIEWER_DIR / "index.html").read_text(encoding="utf-8")
        scripts = re.findall(r"<script>(.*?)</script>", html, re.DOTALL)
        self.assertTrue(scripts)
        for index, script in enumerate(scripts):
            with tempfile.NamedTemporaryFile(
                "w", suffix=".js", encoding="utf-8", delete=False
            ) as handle:
                handle.write(script)
                path = Path(handle.name)
            try:
                result = subprocess.run(
                    ["node", "--check", str(path)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
            finally:
                path.unlink(missing_ok=True)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_build_track_skips_empty_gps_candidate(self):
        raw = record(4102.0173, -7824.26875, 52, (26, 11, 24, 21, 52, 7))

        def payload(_ffmpeg, _path, stream_index):
            return b"\0" * 32 if stream_index == 4 else raw

        with (
            patch.object(viewer, "probe_duration", return_value=10.0),
            patch.object(
                viewer,
                "probe_packet_times",
                side_effect=lambda _probe, _path, stream: [0.0],
            ) as probe_times,
            patch.object(viewer, "read_gps_payload", side_effect=payload),
        ):
            track = viewer.build_track([Path("one.mp4")], "ffmpeg", "ffprobe")
        self.assertEqual(len(track["points"]), 1)
        self.assertEqual(probe_times.call_count, 2)

    def test_locality_label_combines_city_and_county(self):
        if not shutil.which("node"):
            self.skipTest("node is not installed")
        script = """
        const l = require('./viewer/labels.js');
        process.stdout.write(JSON.stringify([
          l.locality("Arlington", "Arlington County"),
          l.locality("", "Arlington County"),
          l.locality("Arlington", ""),
          l.locality("", "")
        ]));
        """
        result = subprocess.run(
            ["node", "-e", script],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(
            json.loads(result.stdout),
            ["Arlington, Arlington County", "Arlington County", "Arlington", ""],
        )

    def test_build_track_tolerates_source_without_gps(self):
        valid = record(4102.0173, -7824.26875, 52, (26, 11, 24, 21, 52, 7))

        def payload(_ffmpeg, path, stream_index):
            if path.name == "nogps.mp4":
                if stream_index == 4:
                    return bytes(32)
                if stream_index == 5:
                    return bytes(40)
                return b""
            return valid

        files = [Path("nogps.mp4"), Path("valid.mp4")]
        with (
            patch.object(viewer, "probe_duration", side_effect=[10.0, 5.0]),
            patch.object(viewer, "probe_packet_times", return_value=[0.0]),
            patch.object(viewer, "read_gps_payload", side_effect=payload),
        ):
            track = viewer.build_track(files, "ffmpeg", "ffprobe", workers=2)
        self.assertEqual(track["duration"], 15.0)
        self.assertEqual(
            [source["start"] for source in track["sources"]], [0.0, 10.0]
        )
        self.assertEqual(len(track["points"]), 1)
        self.assertAlmostEqual(track["points"][0]["t"], 10.0)

    def test_build_track_allows_all_sources_without_gps(self):
        def payload(_ffmpeg, _path, stream_index):
            if stream_index == 4:
                return bytes(32)
            if stream_index == 5:
                return bytes(40)
            return b""

        with (
            patch.object(viewer, "probe_duration", return_value=7.0),
            patch.object(viewer, "probe_packet_times", return_value=[0.0]),
            patch.object(viewer, "read_gps_payload", side_effect=payload),
        ):
            track = viewer.build_track([Path("nogps.mp4")], "ffmpeg", "ffprobe")
        self.assertEqual(track["duration"], 7.0)
        self.assertEqual(track["points"], [])
        self.assertEqual(len(track["sources"]), 1)

    def test_flip_clock_pure_dark_markup_and_timing(self):
        html = (viewer.VIEWER_DIR / "index.html").read_text(encoding="utf-8")
        self.assertEqual(html.count('class="flip"'), 6)
        self.assertEqual(html.count('class="digital front"'), 6)
        self.assertEqual(html.count('class="digital back"'), 6)
        self.assertEqual(
            html.count('class="flip-colon" aria-hidden="true">:</div>'), 2
        )
        self.assertNotIn("flip-digit", html)
        self.assertNotIn("flip-half", html)
        for marker in (
            "width: 39px;\n    height: 48px;",
            "background: #151515;",
            'font-family: "Helvetica Neue", Helvetica, Arial, sans-serif;',
            "animation: frontFlipDown 600ms ease-in-out;",
            "animation: backFlipDown 600ms ease-in-out;",
            "box-shadow: 0 -2px 6px hsla(0, 0%, 100%, 0.3);",
            'state.card.addEventListener("animationend", onEnd);',
        ):
            self.assertIn(marker, html)

    def test_clock_format_converts_utc_to_local_time(self):
        if not shutil.which("node"):
            self.skipTest("node is not installed")
        script = (
            "const c = require('./viewer/clock.js');"
            "process.stdout.write(JSON.stringify(["
            "c.formatDigits('2026-12-03T12:17:07Z'),"
            "c.formatDigits('2026-11-24T21:52:07'),"
            "c.formatDigits('not-a-time')"
            "]));"
        )
        env = os.environ.copy()
        env["TZ"] = "America/New_York"
        result = subprocess.run(
            ["node", "-e", script],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(
            json.loads(result.stdout),
            ["071707", "165207", "------"],
        )

    def test_removed_switches_are_rejected(self):
        cases = [
            ["--ffmpeg", "ffmpeg"],
            ["--ffprobe", "ffprobe"],
            ["--mpv", "mpv"],
            ["--mpv-socket", "/tmp/mpv.sock"],
            ["--no-mpv"],
            ["--no-browser"],
            ["--track-json", "track.json"],
        ]
        for extra in cases:
            with self.subTest(flag=extra[0]), self.assertRaises(SystemExit):
                viewer.build_parser().parse_args(["--video", "trip.mkv", *extra])

    def test_trim_parser_and_validation(self):
        args = viewer.build_parser().parse_args(
            ["--video", "trip.mkv", "--trim", "0.5"]
        )
        self.assertEqual(args.trim, 0.5)
        self.assertEqual(viewer.trim_minutes_to_seconds(0.5), 30.0)
        self.assertEqual(viewer.trim_minutes_to_seconds(3), 180.0)
        self.assertEqual(viewer.trim_minutes_to_seconds(2.75), 165.0)
        self.assertEqual(viewer.validate_trim(0, 100), 0.0)
        self.assertEqual(viewer.validate_trim(30, 100), 30.0)
        with self.assertRaises(ValueError):
            viewer.validate_trim(-1, 100)
        with self.assertRaises(ValueError):
            viewer.validate_trim(float("nan"), 100)
        with self.assertRaises(ValueError):
            viewer.validate_trim(50, 100)

    def test_handler_ignores_connection_reset(self):
        handler = object.__new__(viewer.ViewerHandler)
        handler.close_connection = False
        with patch.object(
            viewer.BaseHTTPRequestHandler,
            "handle",
            side_effect=ConnectionResetError,
        ):
            viewer.ViewerHandler.handle(handler)
        self.assertTrue(handler.close_connection)

    def test_navigation_marker_assets_and_rotation(self):
        self.assertTrue((viewer.VIEWER_DIR / "navigation-arrow.svg").is_file())
        self.assertTrue((viewer.VIEWER_DIR / "clock.js").is_file())
        self.assertTrue((viewer.VIEWER_DIR / "labels.js").is_file())
        html = (viewer.VIEWER_DIR / "index.html").read_text(encoding="utf-8")
        for marker in [
            '"/navigation-arrow.svg"',
            'src="/clock.js"',
            'src="/labels.js"',
            "LocalityLabels.locality(city, county)",
            'classList.toggle("no-heading", !hasHeading)',
            "setHeading(sample.heading)",
            "return t < times[0] ? null : points[0]",
            'rotationAlignment: "map"',
            "marker.setRotation(lastHeading)",
            "function bearingBetween",
            "track.trim_seconds",
            "function trimAnnotations",
            "trimStart = trimSeconds",
            "trimEnd = trackDuration - trimSeconds",
            "point.t >= trimStart",
            "marker.getElement().style.visibility",
            "function syncMarker",
            "const fullCoordinates = rawPoints.map",
            "routeBounds = fullCoordinates.reduce",
            "road-sign-panel",
            "road-street",
            "road-street-name",
            "road-markers",
            "road-county",
            "road-state",
            "route-markers.js",
            "https://simplemaps.com/data/us-cities",
            "compact: false",
            "SimpleMaps",
        ]:
            self.assertIn(marker, html)

    def test_road_abbreviations(self):
        path = viewer.VIEWER_DIR / "road-abbreviations.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(data["street"], "St.")
        self.assertEqual(data["memorial"], "Mem.")
        self.assertEqual(data["parkway"], "Pkwy.")
        self.assertEqual(data["southwest"], "SW")

    def test_route_marker_parser(self):
        if not shutil.which("node"):
            self.skipTest("node is not installed")
        script = """
        const rm = require(process.argv[1]);
        const out = {
          multi: rm.parseRouteRefs("I 66;US 50", "Virginia"),
          primary: rm.parseRouteRefs("VA 120", "Virginia"),
          secondary: rm.parseRouteRefs("SR 1793", "Virginia"),
          secondaryShort: rm.parseRouteRefs("SR 33", "Virginia"),
          letterSecondary: rm.parseRouteRefs("SR T-1001", "Virginia"),
          westVirginia: rm.parseRouteRefs("WV 84", "Virginia"),
          maryland: rm.parseRouteRefs("SR 300", "Maryland"),
          pennsylvania: rm.parseRouteRefs("SR 2003", "Pennsylvania"),
          crossState: rm.parseRouteRefs("CT 15", "New York"),
          county: rm.parseRouteRefs("CR 105", "Pennsylvania"),
          qualifier: rm.parseRouteRefs("I 66 EXPR", "Virginia"),
          bare: rm.parseRouteRefs("101", "Pennsylvania", { allowBare: true }),
          nameOnly: rm.parseRouteRefs("I Street Southwest", "Virginia"),
          ordinal: rm.parseRouteRefs("3rd Street Southwest", "Virginia"),
          streetName: rm.streetName("I 66 · Custis Memorial Parkway", "Virginia"),
          stateAliases: ["CA 1", "TX 71", "OH 2", "FL 826"].map(
            (value) => rm.parseRouteRefs(value, "Virginia", { allowBare: true })[0].template
          ),
          spaced: rm.parseRouteRefs("I 66 US 50", "Virginia").map((route) => route.code),
          slashStates: rm.parseRouteRefs("US 50 / CA 1", "Virginia").map(
            (route) => route.code
          ),
          commaStates: rm.parseRouteRefs("US 50, TX 71", "Virginia").map(
            (route) => route.code
          ),
          files: rm.templateFiles(),
        };
        process.stdout.write(JSON.stringify(out));
        """
        result = subprocess.run(
            ["node", "-e", script, str(ROOT / "viewer/route-markers.js")],
            check=True,
            capture_output=True,
            text=True,
        )
        out = json.loads(result.stdout)
        self.assertEqual([route["code"] for route in out["multi"]], ["I-66", "US-50"])
        self.assertEqual(out["primary"][0]["template"], "stateVA")
        self.assertEqual(out["secondary"][0]["template"], "stateVASecondary")
        self.assertEqual(out["secondaryShort"][0]["template"], "stateVA")
        self.assertEqual(out["letterSecondary"][0]["template"], "stateVASecondary")
        self.assertEqual(out["westVirginia"][0]["template"], "stateWV")
        self.assertEqual(out["maryland"][0]["template"], "stateMD")
        self.assertEqual(out["pennsylvania"][0]["template"], "statePA")
        self.assertEqual(out["crossState"][0]["template"], "state")
        self.assertEqual(out["county"][0]["template"], "county")
        self.assertEqual(out["qualifier"][0]["qualifier"], "EXPR")
        self.assertEqual(out["bare"][0]["template"], "statePA")
        self.assertEqual(out["nameOnly"], [])
        self.assertEqual(out["ordinal"], [])
        self.assertEqual(out["streetName"], "Custis Memorial Parkway")
        self.assertEqual(out["stateAliases"], ["state", "state", "state", "state"])
        self.assertEqual(out["spaced"], ["I-66", "US-50"])
        self.assertEqual(out["slashStates"], ["US-50", "CA-1"])
        self.assertEqual(out["commaStates"], ["US-50", "TX-71"])
        for name in out["files"]:
            self.assertTrue(
                (viewer.VIEWER_DIR / "route-markers/templates" / name).is_file(), name
            )

    def test_route_marker_assets(self):
        templates = ROOT / "viewer/route-markers/templates"
        for name in [
            "I-blank.svg",
            "US_blank.svg",
            "state-primary.svg",
            "state-secondary.svg",
            "Virginia_blank.svg",
            "Circle_sign_0000_(Virginia)_template.svg",
            "state-wv.svg",
            "state-pa.svg",
            "state-ny.svg",
            "state-md.svg",
            "state-de.svg",
            "state-dc.svg",
            "county.svg",
            "forest.svg",
            "bia.svg",
            "special.svg",
        ]:
            self.assertTrue((templates / name).is_file(), name)
        html = (viewer.VIEWER_DIR / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="road-markers"', html)
        self.assertIn('src="/route-markers.js"', html)

    def test_sources_from_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "REC20260101-000000-001.mp4"
            source.write_bytes(b"")
            manifest = root / "trip_1.mkv.dashcam.json"
            manifest.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "video": "trip_1.mkv",
                        "trips": [1],
                        "sources": [{"name": source.name, "path": str(source)}],
                    }
                ),
                encoding="utf-8",
            )
            self.assertEqual(viewer.sources_from_manifest(manifest), [source])
            manifest.write_text(
                json.dumps({"version": 1, "sources": [str(root / "missing.mp4")]}),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                viewer.sources_from_manifest(manifest)

    def test_sources_from_manifest_relative_to_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "clips" / "clip.mp4"
            source.parent.mkdir()
            source.write_bytes(b"")
            manifest = root / "trip.mkv.dashcam.json"
            manifest.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "sources": [{"name": source.name, "path": "clips/clip.mp4"}],
                    }
                ),
                encoding="utf-8",
            )
            self.assertEqual(viewer.sources_from_manifest(manifest), [source.resolve()])

    def test_probe_duration_uses_video_stream(self):
        result = SimpleNamespace(returncode=0, stdout="12.5\n")
        with patch.object(viewer.subprocess, "run", return_value=result) as run:
            self.assertEqual(viewer.probe_duration("ffprobe", Path("clip.mp4")), 12.5)
        command = run.call_args.args[0]
        self.assertEqual(command[command.index("-select_streams") + 1], "v:0")
        self.assertIn("stream=duration", command)

    def test_track_cache_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "track.json"
            track = {
                "duration": 1.0,
                "video_name": "trip.mkv",
                "points": [{"t": 0.0, "lat": 1.0, "lon": 2.0}],
                "sources": [],
                "annotations": [],
            }
            viewer.save_track_cache(path, track)
            self.assertEqual(viewer.load_track_cache(path), track)
            path.write_text("not json", encoding="utf-8")
            self.assertIsNone(viewer.load_track_cache(path))
            path.write_text(
                json.dumps({"cache_version": viewer.TRACK_CACHE_VERSION, "track": {}}),
                encoding="utf-8",
            )
            self.assertIsNone(viewer.load_track_cache(path))

    def test_track_cache_key_tracks_sidecar_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            video = root / "trip.mkv"
            manifest = root / "trip.mkv.dashcam.json"
            source = root / "clip.mp4"
            sidecar = source.with_suffix(".ass")
            video.write_bytes(b"")
            manifest.write_text("{}", encoding="utf-8")
            source.write_bytes(b"")
            sidecar.write_text("v1", encoding="utf-8")
            with patch.object(viewer, "TRACK_CACHE_DIR", root / "cache"):
                first = viewer.track_cache_path(video, manifest, [source])
                stat = sidecar.stat()
                os.utime(sidecar, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1))
                second = viewer.track_cache_path(video, manifest, [source])
            self.assertNotEqual(first, second)

    def test_parallel_track_preserves_source_order(self):
        raw = record(4102.0173, -7824.26875, 52, (26, 11, 24, 21, 52, 7))
        raw += record(4102.1, -7824.3, 52, (26, 11, 24, 21, 52, 8))
        files = [Path("one.mp4"), Path("two.mp4")]
        durations = {"one.mp4": 10.0, "two.mp4": 5.0}
        with (
            patch.object(
                viewer,
                "probe_duration",
                side_effect=lambda ffprobe, path: durations[path.name],
            ),
            patch.object(viewer, "probe_packet_times", return_value=[0.0, 1.0]),
            patch.object(viewer, "read_gps_payload", return_value=raw),
        ):
            track = viewer.build_track(files, "ffmpeg", "ffprobe", workers=2)
        self.assertEqual(track["duration"], 15.0)
        self.assertEqual(
            [source["name"] for source in track["sources"]], [f.name for f in files]
        )
        self.assertEqual([source["start"] for source in track["sources"]], [0.0, 10.0])

    def test_annotations(self):
        payload = r"""[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:00.00,0:00:01.00,Label,,0,0,0,,Clearfield County, Pennsylvania
Dialogue: 0,0:00:01.00,0:00:02.00,Label,,0,0,0,,Clearfield County, Pennsylvania
Dialogue: 0,0:00:02.00,0:00:03.00,Label,,0,0,0,,Clearfield County, Pennsylvania\NUS 322 (WNW)
"""
        events = viewer.parse_ass_events(payload)
        timeline = viewer.build_annotation_timeline(events)
        self.assertEqual(len(timeline), 2)
        self.assertEqual(timeline[0]["text"], "Clearfield County, Pennsylvania")
        self.assertEqual(
            timeline[1]["text"], "Clearfield County, Pennsylvania\nUS 322 (WNW)"
        )
        self.assertEqual(
            viewer.annotation_at(timeline, 0.5), "Clearfield County, Pennsylvania"
        )
        self.assertEqual(
            viewer.annotation_at(timeline, 2.5),
            "Clearfield County, Pennsylvania\nUS 322 (WNW)",
        )
        self.assertEqual(viewer.annotation_at(timeline, 3.0), "")

    def test_clean_ass_text_preserves_blank_city_slot(self):
        text = viewer.clean_ass_text(
            "\\NArlington County\\NVirginia\\NUS 29 · Langston Blvd."
        )
        self.assertEqual(
            text,
            "\nArlington County\nVirginia\nUS 29 · Langston Blvd.",
        )

    def test_source_annotations_with_offsets(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source_a = root / "a.mp4"
            source_b = root / "b.mp4"
            source_a.with_suffix(".ass").write_text(
                """[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:00.00,0:00:02.00,Label,,0,0,0,,County A
Dialogue: 0,0:00:02.00,0:00:03.00,Label,,0,0,0,,County A
""",
                encoding="utf-8",
            )
            source_b.with_suffix(".ass").write_text(
                """[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:00.00,0:00:01.00,Label,,0,0,0,,County B
""",
                encoding="utf-8",
            )
            annotations, missing = viewer.extract_source_annotations(
                [source_a, source_b],
                [{"start": 10.0}, {"start": 20.0}],
            )
            self.assertEqual(missing, [])
            self.assertEqual(
                annotations,
                [
                    {"start": 10.0, "end": 13.0, "text": "County A"},
                    {"start": 20.0, "end": 21.0, "text": "County B"},
                ],
            )

    def test_decode_records(self):
        raw = (
            record(4102.0173, -7824.26875, 52, (26, 11, 24, 21, 52, 7))
            + record(4102.1, -7824.3, 0xFFFF, (26, 11, 24, 21, 52, 8))
            + record(4102.2, -7824.4, 10, (26, 2, 30, 21, 52, 9))
        )
        points = viewer.decode_records(raw, [0.0, 1.0, 2.0], "clip.mp4")
        self.assertEqual(len(points), 1)
        self.assertEqual(points[0]["timestamp"], "2026-11-24T21:52:07Z")
        self.assertAlmostEqual(points[0]["speed_kmh"], 96.304, places=3)
        self.assertAlmostEqual(points[0]["lat"], 41.033621666666676)
        self.assertAlmostEqual(points[0]["lon"], -78.40447916666668)

    def test_build_track_offsets_and_samples(self):
        raw = record(4102.0173, -7824.26875, 52, (26, 11, 24, 21, 52, 7))
        raw += record(4102.1, -7824.3, 52, (26, 11, 24, 21, 52, 8))
        files = [Path("one.mp4"), Path("two.mp4")]
        with (
            patch.object(viewer, "probe_duration", side_effect=[10.0, 5.0]),
            patch.object(
                viewer, "probe_packet_times", side_effect=[[0.0, 1.0], [0.0, 1.0]]
            ),
            patch.object(viewer, "read_gps_payload", return_value=raw),
        ):
            track = viewer.build_track(files, "ffmpeg", "ffprobe")
        self.assertEqual(track["duration"], 15.0)
        self.assertEqual(len(track["points"]), 4)
        self.assertEqual(track["points"][2]["t"], 10.0)
        sample = viewer.sample_track(track["points"], 0.5)
        self.assertAlmostEqual(sample["lat"], 41.034310833333336)
        sample = viewer.sample_track(track["points"], 20.0)
        self.assertEqual(sample["t"], track["points"][-1]["t"])

    def test_sample_track_holds_across_gps_gap(self):
        points = [
            {"t": 0.0, "lat": 1.0, "lon": 2.0, "speed_kmh": 10.0, "timestamp": "a", "source": "x"},
            {"t": 10.0, "lat": 5.0, "lon": 6.0, "speed_kmh": 10.0, "timestamp": "b", "source": "x"},
        ]
        sample = viewer.sample_track(points, 5.0)
        self.assertEqual(sample["lat"], 1.0)
        self.assertEqual(sample["lon"], 2.0)
        self.assertIsNone(sample["heading"])

    def test_host_allowlist(self):
        handler = object.__new__(viewer.ViewerHandler)
        handler.headers = {"Host": "127.0.0.1:8765"}
        handler.server = SimpleNamespace(allowed_hosts={"127.0.0.1"})
        self.assertTrue(handler.host_allowed())
        handler.headers = {"Host": "evil.example:8765"}
        self.assertFalse(handler.host_allowed())
        handler.headers = {"Host": "[::1]:8765"}
        handler.server.allowed_hosts = {"::1"}
        self.assertTrue(handler.host_allowed())

    def test_http_security_headers_and_host_validation(self):
        track = {"duration": 1.0, "points": [], "sources": [], "annotations": []}
        monitor = SimpleNamespace(snapshot=dict)
        server = viewer.ViewerServer(("127.0.0.1", 0), track, monitor)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        port = server.server_address[1]
        try:
            connection = HTTPConnection("127.0.0.1", port, timeout=5)
            connection.request("GET", "/health", headers={"Host": "127.0.0.1"})
            response = connection.getresponse()
            self.assertEqual(response.status, 200)
            self.assertEqual(response.getheader("X-Frame-Options"), "DENY")
            self.assertIn("default-src 'self'", response.getheader("Content-Security-Policy"))
            connection.close()
            connection = HTTPConnection("127.0.0.1", port, timeout=5)
            connection.request("GET", "/health", headers={"Host": "evil.example"})
            response = connection.getresponse()
            self.assertEqual(response.status, 403)
            connection.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
