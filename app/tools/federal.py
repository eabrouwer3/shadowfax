"""Free federal/public layers: FEMA flood, USDA soil, USGS terrain, Census demographics."""
from __future__ import annotations

import logging
import math
from typing import Any

import httpx

from app.clients.http import request_json
from app.config import get_settings
from app.tools.geo import county_for_point, resolve_location

log = logging.getLogger("shadowfax.federal")

FEMA_NFHL = "https://hazards.fema.gov/arcgis/rest/services/public/NFHL/MapServer/28/query"
USGS_EPQS = "https://epqs.nationalmap.gov/v1/json"
OPEN_METEO_ELEVATION = "https://api.open-meteo.com/v1/elevation"
USDA_SDA = "https://sdmdataaccess.sc.egov.usda.gov/Tabular/post.rest"
CENSUS_ACS = "https://api.census.gov/data/2024/acs/acs5"

NOT_FOUND = "Could not find '{}'. Pass lat/lon (e.g. from a parcel) or a town name."


async def _resolve_point(location: str, lat: float | None, lon: float | None):
    geo = await resolve_location(location, lat=lat, lon=lon)
    if not geo:
        return None, None, None
    return geo["lat"], geo["lon"], geo["display_name"]


async def flood_risk(
    location: str = "", *, lat: float | None = None, lon: float | None = None
) -> dict[str, Any]:
    """FEMA National Flood Hazard Layer zone for a point."""
    lat, lon, name = await _resolve_point(location, lat, lon)
    if lat is None:
        return {"note": NOT_FOUND.format(location)}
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
        data = await request_json(FEMA_NFHL, params=params, timeout=20)
    except Exception as e:
        return {"error": f"FEMA flood lookup failed: {e}", "lat": lat, "lon": lon}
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
    """Ground elevation (feet) and approximate slope at a point.

    Primary source: Open-Meteo's elevation API (Copernicus 90 m DEM; fast, free).
    Fallback: USGS EPQS, which is accurate but often takes 10+ seconds.
    """
    lat, lon, name = await _resolve_point(location, lat, lon)
    if lat is None:
        return {"note": NOT_FOUND.format(location)}
    # Centre point plus four points ~100 m away, to estimate slope.
    d_lat = 100 / 111_320
    d_lon = 100 / (111_320 * max(math.cos(math.radians(lat)), 0.01))
    pts = [(lat, lon), (lat + d_lat, lon), (lat - d_lat, lon), (lat, lon + d_lon), (lat, lon - d_lon)]
    try:
        data = await request_json(
            OPEN_METEO_ELEVATION,
            params={
                "latitude": ",".join(f"{p[0]:.6f}" for p in pts),
                "longitude": ",".join(f"{p[1]:.6f}" for p in pts),
            },
            timeout=10,
        )
        elev_m = [float(x) for x in data["elevation"]]
        c, n, s_, e, w = elev_m
        rise = math.hypot((n - s_) / 200, (e - w) / 200)  # metres per metre
        return {
            "location": name, "lat": lat, "lon": lon,
            "elevation_ft": round(c * 3.28084),
            "approx_slope_pct": round(rise * 100, 1),
            "source": "Copernicus 90 m DEM via Open-Meteo",
            "note": "Slope is averaged over ~200 m; check a site survey for building pads.",
        }
    except Exception as e:
        log.info("Open-Meteo elevation failed (%s); trying USGS", e)
    try:
        data = await request_json(
            USGS_EPQS,
            params={"x": lon, "y": lat, "units": "Feet", "wkid": 4326, "includeDate": "false"},
            timeout=20,
        )
    except httpx.TimeoutException:
        return {"error": "Elevation services timed out. Try again later.", "lat": lat, "lon": lon}
    except Exception as e:
        return {"error": f"Elevation lookup failed: {e}", "lat": lat, "lon": lon}
    elev = data.get("value") if isinstance(data, dict) else None
    try:
        elev = round(float(elev))
    except (TypeError, ValueError):
        pass
    return {"location": name, "lat": lat, "lon": lon, "elevation_ft": elev, "source": "USGS EPQS"}


async def soil_report(
    location: str = "", *, lat: float | None = None, lon: float | None = None
) -> dict[str, Any]:
    """USDA NRCS SSURGO soil summary at a point (series, drainage, ag capability, farmland class)."""
    lat, lon, name = await _resolve_point(location, lat, lon)
    if lat is None:
        return {"note": NOT_FOUND.format(location)}
    # Capability classes: 1 (best) to 8. nirrcapcl = without irrigation, irrcapcl = irrigated.
    sql = (
        "SELECT TOP 1 mu.muname, c.compname, c.taxorder, c.drainagecl, "
        "c.nirrcapcl, c.irrcapcl, mu.farmlndcl "
        "FROM mapunit mu INNER JOIN component c ON c.mukey = mu.mukey "
        "WHERE mu.mukey IN (SELECT * FROM SDA_Get_Mukey_from_intersection_with_WktWgs84("
        f"'point({lon} {lat})')) "
        "ORDER BY c.comppct_r DESC"
    )
    try:
        data = await request_json(
            USDA_SDA,
            method="POST",
            json_body={"query": sql, "format": "JSON+COLUMNNAME"},
            timeout=20,
        )
    except Exception as e:
        return {"error": f"USDA soil lookup failed: {e}", "lat": lat, "lon": lon}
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
        "capability_class_nonirrigated": rec.get("nirrcapcl"),
        "capability_class_irrigated": rec.get("irrcapcl"),
        "farmland_class": rec.get("farmlndcl"),
        "note": "Capability class runs 1 (fewest limits) to 8; 1-4 suit cultivation, 5-7 grazing.",
    }


async def demographics(
    location: str = "", *, lat: float | None = None, lon: float | None = None
) -> dict[str, Any]:
    """County-level population, income and home value (Census ACS 5-year)."""
    key = get_settings().census_api_key
    if not key:
        return {
            "error": "Census data needs a free API key (CENSUS_API_KEY), which isn't set. "
            "Use web_search for county statistics in the meantime."
        }
    lat, lon, name = await _resolve_point(location, lat, lon)
    if lat is None:
        return {"note": NOT_FOUND.format(location)}
    found = await county_for_point(lat, lon)
    if not found or not found.get("fips"):
        return {"error": "Could not determine the county for this point.", "location": name}
    fips = found["fips"]  # 5-digit: SS + CCC
    try:
        acs = await request_json(
            CENSUS_ACS,
            params={
                "get": "NAME,B01003_001E,B19013_001E,B25077_001E,B25064_001E",
                "for": f"county:{fips[2:]}",
                "in": f"state:{fips[:2]}",
                "key": key,
            },
            timeout=20,
        )
        cols, row = acs[0], acs[1]
    except Exception as e:
        return {"error": f"Census lookup failed: {e}", "location": name}
    rec = dict(zip(cols, row))
    return {
        "location": name,
        "county": rec.get("NAME"),
        "population": _to_int(rec.get("B01003_001E")),
        "median_household_income": _to_int(rec.get("B19013_001E")),
        "median_home_value": _to_int(rec.get("B25077_001E")),
        "median_gross_rent": _to_int(rec.get("B25064_001E")),
        "source": "US Census ACS 5-year (2020-2024)",
    }


def _to_int(v: Any) -> int | None:
    try:
        n = int(v)
        return n if n >= 0 else None  # Census uses negatives as null sentinels
    except (TypeError, ValueError):
        return None
