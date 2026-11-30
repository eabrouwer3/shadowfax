"""Parcel search & lookup.

Two backends, chosen automatically:
  * Regrid / Landgrid API  — used when REGRID_API_TOKEN is set (nationwide,
    ownership + zoning, the cleanest path to off-market parcels).
  * County ArcGIS/Esri REST — free per-county data wired in data/counties.yaml.

Both are normalised to the same parcel shape so the agent doesn't care which ran.
"""
from __future__ import annotations

import logging
from typing import Any

from app.config import get_settings
from app.counties import get_county
from app.clients.http import request_json
from app.tools.geo import bbox_from_point, county_config_for, resolve_location, sqft_to_acres

log = logging.getLogger("shadowfax.parcels")

REGRID_BASE = "https://app.regrid.com/api/v2"


# --------------------------------------------------------------------------- #
# Normalisation
# --------------------------------------------------------------------------- #
def _ring_centroid(geometry: dict | None) -> tuple[float | None, float | None]:
    """Rough centroid of a GeoJSON Polygon/MultiPolygon for map pins & distance."""
    if not geometry:
        return None, None
    coords = geometry.get("coordinates")
    if not coords:
        return None, None
    # Drill down to the first linear ring.
    ring = coords
    while ring and isinstance(ring[0], list) and isinstance(ring[0][0], list):
        ring = ring[0]
    try:
        pts = [(float(x), float(y)) for x, y in ring]
    except (TypeError, ValueError):
        return None, None
    if not pts:
        return None, None
    lon = sum(p[0] for p in pts) / len(pts)
    lat = sum(p[1] for p in pts) / len(pts)
    return lat, lon


def _norm(
    *,
    apn: Any = None,
    owner: Any = None,
    address: Any = None,
    zoning: Any = None,
    acreage: Any = None,
    land_use: Any = None,
    geometry: dict | None = None,
    source: str = "",
    extra: dict | None = None,
    details: dict | None = None,
) -> dict[str, Any]:
    lat, lon = _ring_centroid(geometry)
    out = {
        "apn": str(apn) if apn is not None else None,
        "owner": owner,
        "address": address,
        "zoning": zoning,
        "acreage": float(acreage) if _isnum(acreage) else None,
        "land_use": land_use,
        "lat": round(lat, 6) if lat is not None else None,
        "lon": round(lon, 6) if lon is not None else None,
        "geometry": geometry,
        "source": source,
        "extra": extra or {},
    }
    # Optional assessor details (market value, building size...) when the source has them.
    for k, v in (details or {}).items():
        if v not in (None, "", 0):
            out[k] = v
    return out


# Optional assessor fields a county's field_map may provide, beyond the core ones.
DETAIL_FIELDS = ("market_value", "land_value", "building_sqft", "year_built", "city", "subdivision")


def _isnum(v: Any) -> bool:
    try:
        float(v)
        return True
    except (TypeError, ValueError):
        return False


# --------------------------------------------------------------------------- #
# ArcGIS backend
# --------------------------------------------------------------------------- #
async def arcgis_query(
    layer_url: str,
    *,
    where: str = "1=1",
    bbox: dict | None = None,
    point: tuple[float, float] | None = None,
    out_fields: str = "*",
    limit: int = 50,
) -> list[dict]:
    """Query an Esri FeatureServer/MapServer layer, returning GeoJSON features."""
    params: dict[str, Any] = {
        "where": where,
        "outFields": out_fields,
        "f": "geojson",
        "returnGeometry": "true",
        "outSR": 4326,
        "resultRecordCount": limit,
    }
    if bbox:
        params.update(
            {
                "geometry": f"{bbox['min_lon']},{bbox['min_lat']},{bbox['max_lon']},{bbox['max_lat']}",
                "geometryType": "esriGeometryEnvelope",
                "inSR": 4326,
                "spatialRel": "esriSpatialRelIntersects",
            }
        )
    elif point:
        params.update(
            {
                "geometry": f"{point[1]},{point[0]}",  # x=lon, y=lat
                "geometryType": "esriGeometryPoint",
                "inSR": 4326,
                "spatialRel": "esriSpatialRelIntersects",
            }
        )
    data = await request_json(layer_url.rstrip("/") + "/query", params=params)
    return data.get("features", []) if isinstance(data, dict) else []


def _map_arcgis_feature(feature: dict, field_map: dict) -> dict:
    props = feature.get("properties", {}) or {}

    def f(key: str) -> Any:
        col = field_map.get(key)
        return props.get(col) if col else None

    return _norm(
        apn=f("apn"),
        owner=f("owner"),
        address=f("address"),
        zoning=f("zoning"),
        acreage=f("acreage"),
        land_use=f("land_use"),
        geometry=feature.get("geometry"),
        source="county_arcgis",
        extra=props,
        details={k: f(k) for k in DETAIL_FIELDS},
    )


async def find_parcel_by_address(street: str, *, county: str | None = None) -> dict | None:
    """Find a parcel by street address in the county's parcel layer.

    `street` is the number + street part, e.g. '1144 W ROUNDY LN'. County
    assessor data covers rural addresses that public geocoders often miss.
    """
    cfg = get_county(county or get_settings().priority_county)
    arc = (cfg or {}).get("arcgis", {})
    col = arc.get("field_map", {}).get("address")
    if not arc.get("url") or not col:
        return None
    esc = street.upper().replace("'", "''")
    try:
        feats = await arcgis_query(
            arc["url"], where=f"UPPER({col}) LIKE '%{esc}%'", out_fields=arc.get("out_fields", "*"), limit=2
        )
    except Exception:
        log.warning("parcel address search failed for %r", street, exc_info=True)
        return None
    return _map_arcgis_feature(feats[0], arc.get("field_map", {})) if feats else None


# --------------------------------------------------------------------------- #
# Regrid backend
# --------------------------------------------------------------------------- #
def _map_regrid_feature(feature: dict) -> dict:
    props = feature.get("properties", {}) or {}
    fields = props.get("fields", props)  # Regrid nests standardised data under "fields"
    return _norm(
        apn=fields.get("parcelnumb") or fields.get("parcelnumb_no_formatting"),
        owner=fields.get("owner"),
        address=fields.get("address") or fields.get("saddno_saddstr"),
        zoning=fields.get("zoning") or fields.get("zoning_description"),
        acreage=fields.get("ll_gisacre") or fields.get("gisacre") or fields.get("deeded_acres"),
        land_use=fields.get("usedesc") or fields.get("lbcs_activity_desc"),
        geometry=feature.get("geometry"),
        source="regrid",
        extra={k: fields.get(k) for k in ("mailadd", "mail_city", "mail_state2", "mail_zip") if fields.get(k)},
    )


async def _regrid_call(path: str, params: dict, limit: int) -> list[dict]:
    s = get_settings()
    params = {**params, "token": s.regrid_api_token, "limit": limit}
    data = await request_json(f"{REGRID_BASE}/{path}", params=params)
    if not isinstance(data, dict):
        return []
    fc = data.get("parcels") or data  # v2 returns {"parcels": {FeatureCollection}}
    features = fc.get("features", []) if isinstance(fc, dict) else []
    return [_map_regrid_feature(ft) for ft in features]


# --------------------------------------------------------------------------- #
# Public tool functions
# --------------------------------------------------------------------------- #
async def parcel_search(
    location: str = "",
    *,
    min_acres: float | None = None,
    max_acres: float | None = None,
    zoning_contains: str | None = None,
    radius_miles: float = 10.0,
    county: str | None = None,
    limit: int = 50,
    lat: float | None = None,
    lon: float | None = None,
) -> dict[str, Any]:
    """Search parcels near a location with optional acreage/zoning filters.

    `location` is any place/address string; `county` (optional) selects a
    configured deep-dive county for richer field mapping.
    """
    settings = get_settings()
    geo = await resolve_location(location, lat=lat, lon=lon, county=county)
    if not geo:
        return {"parcels": [], "note": f"Could not find '{location}'. Try a town name or lat/lon."}
    bbox = bbox_from_point(geo["lat"], geo["lon"], radius_miles)

    parcels: list[dict] = []
    backend = "none"

    county, cfg = await county_config_for(county, geo["lat"], geo["lon"])
    if cfg and cfg.get("arcgis", {}).get("url"):
        backend = "county_arcgis"
        arc = cfg["arcgis"]
        fm = arc.get("field_map", {})
        where_parts = ["1=1"]
        if min_acres is not None and fm.get("acreage"):
            where_parts.append(f"{fm['acreage']} >= {min_acres}")
        if max_acres is not None and fm.get("acreage"):
            where_parts.append(f"{fm['acreage']} <= {max_acres}")
        if zoning_contains and fm.get("zoning"):
            z = zoning_contains.replace("'", "''").upper()
            where_parts.append(f"UPPER({fm['zoning']}) LIKE '%{z}%'")
        feats = await arcgis_query(
            arc["url"],
            where=" AND ".join(where_parts),
            bbox=bbox,
            out_fields=arc.get("out_fields", "*"),
            limit=limit,
        )
        parcels = [_map_arcgis_feature(ft, fm) for ft in feats]
    elif settings.regrid_api_token:
        backend = "regrid"
        parcels = await _regrid_call(
            "parcels/query",
            {
                "sw_lat": bbox["min_lat"],
                "sw_lon": bbox["min_lon"],
                "ne_lat": bbox["max_lat"],
                "ne_lon": bbox["max_lon"],
            },
            limit,
        )
        # Regrid doesn't filter on acreage/zoning server-side here; filter locally.
        parcels = _post_filter(parcels, min_acres, max_acres, zoning_contains)

    return {
        "backend": backend,
        "county": county,
        "center": {"lat": geo["lat"], "lon": geo["lon"], "name": geo["display_name"]},
        "count": len(parcels),
        "parcels": parcels[:limit],
        "note": _backend_note(backend),
    }


async def parcel_lookup(
    *,
    address: str | None = None,
    apn: str | None = None,
    county: str | None = None,
    lat: float | None = None,
    lon: float | None = None,
) -> dict[str, Any]:
    """Look up a single parcel by address (or APN within a configured county)."""
    settings = get_settings()
    cfg = get_county(county or settings.priority_county)

    if apn and cfg and cfg.get("arcgis", {}).get("url"):
        arc = cfg["arcgis"]
        fm = arc.get("field_map", {})
        if fm.get("apn"):
            esc = apn.replace("'", "''")
            feats = await arcgis_query(
                arc["url"], where=f"{fm['apn']} = '{esc}'", out_fields=arc.get("out_fields", "*"), limit=1
            )
            if feats:
                return {"parcel": _map_arcgis_feature(feats[0], fm), "backend": "county_arcgis"}

    if address or (lat is not None and lon is not None):
        geo = await resolve_location(address, lat=lat, lon=lon, county=county)
        if not geo:
            return {"parcel": None, "note": f"Could not find '{address}'. Try lat/lon or the APN."}
        pt = (geo["lat"], geo["lon"])
        county, cfg = await county_config_for(county, *pt)
        if settings.regrid_api_token:
            res = await _regrid_call("parcels/point", {"lat": pt[0], "lon": pt[1]}, 1)
            if res:
                return {"parcel": res[0], "backend": "regrid"}
        if cfg and cfg.get("arcgis", {}).get("url"):
            arc = cfg["arcgis"]
            feats = await arcgis_query(arc["url"], point=pt, out_fields=arc.get("out_fields", "*"), limit=1)
            if feats:
                return {"parcel": _map_arcgis_feature(feats[0], arc.get("field_map", {})), "backend": "county_arcgis"}

    return {"parcel": None, "note": "No parcel backend available for this query."}


def _post_filter(parcels, min_acres, max_acres, zoning_contains):
    out = []
    for p in parcels:
        if min_acres is not None and (p["acreage"] is None or p["acreage"] < min_acres):
            continue
        if max_acres is not None and (p["acreage"] is None or p["acreage"] > max_acres):
            continue
        if zoning_contains and (not p["zoning"] or zoning_contains.lower() not in str(p["zoning"]).lower()):
            continue
        out.append(p)
    return out


def _backend_note(backend: str) -> str:
    if backend == "none":
        return (
            "No parcel backend available. Set REGRID_API_TOKEN for nationwide data, "
            "or add this county's ArcGIS endpoint to data/counties.yaml."
        )
    return ""
