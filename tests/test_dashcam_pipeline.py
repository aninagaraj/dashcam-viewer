import contextlib
import importlib.util
import io
import json
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise unittest.SkipTest(f"{path} not found")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class DashcamPipelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.extract = load_module("extract_trips", SCRIPTS / "extract_trips.py")
        cls.annotations = load_module(
            "dashcam_annotations", SCRIPTS / "dashcam_annotations.py"
        )
        cls.city_lookup = load_module("city_lookup", SCRIPTS / "city_lookup.py")

    def test_sidecar_index_matches_stem_sidecar(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            video = root / "REC20260101-000000-001.mp4"
            sidecar = root / "REC20260101-000000-001.ass"
            video.write_bytes(b"")
            sidecar.write_text("", encoding="utf-8")
            index = self.extract.build_sidecar_index({video.name: video})
            self.assertEqual(index[video.name][".ass"], sidecar)

    def test_build_index_is_recursive_and_rejects_duplicates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            nested = root / "day1"
            nested.mkdir()
            video = nested / "REC20260101-000000-1.mp4"
            video.write_bytes(b"")
            names, path_by_name = self.extract.build_index(root)
            self.assertEqual(names, [video.name])
            self.assertEqual(path_by_name[video.name], video)
            sidecar = nested / f"{video.stem}.ass"
            sidecar.write_text("", encoding="utf-8")
            index = self.extract.build_sidecar_index(path_by_name)
            self.assertEqual(index[video.name][".ass"], sidecar)
            other = root / "day2"
            other.mkdir()
            (other / video.name).write_bytes(b"")
            with self.assertRaises(ValueError):
                self.extract.build_index(root)

    def test_annotator_dry_run_discovers_nested_videos(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            nested = root / "day1"
            nested.mkdir()
            (nested / "REC20260101-000000-1.mp4").write_bytes(b"")
            (nested / "other.mp4").write_bytes(b"")
            (nested / "REC20260101-000000-1.mp4.ia.mp4").write_bytes(b"")
            output = io.StringIO()
            with (
                patch.object(
                    self.annotations, "find_ffmpeg", return_value="ffmpeg"
                ),
                patch.object(
                    self.annotations, "find_ffprobe", return_value="ffprobe"
                ),
                patch.object(
                    self.annotations,
                    "extract_samples",
                    return_value=([], True),
                ),
                patch.object(self.annotations, "probe_duration", return_value=1.0),
                patch.object(
                    sys,
                    "argv",
                    [
                        "dashcam_annotations.py",
                        "-r",
                        str(root),
                        "--dry-run",
                        "--no-roads",
                        "--no-city",
                    ],
                ),
                contextlib.redirect_stdout(output),
            ):
                rc = self.annotations.main()
        self.assertEqual(rc, 0)
        self.assertIn("videos matched: 1", output.getvalue())

    def test_extract_samples_skips_empty_candidate(self):
        raw = bytearray(32)
        struct.pack_into("<dd", raw, 0, 4102.0173, -7824.26875)
        raw[22:28] = bytes((26, 11, 24, 21, 52, 7))
        with (
            patch.object(
                self.annotations,
                "extract_track",
                side_effect=[bytes(32), bytes(raw)],
            ) as extract_track,
            patch.object(
                self.annotations,
                "probe_packet_times",
                side_effect=[[0.0], [0.0]],
            ),
        ):
            samples, has_track = self.annotations.extract_samples(
                Path("clip.mp4"), "ffmpeg", "ffprobe"
            )
        self.assertTrue(has_track)
        self.assertEqual(len(samples), 1)
        self.assertEqual(extract_track.call_count, 2)

    def test_road_clears_after_gap_blanks(self):
        namer = object.__new__(self.annotations.RoadNamer)
        namer.batch_size = 1000
        namer.states = {"VA"}
        namer.lookup_many = lambda batch: {row[0]: "US 1" for row in batch}
        timeline = [
            {
                "offset": index,
                "state": "Virginia",
                "county": "Arlington County",
                "lat": 38.88,
                "lon": -77.10,
            }
            for index in range(3)
        ]
        timeline.extend(
            {"offset": index, "state": self.annotations.NO_GPS}
            for index in range(3, 6)
        )
        timeline.append(
            {
                "offset": 6,
                "state": "Virginia",
                "county": "Arlington County",
                "lat": 38.88,
                "lon": -77.10,
            }
        )
        events = namer.annotate(timeline)
        self.assertEqual(events, [{"offset": 2, "road": "US 1"}])
        self.assertEqual(timeline[-1]["road"], "")

    def test_shift_ass_event_clamps_to_clip_end(self):
        line = "Dialogue: 0,0:00:01.00,0:00:03.00,Label,,0,0,0,,Road"
        shifted = self.extract.shift_ass_event(line, 0, 200)
        self.assertIn("0:00:02.00", shifted)
        self.assertNotIn("0:00:03.00", shifted)
        self.assertIsNone(self.extract.shift_ass_event(line, 200, 200))

    def test_merge_sidecars_does_not_overlap_join(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            files = []
            sidecars = {}
            for name in ("a.mp4", "b.mp4"):
                path = root / name
                path.write_bytes(b"")
                sidecar = root / f"{name[:-4]}.ass"
                sidecar.write_text(
                    "[Events]\n"
                    "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
                    "Dialogue: 0,0:00:00.00,0:00:05.00,Label,,0,0,0,,A\n",
                    encoding="utf-8",
                )
                files.append((name, path))
                sidecars[name] = {".ass": sidecar}
            with patch.object(self.extract, "probe_duration", return_value=2.0):
                content = self.extract.merge_sidecars(
                    files, sidecars, ".ass", "ffprobe"
                )
            self.assertEqual(content.count("Dialogue:"), 2)
            self.assertIn("0:00:02.00", content)
            self.assertNotIn("0:00:03.00", content)

    def test_manifest_matches_resolved_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "clip.mp4"
            source.write_bytes(b"")
            out = root / "trip.mkv"
            files = [("clip.mp4", source)]
            self.extract.write_manifest(out, [1], files)
            self.assertTrue(self.extract.manifest_matches(out, [1], files))
            self.assertFalse(self.extract.manifest_matches(out, [2], files))
            other = root / "other.mp4"
            other.write_bytes(b"")
            self.assertFalse(
                self.extract.manifest_matches(out, [1], [("other.mp4", other)])
            )


    def test_road_abbreviations_apply_to_name_only(self):
        mapping = {
            "boulevard": "Blvd.",
            "memorial": "Mem.",
            "north": "N",
            "northwest": "NW",
            "parkway": "Pkwy.",
        }
        self.assertEqual(
            self.annotations.abbreviate_road_name(
                "Custis Memorial Parkway", mapping
            ),
            "Custis Mem. Pkwy.",
        )
        self.assertEqual(
            self.annotations.abbreviate_road_name("Northwest Boulevard", mapping),
            "NW Blvd.",
        )
        self.assertEqual(
            self.annotations.road_label_for(
                "Langston Boulevard", "US 29", mapping
            ),
            "US 29 · Langston Blvd.",
        )

    def test_road_abbreviation_loader(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "abbreviations.json"
            path.write_text(
                json.dumps({"Street": "St.", "Parkway": "Pkwy."}),
                encoding="utf-8",
            )
            self.assertEqual(
                self.annotations.load_road_abbreviations(path),
                {"street": "St.", "parkway": "Pkwy."},
            )
            path.write_text("[]", encoding="utf-8")
            with self.assertRaises(RuntimeError):
                self.annotations.load_road_abbreviations(path)

    def test_decode_uses_packet_times(self):
        record = bytearray(32)
        struct.pack_into("<dd", record, 0, 4102.0173, -7824.26875)
        struct.pack_into("<H", record, 20, 52)
        record[22:28] = bytes((26, 11, 24, 21, 52, 7))
        samples = self.annotations.decode(bytes(record), [10.25])
        self.assertEqual(samples[0][0], 10.25)


    def test_build_ass_emits_gps_comment(self):
        timeline = [
            {
                "offset": 0,
                "county": "Arlington County",
                "state": "Virginia",
                "road": "US 29 · Langston Blvd.",
                "bearing": "W",
                "lat": 38.881234,
                "lon": -77.102345,
            }
        ]
        content = self.annotations.build_ass(
            timeline, 1.0, [(0.0, 38.881234, -77.102345, "")], gps_comments=True
        )
        self.assertIn(
            "Comment: 0,0:00:00.00,0:00:01.00,Label,,0,0,0,,"
            "lat=38.881234,lon=-77.102345",
            content,
        )

    def test_build_ass_writes_city_county_state_road(self):
        timeline = [
            {
                "offset": 0,
                "city": "Arlington",
                "county": "Arlington County",
                "state": "Virginia",
                "road": "US 29 · Langston Blvd.",
                "bearing": "W",
            }
        ]
        content = self.annotations.build_ass(timeline, 1.0)
        self.assertIn(
            "Label,,0,0,0,,Arlington\\NArlington County\\NVirginia\\N"
            "US 29 · Langston Blvd. (W)",
            content,
        )
        self.assertNotIn("Comment:", content)

    def test_annotate_cities_uses_sidecar_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cities.csv"
            path.write_text(
                "city,state_id,state_name,county_name,lat,lng,population,incorporated\n"
                "Arlington,VA,Virginia,Arlington,38.88,-77.10,238000,TRUE\n"
                "Washington,DC,District of Columbia,District of Columbia,38.88,-77.04,680000,TRUE\n",
                encoding="utf-8",
            )
            index = self.city_lookup.CityIndex(
                self.city_lookup.load_cities(path)
            )
            timeline = [
                {
                    "state": "Virginia",
                    "lat": 38.88,
                    "lon": -77.05,
                },
                {
                    "state": "Unknown State",
                    "lat": 38.88,
                    "lon": -77.05,
                },
            ]
            self.annotations.annotate_cities(timeline, index)
            self.assertEqual(timeline[0]["city"], "Arlington")
            self.assertEqual(timeline[1]["city"], "")

    def test_ass_time_rounds_to_valid_seconds(self):
        self.assertEqual(self.annotations.ass_time(119.999999), "0:02:00.00")
        self.assertEqual(self.annotations.ass_time(59.999), "0:01:00.00")

    def test_build_ass_allows_blank_city(self):
        timeline = [
            {
                "offset": 0,
                "city": "",
                "county": "Arlington County",
                "state": "Virginia",
                "road": "",
                "bearing": "",
            }
        ]
        content = self.annotations.build_ass(timeline, 1.0)
        self.assertIn(
            "Label,,0,0,0,,\\NArlington County\\NVirginia",
            content,
        )

    def test_build_ass_clamps_to_video_duration(self):
        timeline = [
            {
                "offset": 0,
                "county": "County",
                "state": "State",
                "road": "",
                "bearing": "",
            },
            {
                "offset": 2,
                "county": "County",
                "state": "State",
                "road": "",
                "bearing": "",
            },
        ]
        content = self.annotations.build_ass(timeline, 1.5)
        self.assertIn("0:00:00.00,0:00:01.00", content)
        self.assertEqual(content.count("Dialogue:"), 1)


if __name__ == "__main__":
    unittest.main()
