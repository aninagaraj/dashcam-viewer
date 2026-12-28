"""Offline nearest-city lookup for dashcam annotations."""

from __future__ import annotations

import csv
import math
from collections import namedtuple
from pathlib import Path

EARTH_RADIUS_KM = 6371.0088

City = namedtuple(
    "City",
    "city state_id state_name county_name population incorporated lat lon "
    "radlat radlon coslat",
)


def load_cities(path: Path):
    cities = []
    with Path(path).expanduser().open(newline="", encoding="utf-8-sig") as fh:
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
