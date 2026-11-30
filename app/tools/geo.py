"""Location resolution and geometry helpers.

Every location tool goes through `resolve_location`, which tries, in order:
  1. explicit lat/lon arguments,
  2. coordinates written in the text ("40.38, -111.44"),
  3. for street addresses, the configured county's parcel layer (county
     address data finds rural addresses that public geocoders miss),
  4. Nominatim (OpenStreetMap), rate-limited to its 1 request/second policy.
"""
from __future__ import annotations

import asyncio
import math
import re
import time
from typing import Any

from app.clients.http import request_json

NOMINATIM = "https://nominatim.openstreetmap.org/search"
NOMINATIM_REVERSE = "https://nominatim.openstreetmap.org/reverse"
FCC_AREA = "https://geo.fcc.gov/api/census/area"
EARTH_RADIUS_MI = 3958.8
SQFT_PER_ACRE = 43_560.0

_COORDS = re.compile(r"^\s*(-?\d{1,2}(?:\.\d+)?)\s*,\s*(-?\d{1,3}(?:\.\d+)?)\s*$")
# "1144 W Roundy Ln, Heber, UT" -> number + street part before the first comma.
_STREET = re.compile(r"^\s*(\d{1,6})\s+([^,]+?)\s*(?:,|$)")

_nominatim_lock = asyncio.Lock()
_nominatim_last = 0.0


async def _nominatim(url: str, params: dict) -> Any:
    """Call Nominatim, respecting its ~1 request/second policy. Tools run in
    parallel, so calls are serialised. Results are cached for 30 days."""
    global _nominatim_last
    async with _nominatim_lock:
        wait = 1.1 - (time.monotonic() - _nominatim_last)
        if wait > 0:
            await asyncio.sleep(wait)
        try:
            return await request_json(url, params=params, ttl=60 * 60 * 24 * 30, timeout=15)
        finally:
            _nominatim_last = time.monotonic()


async def reverse_geocode(lat: float, lon: float) -> dict[str, Any]:
    """City/town and county names for a point. Empty dict if unknown."""
    try:
        r = await _nominatim(
            NOMINATIM_REVERSE,
            {"lat": round(lat, 5), "lon": round(lon, 5), "format": "jsonv2", "zoom": 14, "addressdetails": 1},
        )
    except Exception:
        return {}
    addr = (r or {}).get("address", {}) if isinstance(r, dict) else {}
    return {
        "city": addr.get("city") or addr.get("town") or addr.get("village") or addr.get("hamlet"),
        "county": addr.get("county"),
        "state": addr.get("state"),
    }


async def geocode(query: str) -> dict[str, Any] | None:
    """Resolve a place/address to lat/lon + bounding box via Nominatim. None if not found."""
    params = {"q": query, "format": "jsonv2", "limit": 1, "addressdetails": 1, "countrycodes": "us"}
    results = await _nominatim(NOMINATIM, params)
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
        "source": "nominatim",
    }


def parse_coords(text: str | None) -> tuple[float, float] | None:
    if not text:
        return None
    m = _COORDS.match(text)
    if not m:
        return None
    lat, lon = float(m.group(1)), float(m.group(2))
    if -90 <= lat <= 90 and -180 <= lon <= 180:
        return lat, lon
    return None


def street_part(text: str | None) -> str | None:
    """'1144 W Roundy Ln, Heber, UT' -> '1144 W ROUNDY LN'. None if not a street address."""
    if not text:
        return None
    m = _STREET.match(text)
    if not m:
        return None
    return f"{m.group(1)} {m.group(2)}".upper()


def _point(lat: float, lon: float, name: str, source: str, radius_deg: float = 0.01) -> dict[str, Any]:
    return {
        "lat": lat,
        "lon": lon,
        "display_name": name,
        "bbox": {
            "min_lat": lat - radius_deg,
            "max_lat": lat + radius_deg,
            "min_lon": lon - radius_deg,
            "max_lon": lon + radius_deg,
        },
        "address": {},
        "source": source,
    }


async def resolve_location(
    location: str | None,
    *,
    lat: float | None = None,
    lon: float | None = None,
    county: str | None = None,
) -> dict[str, Any] | None:
    """Best-effort location resolution. Returns the same shape as `geocode`, or None."""
    if lat is not None and lon is not None:
        return _point(float(lat), float(lon), location or f"{lat}, {lon}", "coordinates")

    coords = parse_coords(location)
    if coords:
        return _point(coords[0], coords[1], location or "", "coordinates")

    if not location:
        return None

    street = street_part(location)
    if street:
        # Imported here to avoid a cycle (parcels imports geo).
        from app.tools.parcels import find_parcel_by_address

        # Use the town part ("Heber, UT") to find which county to search, so a
        # common street name doesn't match in the wrong county.
        search_county = county
        town = location.split(",", 1)[1].strip() if "," in location else ""
        if not search_county and town:
            try:
                place = await geocode(town)
            except Exception:
                place = None
            if place:
                found = await county_for_point(place["lat"], place["lon"])
                search_county = found["name"] if found else None
        parcel = await find_parcel_by_address(street, county=search_county)
        if parcel and parcel.get("lat") is not None:
            name = f"{parcel.get('address') or street} (parcel {parcel.get('apn')})"
            return _point(parcel["lat"], parcel["lon"], name, "county_parcels")

    return await geocode(location)


async def county_for_point(lat: float, lon: float) -> dict[str, str] | None:
    """County + state for a point via the FCC Census Area API (free, no key).

    Returns {"name": "Wasatch County, UT", "fips": "49051"} or None.
    """
    try:
        data = await request_json(
            FCC_AREA,
            params={"lat": round(lat, 5), "lon": round(lon, 5), "format": "json"},
            ttl=60 * 60 * 24 * 90,
        )
    except Exception:
        return None
    results = data.get("results", []) if isinstance(data, dict) else []
    if not results:
        return None
    r = results[0]
    return {"name": f"{r.get('county_name')}, {r.get('state_code')}", "fips": r.get("county_fips")}


async def county_config_for(
    county: str | None, lat: float | None = None, lon: float | None = None
) -> tuple[str | None, dict | None]:
    """Pick the deep-dive county config: explicit name, else the county containing
    the point, else the default priority county. Returns (county_name, config)."""
    from app.config import get_settings
    from app.counties import get_county

    if county:
        return county, get_county(county)
    if lat is not None and lon is not None:
        found = await county_for_point(lat, lon)
        if found:
            return found["name"], get_county(found["name"])
    name = get_settings().priority_county
    return name, get_county(name)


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
