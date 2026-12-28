import csv
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _find_tool(name: str, fallback: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    if Path(fallback).is_file():
        return fallback
    return None


FFMPEG = _find_tool("ffmpeg", "/opt/homebrew/opt/ffmpeg-full/bin/ffmpeg")
FFPROBE = _find_tool("ffprobe", "/opt/homebrew/opt/ffmpeg-full/bin/ffprobe")


def make_clip(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            FFMPEG,
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=64x64:r=10",
            "-t",
            "1",
            "-c:v",
            "mpeg4",
            "-y",
            str(path),
        ],
        check=True,
    )


@unittest.skipUnless(FFMPEG and FFPROBE, "ffmpeg/ffprobe not available")
class MediaIntegrationTests(unittest.TestCase):
    def env(self):
        env = os.environ.copy()
        dirs = {str(Path(FFMPEG).parent), str(Path(FFPROBE).parent)}
        env["PATH"] = os.pathsep.join([*dirs, env.get("PATH", "")])
        return env

    def test_build_trips_csv_cli_with_real_ffprobe(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clips = root / "clips"
            for subdir, name in (
                ("day1", "REC20260101-000000-1.mp4"),
                ("day1", "REC20260101-000300-2.mp4"),
                ("day2", "REC20260101-000900-3.mp4"),
            ):
                make_clip(clips / subdir / name)
            output = root / "trips.csv"
            result = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "tools" / "build_trips_csv.py"),
                    "--repo",
                    str(clips),
                    "--output",
                    str(output),
                    "--timezone",
                    "UTC",
                ],
                capture_output=True,
                text=True,
                env=self.env(),
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            with output.open(newline="", encoding="utf-8") as handle:
                rows = list(csv.DictReader(handle))
        self.assertEqual([row["num_vids"] for row in rows], ["2", "1"])
        self.assertEqual(rows[1]["first_vid_fname"], "REC20260101-000900-3.mp4")
        self.assertTrue(rows[1]["gap_prev_trip"].startswith("0 days 00:05:59"))

    def test_output_name_extension_depends_on_embedded_sidecars(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clips = root / "clips"
            name = "REC20260101-000000-1.mp4"
            make_clip(clips / name)
            trips = root / "trips.csv"
            trips.write_text(
                "trip,num_vids,first_vid_fname,last_vid_fname\n"
                f"1,1,{name},{name}\n",
                encoding="utf-8",
            )
            command = [
                sys.executable,
                str(ROOT / "scripts" / "extract_trips.py"),
                "-t",
                "1",
                "-r",
                str(clips),
                "-c",
                str(trips),
                "-m",
            ]
            output = root / "out"
            result = subprocess.run(
                [*command, "-o", str(output), "--output-name", "drive.mp4"],
                capture_output=True,
                text=True,
                env=self.env(),
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue((output / "drive.mp4").is_file())

            ass_text = (
                ROOT / "examples" / "REC20260101-080000-1.ass"
            ).read_text(encoding="utf-8")
            (clips / f"{name[:-4]}.ass").write_text(ass_text, encoding="utf-8")
            embedded = root / "embedded"
            result = subprocess.run(
                [*command, "-o", str(embedded), "--output-name", "drive.mp4"],
                capture_output=True,
                text=True,
                env=self.env(),
                check=False,
            )
            self.assertEqual(result.returncode, 1)
            self.assertIn("embedded sidecars require an .mkv output", result.stderr)

            separate = root / "separate"
            result = subprocess.run(
                [
                    *command,
                    "-o",
                    str(separate),
                    "--output-name",
                    "drive.mp4",
                    "--separate-sidecar",
                ],
                capture_output=True,
                text=True,
                env=self.env(),
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue((separate / "drive.mp4").is_file())
            self.assertTrue((separate / "drive.ass").is_file())

    def test_extract_trips_merges_nested_clips_and_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clips = root / "clips"
            names = [
                "REC20260101-000000-1.mp4",
                "REC20260101-000300-2.mp4",
            ]
            for name in names:
                make_clip(clips / "day1" / name)
            ass_text = (
                ROOT / "examples" / "REC20260101-080000-1.ass"
            ).read_text(encoding="utf-8")
            for name in names:
                (clips / "day1" / f"{name[:-4]}.ass").write_text(
                    ass_text, encoding="utf-8"
                )
            trips = root / "trips.csv"
            trips.write_text(
                "trip,num_vids,first_vid_fname,last_vid_fname\n"
                f"1,2,{names[0]},{names[1]}\n",
                encoding="utf-8",
            )
            output = root / "out"
            result = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts" / "extract_trips.py"),
                    "-t",
                    "1",
                    "-r",
                    str(clips),
                    "-c",
                    str(trips),
                    "-o",
                    str(output),
                    "-m",
                ],
                capture_output=True,
                text=True,
                env=self.env(),
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            video = output / "trips_1.mkv"
            manifest = output / "trips_1.mkv.dashcam.json"
            self.assertTrue(video.is_file())
            self.assertGreater(video.stat().st_size, 0)
            payload = json.loads(manifest.read_text(encoding="utf-8"))
        self.assertEqual(payload["video"], "trips_1.mkv")
        self.assertEqual(payload["trips"], [1])
        self.assertEqual([item["name"] for item in payload["sources"]], names)


if __name__ == "__main__":
    unittest.main()
