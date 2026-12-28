import csv
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import build_trips_csv as builder


class BuildTripsCsvTests(unittest.TestCase):
    def test_parse_clip_timestamp(self):
        path = Path("REC20260101-081530-12.mp4")
        self.assertEqual(
            builder.parse_clip_timestamp(path),
            datetime(2026, 1, 1, 8, 15, 30),
        )
        with self.assertRaises(ValueError):
            builder.parse_clip_timestamp(Path("clip.mp4"))

    def test_find_rec_clips_is_recursive_and_filters_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            nested = root / "day1"
            nested.mkdir()
            valid = nested / "REC20260101-000000-1.mp4"
            valid.write_bytes(b"")
            (root / "REC20260101-000300-2.mp4").write_bytes(b"")
            (root / "not-a-clip.mp4").write_bytes(b"")
            (root / "REC20260101-000600-3.mp4.ia.mp4").write_bytes(b"")
            self.assertEqual(
                builder.find_rec_clips(root),
                sorted([root / "REC20260101-000300-2.mp4", valid]),
            )

    def test_build_trips_groups_and_calculates_gap(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            names = [
                "REC20260101-000000-1.mp4",
                "REC20260101-000300-2.mp4",
                "REC20260101-000900-3.mp4",
            ]
            for name in names:
                (root / name).write_bytes(b"")
            durations = {names[0]: 180.0, names[1]: 180.0, names[2]: 120.0}
            rows = builder.build_trips(
                root,
                ZoneInfo("UTC"),
                gap_seconds=200,
                duration_probe=lambda path: durations[path.name],
            )

        self.assertEqual(len(rows), 2)
        self.assertEqual(
            rows[0],
            {
                "trip": "1",
                "num_vids": "2",
                "trip_dur": "0 days 00:06:00.000000000",
                "first_vid": "2026-01-01 00:00:00+00:00",
                "first_vid_fname": names[0],
                "last_vid": "2026-01-01 00:03:00+00:00",
                "last_vid_fname": names[1],
                "dow": "Thu",
                "gap_prev_trip": "",
            },
        )
        self.assertEqual(
            rows[1],
            {
                "trip": "2",
                "num_vids": "1",
                "trip_dur": "0 days 00:02:00.000000000",
                "first_vid": "2026-01-01 00:09:00+00:00",
                "first_vid_fname": names[2],
                "last_vid": "2026-01-01 00:09:00+00:00",
                "last_vid_fname": names[2],
                "dow": "Thu",
                "gap_prev_trip": "0 days 00:03:00.000000000",
            },
        )

    def test_gap_boundary_is_strictly_greater_than_limit(self):
        clips = [
            builder.Clip(Path("REC20260101-000000-1.mp4"), datetime(2026, 1, 1, 0, 0, 0), 180.0),
            builder.Clip(Path("REC20260101-000320-2.mp4"), datetime(2026, 1, 1, 0, 3, 20), 180.0),
        ]
        rows = builder.build_trip_rows(clips, ZoneInfo("UTC"), gap_seconds=200)
        self.assertEqual(len(rows), 1)

        clips.append(
            builder.Clip(
                Path("REC20260101-000701-3.mp4"),
                datetime(2026, 1, 1, 0, 7, 1),
                180.0,
            )
        )
        rows = builder.build_trip_rows(clips, ZoneInfo("UTC"), gap_seconds=200)
        self.assertEqual(len(rows), 2)

    def test_ambiguous_fall_back_time_is_rejected(self):
        clips = [
            builder.Clip(
                Path("REC20261101-013000-1.mp4"),
                datetime(2026, 11, 1, 1, 30, 0),
                60.0,
            )
        ]
        with self.assertRaisesRegex(ValueError, "ambiguous local time"):
            builder.build_trip_rows(
                clips,
                ZoneInfo("America/New_York"),
                gap_seconds=200,
            )

    def test_nonexistent_local_time_shifts_forward(self):
        clips = [
            builder.Clip(
                Path("REC20260308-023000-1.mp4"),
                datetime(2026, 3, 8, 2, 30, 0),
                60.0,
            )
        ]
        rows = builder.build_trip_rows(
            clips,
            ZoneInfo("America/New_York"),
            gap_seconds=200,
        )
        self.assertEqual(rows[0]["first_vid"], "2026-03-08 03:30:00-04:00")

    def test_format_timedelta_matches_full_schema(self):
        self.assertEqual(builder.format_timedelta(180.0), "0 days 00:03:00.000000000")
        self.assertEqual(
            builder.format_timedelta(-3600.0),
            "-1 days +23:00:00.000000000",
        )

    def test_no_clips_raises(self):
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(ValueError):
            builder.build_trips(Path(tmp), ZoneInfo("UTC"))

    def test_write_csv_has_full_schema(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "nested" / "trips.csv"
            builder.write_trips_csv(
                [
                    {
                        "trip": "1",
                        "num_vids": "1",
                        "trip_dur": "0 days 00:03:00.000000000",
                        "first_vid": "2026-01-01 00:00:00+00:00",
                        "first_vid_fname": "REC20260101-000000-1.mp4",
                        "last_vid": "2026-01-01 00:00:00+00:00",
                        "last_vid_fname": "REC20260101-000000-1.mp4",
                        "dow": "Thu",
                        "gap_prev_trip": "",
                    }
                ],
                output,
            )
            with output.open(newline="", encoding="utf-8") as handle:
                reader = csv.DictReader(handle)
                self.assertEqual(reader.fieldnames, builder.CSV_COLUMNS)
                rows = list(reader)
            self.assertEqual(len(rows), 1)


if __name__ == "__main__":
    unittest.main()
