"""Geocoding and geometry helpers built on free OpenStreetMap services."""
from __future__ import annotations

import math
from typing import Any

from app.clients.http import request_json

NOMINATIM = "https://nominatim.openstreetmap.org/search"
EARTH_RADIUS_MI = 3958.8
SQFT_PER_ACRE = 43_560.0


async def geocode(query: str) -> dict[str, Any] | None:
    """Resolve a place/address to lat/lon + bounding box. Returns None if not found."""
    results = await request_json(
        NOMINATIM,
        params={"q": query, "format": "jsonv2", "limit": 1, "addressdetails": 1},
        # Geocodes are stable; cache them for a long time.
        ttl=60 * 60 * 24 * 30,
    )
    if not results:
        return None
    r = results[0]
    # Nominatim boundingbox is [south, north, west, east] as strings.
    bb = [float(x) for x in r["boundingbox"]]
    return {
        "lat": float(r["lat"]),
        "lon": float(r["lon"]),
        "display_name": r.get("display_name"),
        "bbox": {"min_lat": bb[0], "max_lat": bb[1], "min_lon": bb[2], "max_lon": bb[3]},
        "address": r.get("address", {}),
    }


def bbox_from_point(lat: float, lon: float, radius_miles: float) -> dict[str, float]:
    """Approximate a lat/lon bounding box for a radius around a point."""
    dlat = radius_miles / 69.0
    # Degrees of longitude shrink with latitude.
    dlon = radius_miles / (69.0 * max(math.cos(math.radians(lat)), 0.01))
    return {
        "min_lat": lat - dlat,
        "max_lat": lat + dlat,
        "min_lon": lon - dlon,
        "max_lon": lon + dlon,
    }


def haversine_miles(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlam = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlam / 2) ** 2
    return EARTH_RADIUS_MI * 2 * math.asin(math.sqrt(a))


def sqft_to_acres(sqft: float) -> float:
    return round(sqft / SQFT_PER_ACRE, 3)
