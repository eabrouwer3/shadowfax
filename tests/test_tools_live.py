"""Live checks against the real public data services. Skipped by default.

Run with:  pytest -m live
They use coordinates and county parcel addresses, so they don't need Nominatim.
"""
import pytest

from app.tools.registry import run_tool

pytestmark = pytest.mark.live

A20 = {"lat": 40.55, "lon": -111.43}  # unincorporated Wasatch County, zone A-20


async def test_parcel_lookup_by_rural_address():
    r = await run_tool("parcel_lookup", {"address": "1144 W Roundy Ln"})
    assert r["parcel"]["apn"] == "00-0015-7466"


async def test_zoning_wasatch():
    r = await run_tool("zoning_lookup", A20)
    assert r["zoning"] == "A-20" and r["ordinance_url"]


async def test_soil():
    r = await run_tool("soil_report", A20)
    assert r.get("map_unit") and r.get("capability_class_nonirrigated")


async def test_flood():
    r = await run_tool("flood_risk", A20)
    assert r.get("flood_zone")


async def test_terrain():
    r = await run_tool("terrain", A20)
    assert 4000 < r["elevation_ft"] < 8000


async def test_parcel_search_picks_county_from_point():
    r = await run_tool("parcel_search", {"lat": 40.64, "lon": -111.28, "min_acres": 5, "limit": 1, "radius_miles": 2})
    assert r["county"] == "Summit County, UT" and r["count"] == 1
