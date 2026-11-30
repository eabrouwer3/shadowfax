import pytest

from app.tools import geo
from app.tools.geo import parse_coords, resolve_location, street_part


def test_parse_coords():
    assert parse_coords("40.38, -111.44") == (40.38, -111.44)
    assert parse_coords("40.38,-111.44") == (40.38, -111.44)
    assert parse_coords("Heber City, UT") is None
    assert parse_coords("95, 10") is None  # latitude out of range


def test_street_part():
    assert street_part("1144 W Roundy Ln, Heber, UT") == "1144 W ROUNDY LN"
    assert street_part("530 W RANCH RD") == "530 W RANCH RD"
    assert street_part("Heber City, UT") is None


async def test_explicit_coordinates_skip_geocoding(monkeypatch):
    async def boom(*a, **k):
        raise AssertionError("should not geocode")

    monkeypatch.setattr(geo, "geocode", boom)
    r = await resolve_location("anything", lat=40.5, lon=-111.4)
    assert (r["lat"], r["lon"], r["source"]) == (40.5, -111.4, "coordinates")
    r = await resolve_location("40.5, -111.4")
    assert r["source"] == "coordinates"


async def test_street_address_uses_county_parcels_and_town_picks_county(monkeypatch):
    seen = {}

    async def fake_geocode(q):
        seen["geocoded"] = q
        return {"lat": 40.64, "lon": -111.28, "display_name": q}

    async def fake_county(lat, lon):
        return {"name": "Summit County, UT", "fips": "49043"}

    async def fake_find(street, county=None):
        seen["street"], seen["county"] = street, county
        return {"apn": "X-1", "address": street, "lat": 40.6, "lon": -111.3}

    monkeypatch.setattr(geo, "geocode", fake_geocode)
    monkeypatch.setattr(geo, "county_for_point", fake_county)
    monkeypatch.setattr("app.tools.parcels.find_parcel_by_address", fake_find)

    r = await resolve_location("100 N Main St, Kamas, UT")
    assert seen == {"geocoded": "Kamas, UT", "street": "100 N MAIN ST", "county": "Summit County, UT"}
    assert r["source"] == "county_parcels" and r["lat"] == 40.6


async def test_street_address_falls_back_to_nominatim(monkeypatch):
    async def fake_find(street, county=None):
        return None

    async def fake_geocode(q):
        return {"lat": 1.0, "lon": 2.0, "display_name": q, "source": "nominatim"}

    monkeypatch.setattr("app.tools.parcels.find_parcel_by_address", fake_find)
    monkeypatch.setattr(geo, "geocode", fake_geocode)
    monkeypatch.setattr(geo, "county_for_point", lambda *a: None)
    r = await resolve_location("9 Nowhere Rd")
    assert r["source"] == "nominatim"


async def test_parcel_address_query_is_escaped(monkeypatch):
    from app.tools import parcels

    captured = {}

    async def fake_query(url, **kwargs):
        captured.update(kwargs)
        return []

    monkeypatch.setattr(parcels, "arcgis_query", fake_query)
    await parcels.find_parcel_by_address("12 O'HARA LN", county="Wasatch County, UT")
    assert captured["where"] == "UPPER(PARCEL_ADD) LIKE '%12 O''HARA LN%'"


@pytest.mark.parametrize("code,expect_city", [("MUNI", True), ("A-20", False)])
async def test_zoning_municipal_points_defer_to_city(monkeypatch, code, expect_city):
    from app.tools import zoning

    async def fake_query(url, **kwargs):
        return [{"properties": {"ZONE_": code, "NAME": "x", "LINK": "http://code"}}]

    async def fake_county_cfg(county, lat=None, lon=None):
        from app.counties import get_county

        return "Wasatch County, UT", get_county("Wasatch County, UT")

    async def fake_reverse(lat, lon):
        return {"city": "Heber City"}

    monkeypatch.setattr(zoning, "arcgis_query", fake_query)
    monkeypatch.setattr(zoning, "county_config_for", fake_county_cfg)
    monkeypatch.setattr(zoning, "reverse_geocode", fake_reverse)
    r = await zoning.zoning_lookup(lat=40.5, lon=-111.4)
    if expect_city:
        assert r["zoning"] is None and r["jurisdiction"] == "city" and r["city"] == "Heber City"
    else:
        assert r["zoning"] == "A-20" and r["ordinance_url"] == "http://code"
