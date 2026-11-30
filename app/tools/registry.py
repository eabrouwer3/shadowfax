"""Tool registry: JSON-Schema definitions + dispatch map shared by the web agent
and the MCP server.

Two kinds of tools:
- Data tools (parcels, zoning, flood...) are stateless and take only their args.
- Memory tools read or write the household's data and also take a ToolContext.
"""
from __future__ import annotations

import json
import logging
from typing import Any, Awaitable, Callable

from app.tools.federal import demographics, flood_risk, soil_report, terrain
from app.tools.context import ToolContext
from app.tools.geo import resolve_location
from app.tools.livestock import livestock_allowed
from app.tools.memory_tools import MEMORY_DISPATCH, MEMORY_TOOL_SCHEMAS
from app.tools.parcels import parcel_lookup, parcel_search
from app.tools.zoning import zoning_lookup

log = logging.getLogger("shadowfax.tools")

# --------------------------------------------------------------------------- #
# Tool schemas (Anthropic tool-use format)
# --------------------------------------------------------------------------- #
LATLON = {
    "lat": {"type": "number", "description": "Latitude. Pass a parcel's lat/lon when known; it skips geocoding."},
    "lon": {"type": "number", "description": "Longitude."},
}
LOCATION = {
    "type": "string",
    "description": "Street address, town, or 'lat, lon'. Optional when lat/lon are given.",
}

DATA_TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "name": "geocode",
        "description": "Resolve a place name or address to coordinates and a bounding box.",
        "input_schema": {
            "type": "object",
            "properties": {"query": {"type": "string", "description": "Address or place name"}},
            "required": ["query"],
        },
    },
    {
        "name": "parcel_search",
        "description": (
            "Search land parcels around a location with optional acreage and zoning filters. Returns "
            "parcel number, acreage, land use, assessed market value, building size and lat/lon "
            "(vacant land often has no street address). Uses county assessor data for configured "
            "counties (picked automatically from the location), else Regrid if configured."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "location": LOCATION,
                **LATLON,
                "min_acres": {"type": "number"},
                "max_acres": {"type": "number"},
                "zoning_contains": {"type": "string", "description": "Substring of the zoning code, e.g. 'AG'"},
                "radius_miles": {"type": "number", "default": 10},
                "county": {"type": "string", "description": "e.g. 'Wasatch County, UT'. Usually auto-detected."},
                "limit": {"type": "integer", "default": 50},
            },
        },
    },
    {
        "name": "parcel_lookup",
        "description": "Look up a single parcel by street address, by lat/lon, or by APN within a county.",
        "input_schema": {
            "type": "object",
            "properties": {
                "address": {"type": "string"},
                **LATLON,
                "apn": {"type": "string", "description": "Assessor parcel number"},
                "county": {"type": "string"},
            },
        },
    },
    {
        "name": "zoning_lookup",
        "description": (
            "Get the zoning designation at a location, with a link to the zone's ordinance when the "
            "county provides one. Inside city limits it reports which city sets the zoning."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"location": LOCATION, **LATLON, "county": {"type": "string"}},
        },
    },
    {
        "name": "livestock_allowed",
        "description": (
            "Whether keeping a specific animal (pigs, horses, chickens, cattle, goats...) is allowed "
            "at a location. Looks up the zoning, then reads the ordinance (researching it on the web "
            "if needed). Returns a verdict, constraints such as minimum lot size or animals per acre, "
            "and sources. Takes up to a minute the first time for a given zone; cached after that."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "location": LOCATION,
                **LATLON,
                "animal": {"type": "string", "description": "e.g. pigs, horses, chickens, cattle, goats"},
                "county": {"type": "string"},
            },
            "required": ["animal"],
        },
    },
    {
        "name": "flood_risk",
        "description": "FEMA flood zone for a location (whether it's in a Special Flood Hazard Area).",
        "input_schema": {"type": "object", "properties": {"location": LOCATION, **LATLON}},
    },
    {
        "name": "soil_report",
        "description": (
            "USDA soil at a location: soil type, drainage, agricultural capability class (1 best to 8) "
            "with and without irrigation, and farmland class. Useful for gardens, pasture and septic."
        ),
        "input_schema": {"type": "object", "properties": {"location": LOCATION, **LATLON}},
    },
    {
        "name": "terrain",
        "description": "Ground elevation (feet) and approximate slope (%) at a location.",
        "input_schema": {"type": "object", "properties": {"location": LOCATION, **LATLON}},
    },
    {
        "name": "demographics",
        "description": "County population, median household income, median home value and rent (US Census ACS).",
        "input_schema": {"type": "object", "properties": {"location": LOCATION, **LATLON}},
    },
]

TOOL_SCHEMAS: list[dict[str, Any]] = [*MEMORY_TOOL_SCHEMAS, *DATA_TOOL_SCHEMAS]

# --------------------------------------------------------------------------- #
# Dispatch
# --------------------------------------------------------------------------- #
DISPATCH: dict[str, Callable[..., Awaitable[Any]]] = {
    "geocode": lambda query: resolve_location(query),
    "parcel_search": parcel_search,
    "parcel_lookup": parcel_lookup,
    "zoning_lookup": zoning_lookup,
    "livestock_allowed": livestock_allowed,
    "flood_risk": flood_risk,
    "soil_report": soil_report,
    "terrain": terrain,
    "demographics": demographics,
}


CONTEXT_DISPATCH: dict[str, Callable[..., Awaitable[Any]]] = {**MEMORY_DISPATCH}


def _failed(result: Any) -> str | None:
    if isinstance(result, dict) and result.get("error"):
        return str(result["error"])
    return None


async def run_tool(name: str, args: dict[str, Any], ctx: ToolContext | None = None) -> Any:
    result = await _dispatch(name, args, ctx)
    err = _failed(result)
    if err:
        # Tool errors go back to the model; log them too so they show up in Railway.
        log.warning("tool %s failed: %s | args=%s", name, err[:300], json.dumps(args, default=str)[:300])
    return result


async def _dispatch(name: str, args: dict[str, Any], ctx: ToolContext | None) -> Any:
    try:
        if name in CONTEXT_DISPATCH:
            if ctx is None:
                return {"error": f"{name} needs a signed-in household"}
            return await CONTEXT_DISPATCH[name](ctx, **args)
        fn = DISPATCH.get(name)
        if fn is None:
            return {"error": f"Unknown tool: {name}"}
        return await fn(**args)
    except TypeError as e:
        return {"error": f"Bad arguments for {name}: {e}"}
    except Exception as e:  # tools should surface errors, not crash the agent
        return {"error": f"{name} failed: {e}"}
