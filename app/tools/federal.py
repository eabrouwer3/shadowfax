"""Free federal/public layers: FEMA flood, USDA soil, USGS terrain, Census demographics."""
from __future__ import annotations

import logging
from typing import Any

from app.clients.http import request_json
from app.tools.geo import geocode

log = logging.getLogger("shadowfax.federal")

FEMA_NFHL = "https://hazards.fema.gov/arcgis/rest/services/public/NFHL/MapServer/28/query"
USGS_EPQS = "https://epqs.nationalmap.gov/v1/json"
USDA_SDA = "https://sdmdataaccess.sc.egov.usda.gov/Tabular/post.rest"
FCC_AREA = "https://geo.fcc.gov/api/census/area"
CENSUS_ACS = "https://api.census.gov/data/2022/acs/acs5"


async def _resolve_point(location: str, lat: float | None, lon: float | None):
    if lat is not None and lon is not None:
        return lat, lon, None
    geo = await geocode(location)
    if not geo:
        return None, None, None
    return geo["lat"], geo["lon"], geo["display_name"]


async def flood_risk(
    location: str = "", *, lat: float | None = None, lon: float | None = None
) -> dict[str, Any]:
    """FEMA National Flood Hazard Layer zone for a point."""
    lat, lon, name = await _resolve_point(location, lat, lon)
    if lat is None:
        return {"note": f"Could not geocode '{location}'."}
    params = {
        "geometry": f"{lon},{lat}",
        "geometryType": "esriGeometryPoint",
        "inSR": 4326,
        "spatialRel": "esriSpatialRelIntersects",
        "outFields": "FLD_ZONE,ZONE_SUBTY,SFHA_TF",
        "returnGeometry": "false",
        "f": "json",
    }
    try:
        data = await request_json(FEMA_NFHL, params=params)
    except Exception as e:
        return {"note": f"FEMA lookup failed: {e}", "lat": lat, "lon": lon}
    feats = data.get("features", []) if isinstance(data, dict) else []
    if not feats:
        return {
            "location": name, "lat": lat, "lon": lon,
            "flood_zone": "X (unmapped or minimal hazard)",
            "in_sfha": False,
            "note": "No mapped flood hazard polygon at this point.",
        }
    a = feats[0].get("attributes", {})
    return {
        "location": name, "lat": lat, "lon": lon,
        "flood_zone": a.get("FLD_ZONE"),
        "zone_subtype": a.get("ZONE_SUBTY"),
        "in_sfha": a.get("SFHA_TF") == "T",
    }


async def terrain(
    location: str = "", *, lat: float | None = None, lon: float | None = None
) -> dict[str, Any]:
    """Ground elevation (USGS EPQS) at a point, in feet."""
    lat, lon, name = await _resolve_point(location, lat, lon)
    if lat is None:
        return {"note": f"Could not geocode '{location}'."}
    try:
        data = await request_json(
            USGS_EPQS, params={"x": lon, "y": lat, "units": "Feet", "wkid": 4326, "includeDate": "false"}
        )
        elev = data.get("value") if isinstance(data, dict) else None
        return {"location": name, "lat": lat, "lon": lon, "elevation_ft": elev}
    except Exception as e:
        return {"note": f"Elevation lookup failed: {e}", "lat": lat, "lon": lon}


async def soil_report(
    location: str = "", *, lat: float | None = None, lon: float | None = None
) -> dict[str, Any]:
    """USDA NRCS SSURGO soil summary at a point (series, drainage, ag capability, farmland class)."""
    lat, lon, name = await _resolve_point(location, lat, lon)
    if lat is None:
        return {"note": f"Could not geocode '{location}'."}
    sql = (
        "SELECT TOP 1 mu.muname, c.compname, c.taxorder, c.drainagecl, "
        "c.niccdcd AS capability_class, mu.farmlndcl "
        "FROM SDA_Get_Mukey_from_intersection_with_WktWgs84("
        f"'point({lon} {lat})') AS m "
        "INNER JOIN mapunit mu ON mu.mukey = m.mukey "
        "INNER JOIN component c ON c.mukey = mu.mukey "
        "ORDER BY c.comppct_r DESC"
    )
    try:
        data = await request_json(
            USDA_SDA,
            method="POST",
            json_body={"query": sql, "format": "JSON+COLUMNNAME"},
        )
    except Exception as e:
        return {"note": f"Soil lookup failed: {e}", "lat": lat, "lon": lon}
    table = data.get("Table") if isinstance(data, dict) else None
    if not table or len(table) < 2:
        return {"location": name, "lat": lat, "lon": lon, "note": "No SSURGO soil data at this point."}
    cols, row = table[0], table[1]
    rec = dict(zip(cols, row))
    return {
        "location": name, "lat": lat, "lon": lon,
        "map_unit": rec.get("muname"),
        "soil_series": rec.get("compname"),
        "taxonomic_order": rec.get("taxorder"),
        "drainage_class": rec.get("drainagecl"),
        "ag_capability_class": rec.get("capability_class"),
        "farmland_class": rec.get("farmlndcl"),
    }


async def demographics(location: str) -> dict[str, Any]:
    """County-level population & median household income (Census ACS 5-year)."""
    geo = await geocode(location)
    if not geo:
        return {"note": f"Could not geocode '{location}'."}
    try:
        area = await request_json(
            FCC_AREA, params={"lat": geo["lat"], "lon": geo["lon"], "format": "json"}
        )
        results = area.get("results", [])
        if not results:
            return {"note": "Could not resolve county FIPS.", "location": geo["display_name"]}
        fips = results[0]["county_fips"]  # 5-digit: SS + CCC
        state, county = fips[:2], fips[2:]
        acs = await request_json(
            CENSUS_ACS,
            params={
                "get": "NAME,B01003_001E,B19013_001E,B25077_001E",
                "for": f"county:{county}",
                "in": f"state:{state}",
            },
        )
        cols, row = acs[0], acs[1]
        rec = dict(zip(cols, row))
        return {
            "location": geo["display_name"],
            "county": rec.get("NAME"),
            "population": _to_int(rec.get("B01003_001E")),
            "median_household_income": _to_int(rec.get("B19013_001E")),
            "median_home_value": _to_int(rec.get("B25077_001E")),
        }
    except Exception as e:
        return {"note": f"Demographics lookup failed: {e}", "location": geo["display_name"]}


def _to_int(v: Any) -> int | None:
    try:
        n = int(v)
        return n if n >= 0 else None  # Census uses negatives as null sentinels
    except (TypeError, ValueError):
        return None
