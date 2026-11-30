"""Livestock / agricultural-animal allowance for a location.

1. Look up the zoning at the point (county zoning layer, or the city if the
   point is inside city limits).
2. Use ordinance text from the knowledge base if it has any.
3. Otherwise research the current ordinance on the web, starting from the
   zone's ordinance link when the county provides one.

Researched answers are cached per jurisdiction + zone + animal for 90 days,
since the ordinance is the same for everyone.
"""
from __future__ import annotations

import json
import logging
from typing import Any

from app.clients.anthropic_client import haiku_json, research
from app.db import get_pool
from app.rag.store import search_kb
from app.tools.zoning import zoning_lookup

log = logging.getLogger("shadowfax.livestock")

CACHE_DAYS = 90

_VERDICT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "verdict": {"type": "string", "enum": ["allowed", "conditional", "prohibited", "unknown"]},
        "reasoning": {"type": "string"},
        "constraints": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["verdict", "reasoning", "constraints"],
}

_VERDICT_SYSTEM = (
    "You are a land-use analyst. Decide whether keeping the specified animal is allowed in the given "
    "zone, based ONLY on the provided ordinance text or research notes. Use 'conditional' when it is "
    "allowed with limits (minimum lot size, animal units per acre, setbacks, permits). If the text "
    "doesn't address it, use 'unknown'. List concrete constraints with numbers when present."
)

_RESEARCH_SYSTEM = (
    "You research US zoning and animal-keeping ordinances. Find the CURRENT official rule that "
    "applies, preferring the jurisdiction's own code (municode, municipalcodeonline, ecode360, the "
    "county or city website) over third-party summaries. Report: whether the animal is allowed in "
    "the zone, any minimum lot size, animal-unit or per-acre limits, setbacks from dwellings or "
    "property lines, and permit requirements. Quote the key sentence and give the section number. "
    "Be concise. If you can't find a clear answer, say so."
)


def _cache_key(jurisdiction: str, zone: str | None, animal: str) -> str:
    return "|".join(x.strip().lower() for x in (jurisdiction, zone or "-", animal))


async def _cache_get(key: str) -> dict | None:
    pool = get_pool()
    if pool is None:
        return None
    row = await pool.fetchrow(
        f"SELECT answer FROM ordinance_answers WHERE key = $1 "
        f"AND created_at > now() - interval '{CACHE_DAYS} days'",
        key,
    )
    return row["answer"] if row else None


async def _cache_put(key: str, answer: dict) -> None:
    pool = get_pool()
    if pool is None:
        return
    await pool.execute(
        "INSERT INTO ordinance_answers (key, answer) VALUES ($1, $2) "
        "ON CONFLICT (key) DO UPDATE SET answer = $2, created_at = now()",
        key,
        answer,
    )


async def _research_ordinance(animal: str, z: dict[str, Any]) -> dict[str, Any]:
    if z.get("jurisdiction") == "city":
        where = z.get("city") or f"the city containing {z.get('location')}"
        question = (
            f"Can someone keep {animal} on residential or agricultural property in {where}, "
            f"{z.get('county', '')}? Find that city's zoning map/code and its animal-keeping rules. "
            f"The property is at {z.get('location')} (lat {z.get('lat')}, lon {z.get('lon')})."
        )
    else:
        zone = f"{z.get('zoning')} ({z.get('description')})" if z.get("description") else z.get("zoning")
        question = (
            f"Is keeping {animal} allowed in the {zone} zone of {z.get('jurisdiction') or z.get('county')}? "
        )
        if z.get("ordinance_url"):
            question += f"The county links this zone's ordinance chapter here: {z['ordinance_url']} . "
        question += "Also check the county's general animal / agricultural use regulations."
    text, sources = await research(_RESEARCH_SYSTEM, question)
    if not text:
        return {"verdict": "unknown", "reasoning": "Research found nothing.", "constraints": [], "sources": sources}
    verdict = await haiku_json(
        system=_VERDICT_SYSTEM,
        user=json.dumps({"animal": animal, "zone": z.get("zoning"), "research_notes": text}),
        schema=_VERDICT_SCHEMA,
    )
    return {
        "verdict": verdict.get("verdict", "unknown"),
        "reasoning": verdict.get("reasoning", ""),
        "constraints": verdict.get("constraints", []),
        "research_summary": text[:3000],
        "sources": sources[:8],
    }


async def livestock_allowed(
    location: str = "",
    *,
    animal: str | None = None,
    county: str | None = None,
    lat: float | None = None,
    lon: float | None = None,
) -> dict[str, Any]:
    """Assess whether keeping livestock (optionally a specific `animal`) is allowed."""
    animal = (animal or "livestock").strip()
    z = await zoning_lookup(location, county=county, lat=lat, lon=lon)
    if z.get("lat") is None:
        return {"verdict": "unknown", "animal": animal, "note": z.get("note")}

    result: dict[str, Any] = {
        "location": z.get("location", location),
        "lat": z.get("lat"),
        "lon": z.get("lon"),
        "animal": animal,
        "zoning": z.get("zoning"),
        "zone_name": z.get("description"),
        "jurisdiction": z.get("jurisdiction") or z.get("county"),
        "ordinance_url": z.get("ordinance_url"),
        "caveat": "Automated reading of the ordinance. Confirm with the county or city planning office "
        "before buying.",
    }
    if z.get("city"):
        result["city"] = z["city"]

    # 1. Ordinance text already in the knowledge base.
    hits = await search_kb(
        f"{animal} keeping permitted in zone {z.get('zoning') or ''}: minimum lot size, animal units, setbacks",
        k=5,
        county=z.get("county"),
    )
    if hits:
        verdict = await haiku_json(
            system=_VERDICT_SYSTEM,
            user=json.dumps(
                {"animal": animal, "zone": z.get("zoning"), "excerpts": [h["content"] for h in hits]}
            ),
            schema=_VERDICT_SCHEMA,
        )
        if verdict.get("verdict") not in (None, "unknown"):
            result.update(verdict, sources=sorted({h.get("source") for h in hits if h.get("source")}))
            result["method"] = "knowledge_base"
            return result

    # 2. Cached research, else research now.
    jurisdiction = z.get("city") or z.get("jurisdiction") or z.get("county") or location
    key = _cache_key(jurisdiction, z.get("zoning"), animal)
    cached = await _cache_get(key)
    if cached:
        result.update(cached, method="cached_research")
        return result
    try:
        answer = await _research_ordinance(animal, z)
    except Exception as e:
        log.warning("ordinance research failed: %s", e, exc_info=True)
        result.update(
            verdict="unknown",
            error=f"Ordinance research failed ({e}). Use web_search for the local animal rules.",
        )
        return result
    if answer.get("verdict") != "unknown":
        await _cache_put(key, answer)
    result.update(answer, method="web_research")
    return result
