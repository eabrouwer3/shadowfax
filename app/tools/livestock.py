"""Livestock / agricultural-animal allowance for a location.

Gathers evidence (zoning code + ordinance snippets from the knowledge base) and
a quick Haiku-classified verdict hint. The agent (Sonnet) makes the final call
and can fall back to web_search when the knowledge base lacks coverage.
"""
from __future__ import annotations

import json
import logging
from typing import Any

from app.clients.anthropic_client import haiku_json
from app.config import get_settings
from app.rag.store import search_kb
from app.tools.zoning import zoning_lookup

log = logging.getLogger("shadowfax.livestock")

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


async def livestock_allowed(
    location: str, *, animal: str | None = None, county: str | None = None
) -> dict[str, Any]:
    """Assess whether keeping livestock (optionally a specific `animal`) is allowed."""
    settings = get_settings()
    county = county or settings.priority_county
    animal = animal or "livestock"

    z = await zoning_lookup(location, county=county)
    zoning_code = z.get("zoning")

    query = (
        f"{animal} keeping permitted in zone {zoning_code or ''} {county}: "
        "minimum lot size, animal units per acre, setbacks, agricultural use"
    )
    hits = await search_kb(query, k=5, county=county)
    snippets = [h["content"] for h in hits]
    sources = sorted({h.get("source") for h in hits if h.get("source")})

    result: dict[str, Any] = {
        "location": z.get("location", location),
        "animal": animal,
        "zoning": zoning_code,
        "county": county,
        "ordinance_snippets": snippets,
        "sources": sources,
    }

    if snippets:
        try:
            verdict = await haiku_json(
                system=(
                    "You are a land-use analyst. Given zoning ordinance excerpts, decide whether "
                    "the specified animal/livestock use is allowed at the given zoning designation. "
                    "Base the verdict ONLY on the excerpts. If they don't address it, use 'unknown'. "
                    "List concrete constraints (lot size, animal units, setbacks) when present."
                ),
                user=json.dumps(
                    {"animal": animal, "zoning": zoning_code, "county": county, "excerpts": snippets}
                ),
                schema=_VERDICT_SCHEMA,
            )
            result.update(
                verdict=verdict.get("verdict", "unknown"),
                reasoning=verdict.get("reasoning", ""),
                constraints=verdict.get("constraints", []),
            )
        except Exception:
            log.warning("livestock verdict classification failed", exc_info=True)
            result["verdict"] = "unknown"
    else:
        result["verdict"] = "unknown"
        result["note"] = (
            "No ordinance text in the knowledge base for this area. Ingest the county's "
            "land-use code (python -m app.rag.ingest ...) or use the web_search tool "
            "for the current livestock/agricultural-animal rules."
        )

    return result
