"""Zoning lookup for a point, via county ArcGIS zoning layers + RAG enrichment."""
from __future__ import annotations

import logging
from typing import Any

from app.tools.geo import county_config_for, resolve_location, reverse_geocode
from app.tools.parcels import arcgis_query, parcel_lookup

log = logging.getLogger("shadowfax.zoning")


async def zoning_lookup(
    location: str = "",
    *,
    county: str | None = None,
    lat: float | None = None,
    lon: float | None = None,
) -> dict[str, Any]:
    """Return the zoning designation at a location, with ordinance context if known."""
    geo = await resolve_location(location, lat=lat, lon=lon, county=county)
    if not geo:
        return {"zoning": None, "note": f"Could not find '{location}'. Try lat/lon or a town name."}

    county, cfg = await county_config_for(county, geo["lat"], geo["lon"])
    result: dict[str, Any] = {
        "location": geo["display_name"],
        "lat": geo["lat"],
        "lon": geo["lon"],
        "county": county,
        "zoning": None,
        "description": None,
        "ordinance_url": None,
        "jurisdiction": None,
        "source": "none",
    }

    # Preferred: a dedicated zoning layer for the county.
    z = (cfg or {}).get("zoning_arcgis", {})
    if z.get("url"):
        fm = z.get("field_map", {})
        try:
            feats = await arcgis_query(
                z["url"], point=(geo["lat"], geo["lon"]), out_fields=z.get("out_fields", "*"), limit=1
            )
        except Exception as e:
            log.warning("zoning layer query failed: %s", e)
            feats = []
            result["note"] = f"County zoning service didn't respond ({e}). Try again or use web_search."
        if feats:
            props = feats[0].get("properties", {}) or {}
            code = props.get(fm.get("zoning")) if fm.get("zoning") else None
            result.update(
                zoning=code,
                description=props.get(fm.get("description")) if fm.get("description") else None,
                ordinance_url=props.get(fm.get("ordinance_url")) if fm.get("ordinance_url") else None,
                source="county_zoning_layer",
            )
            if code and code in z.get("municipal_values", []):
                place = await reverse_geocode(geo["lat"], geo["lon"])
                city = place.get("city")
                result["zoning"] = None
                result["jurisdiction"] = "city"
                result["city"] = city
                where = city or f"a city in {county}"
                result["note"] = (
                    f"This point is inside {where}, so the city sets its zoning, not the county. "
                    f"Use web_search for the {city or 'city'} zoning map and land use code."
                )
            elif code:
                result["jurisdiction"] = f"{county} (unincorporated)"

    # Fallback: the zoning field on the parcel itself (Regrid or counties that have one).
    if not result["zoning"] and result["jurisdiction"] != "city":
        pl = await parcel_lookup(lat=geo["lat"], lon=geo["lon"], county=county)
        parcel = pl.get("parcel")
        if parcel and parcel.get("zoning"):
            result["zoning"] = parcel["zoning"]
            result["source"] = pl.get("backend", "parcel")

    # Enrich with ordinance text from the knowledge base, if available.
    if result["zoning"]:
        try:
            from app.rag.store import search_kb

            hits = await search_kb(f"zoning {result['zoning']} permitted uses {county}", k=3, county=county)
            if hits:
                result["ordinance_context"] = [h["content"] for h in hits]
        except Exception:
            log.debug("RAG enrichment skipped", exc_info=True)
    elif "note" not in result:
        result["note"] = (
            f"No zoning data source is configured for {county}. Use web_search for the local "
            "zoning map, or add a zoning layer to data/counties.yaml."
        )
    return result
