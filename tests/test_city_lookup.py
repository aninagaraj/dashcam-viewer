import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "city_lookup_poc", ROOT / "tools" / "city_lookup_poc.py"
)
city_lookup = importlib.util.module_from_spec(SPEC)
sys.modules["city_lookup_poc"] = city_lookup
SPEC.loader.exec_module(city_lookup)


class CityLookupTests(unittest.TestCase):
    def test_parse_sidecar_gps_comments_and_annotation(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "clip.ass"
            path.write_text(
                """[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:00.00,0:00:01.00,Label,,0,0,0,,Arlington\\NArlington County\\NVirginia\\NUS 29 · Langston Blvd. (W)
Comment: 0,0:00:00.00,0:00:01.00,Label,,0,0,0,,lat=38.881234,lon=-77.102345
""",
                encoding="utf-8",
            )
            dialogues, comments = city_lookup.parse_sidecar(path)
            self.assertEqual(len(dialogues), 1)
            self.assertEqual(len(comments), 1)
            self.assertEqual(comments[0][1:], (38.881234, -77.102345))
            self.assertEqual(
                city_lookup.sidecar_fields(
                    city_lookup.annotation_at(dialogues, 0)
                ),
                ("Arlington", "Arlington County", "Virginia", "US 29 · Langston Blvd."),
            )

    def test_nearest_city_uses_haversine(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cities.csv"
            path.write_text(
                "city,state_id,state_name,county_name,lat,lng,population,incorporated\n"
                "Arlington,VA,Virginia,Arlington,38.881,-77.102,238000,TRUE\n"
                "Fairfax,VA,Virginia,Fairfax,38.846,-77.306,24000,TRUE\n",
                encoding="utf-8",
            )
            index = city_lookup.CityIndex(city_lookup.load_cities(path))
            city, distance = index.nearest(38.8812, -77.1021)
            self.assertEqual(city.city, "Arlington")
            self.assertLess(distance, 0.1)

    def test_state_constrained_lookup_ignores_cross_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cities.csv"
            path.write_text(
                "city,state_id,state_name,county_name,lat,lng,population,incorporated\n"
                "Arlington,VA,Virginia,Arlington,38.88,-77.10,238000,TRUE\n"
                "Washington,DC,District of Columbia,District of Columbia,38.88,-77.04,680000,TRUE\n",
                encoding="utf-8",
            )
            index = city_lookup.CityIndex(city_lookup.load_cities(path))
            global_city, _ = index.nearest(38.88, -77.05)
            state_city, state_distance = index.nearest(38.88, -77.05, "VA")
            self.assertEqual(global_city.city, "Washington")
            self.assertEqual(state_city.city, "Arlington")
            self.assertGreater(state_distance, 0.1)
            self.assertEqual(index.nearest(38.88, -77.05, "MD"), (None, None))


if __name__ == "__main__":
    unittest.main()
