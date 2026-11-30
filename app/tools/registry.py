"""Tool registry: JSON-Schema definitions + dispatch map shared by the web agent
and the MCP server.

Two kinds of tools:
- Data tools (parcels, zoning, flood...) are stateless and take only their args.
- Memory tools read or write the household's data and also take a ToolContext.
"""
from __future__ import annotations

from typing import Any, Awaitable, Callable

from app.tools.federal import demographics, flood_risk, soil_report, terrain
from app.tools.context import ToolContext
from app.tools.geo import geocode
from app.tools.livestock import livestock_allowed
from app.tools.memory_tools import MEMORY_DISPATCH, MEMORY_TOOL_SCHEMAS
from app.tools.parcels import parcel_lookup, parcel_search
from app.tools.zoning import zoning_lookup

# --------------------------------------------------------------------------- #
# Tool schemas (Anthropic tool-use format)
# --------------------------------------------------------------------------- #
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
            "Search land parcels near a location with optional acreage and zoning filters. "
            "Use for discovery, including off-market parcels (returns ownership where available). "
            "Uses Regrid if configured, otherwise the configured county's ArcGIS data."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "location": {"type": "string", "description": "Place/address to search around"},
                "min_acres": {"type": "number"},
                "max_acres": {"type": "number"},
                "zoning_contains": {"type": "string", "description": "Substring of the zoning code, e.g. 'AG'"},
                "radius_miles": {"type": "number", "default": 10},
                "county": {"type": "string", "description": "Configured county name, optional"},
                "limit": {"type": "integer", "default": 50},
            },
            "required": ["location"],
        },
    },
    {
        "name": "parcel_lookup",
        "description": "Look up a single parcel by street address, or by APN within a configured county.",
        "input_schema": {
            "type": "object",
            "properties": {
                "address": {"type": "string"},
                "apn": {"type": "string", "description": "Assessor parcel number"},
                "county": {"type": "string"},
            },
        },
    },
    {
        "name": "zoning_lookup",
        "description": "Get the zoning designation (and ordinance context, if known) at a location.",
        "input_schema": {
            "type": "object",
            "properties": {
                "location": {"type": "string"},
                "county": {"type": "string"},
            },
            "required": ["location"],
        },
    },
    {
        "name": "livestock_allowed",
        "description": (
            "Assess whether keeping livestock (or a specific animal like horses, chickens, cattle) "
            "is allowed at a location, based on zoning + ordinance text. Returns a verdict, "
            "constraints, and the ordinance snippets used."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "location": {"type": "string"},
                "animal": {"type": "string", "description": "e.g. horses, chickens, cattle, goats"},
                "county": {"type": "string"},
            },
            "required": ["location"],
        },
    },
    {
        "name": "flood_risk",
        "description": "FEMA flood-zone for a location (whether it's in a Special Flood Hazard Area).",
        "input_schema": {
            "type": "object",
            "properties": {"location": {"type": "string"}},
            "required": ["location"],
        },
    },
    {
        "name": "soil_report",
        "description": "USDA SSURGO soil summary at a location: series, drainage, agricultural capability, farmland class.",
        "input_schema": {
            "type": "object",
            "properties": {"location": {"type": "string"}},
            "required": ["location"],
        },
    },
    {
        "name": "terrain",
        "description": "Ground elevation (feet) at a location, from USGS.",
        "input_schema": {
            "type": "object",
            "properties": {"location": {"type": "string"}},
            "required": ["location"],
        },
    },
    {
        "name": "demographics",
        "description": "County population, median household income, and median home value (US Census ACS).",
        "input_schema": {
            "type": "object",
            "properties": {"location": {"type": "string"}},
            "required": ["location"],
        },
    },
]

TOOL_SCHEMAS: list[dict[str, Any]] = [*MEMORY_TOOL_SCHEMAS, *DATA_TOOL_SCHEMAS]

# --------------------------------------------------------------------------- #
# Dispatch
# --------------------------------------------------------------------------- #
DISPATCH: dict[str, Callable[..., Awaitable[Any]]] = {
    "geocode": lambda query: geocode(query),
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


async def run_tool(name: str, args: dict[str, Any], ctx: ToolContext | None = None) -> Any:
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
