"""Zoning lookup for a point, via county ArcGIS + RAG enrichment."""
from __future__ import annotations

import logging
from typing import Any

from app.config import get_settings
from app.counties import get_county
from app.tools.geo import geocode
from app.tools.parcels import arcgis_query, parcel_lookup

log = logging.getLogger("shadowfax.zoning")


async def zoning_lookup(location: str, *, county: str | None = None) -> dict[str, Any]:
    """Return the zoning designation at a location, with ordinance context if known."""
    settings = get_settings()
    geo = await geocode(location)
    if not geo:
        return {"zoning": None, "note": f"Could not geocode '{location}'."}

    cfg = get_county(county or settings.priority_county)
    zoning_code: str | None = None
    description: str | None = None
    source = "none"

    # Preferred: a dedicated zoning layer for the deep-dive county.
    if cfg and cfg.get("zoning_arcgis", {}).get("url"):
        z = cfg["zoning_arcgis"]
        fm = z.get("field_map", {})
        feats = await arcgis_query(
            z["url"], point=(geo["lat"], geo["lon"]), out_fields=z.get("out_fields", "*"), limit=1
        )
        if feats:
            props = feats[0].get("properties", {}) or {}
            zoning_code = props.get(fm.get("zoning")) if fm.get("zoning") else None
            description = props.get(fm.get("description")) if fm.get("description") else None
            source = "county_zoning_layer"

    # Fallback: the zoning field on the parcel itself.
    if not zoning_code:
        pl = await parcel_lookup(address=location, county=county)
        parcel = pl.get("parcel")
        if parcel and parcel.get("zoning"):
            zoning_code = parcel["zoning"]
            source = pl.get("backend", "parcel")

    result: dict[str, Any] = {
        "location": geo["display_name"],
        "lat": geo["lat"],
        "lon": geo["lon"],
        "zoning": zoning_code,
        "description": description,
        "source": source,
    }

    # Enrich with ordinance text from the knowledge base, if available.
    if zoning_code:
        try:
            from app.rag.store import search_kb

            hits = await search_kb(
                f"zoning {zoning_code} permitted uses {county or settings.priority_county}", k=3
            )
            if hits:
                result["ordinance_context"] = [h["content"] for h in hits]
        except Exception:
            log.debug("RAG enrichment skipped", exc_info=True)

    if not zoning_code:
        result["note"] = (
            "No zoning layer configured for this area. Add one to data/counties.yaml "
            "or rely on the web_search tool for local ordinances."
        )
    return result
