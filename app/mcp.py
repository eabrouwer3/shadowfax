"""Standalone MCP server exposing Shadowfax's data tools.

Run it so the same parcel/zoning/livestock/flood/soil/terrain/demographics
capabilities are reusable from Claude Desktop or any MCP client:

    python -m app.mcp

The tools share the exact implementations used by the web agent (app/tools),
including the cached HTTP layer and the RAG knowledge base.
"""
from __future__ import annotations

from contextlib import asynccontextmanager

from mcp.server.fastmcp import FastMCP

from app.db import close_db, init_db
from app.tools.registry import run_tool


@asynccontextmanager
async def lifespan(_server):
    await init_db()
    try:
        yield {}
    finally:
        await close_db()


mcp = FastMCP("shadowfax", lifespan=lifespan)


@mcp.tool()
async def parcel_search(
    location: str,
    min_acres: float | None = None,
    max_acres: float | None = None,
    zoning_contains: str | None = None,
    radius_miles: float = 10.0,
    county: str | None = None,
    limit: int = 50,
) -> dict:
    """Search land parcels near a location with optional acreage/zoning filters (incl. off-market)."""
    return await run_tool(
        "parcel_search",
        {
            "location": location,
            "min_acres": min_acres,
            "max_acres": max_acres,
            "zoning_contains": zoning_contains,
            "radius_miles": radius_miles,
            "county": county,
            "limit": limit,
        },
    )


@mcp.tool()
async def parcel_lookup(address: str | None = None, apn: str | None = None, county: str | None = None) -> dict:
    """Look up a single parcel by address, or by APN within a configured county."""
    return await run_tool("parcel_lookup", {"address": address, "apn": apn, "county": county})


@mcp.tool()
async def zoning_lookup(location: str, county: str | None = None) -> dict:
    """Zoning designation (and ordinance context, if known) at a location."""
    return await run_tool("zoning_lookup", {"location": location, "county": county})


@mcp.tool()
async def livestock_allowed(location: str, animal: str | None = None, county: str | None = None) -> dict:
    """Whether keeping livestock / a specific animal is allowed, with constraints and sources."""
    return await run_tool("livestock_allowed", {"location": location, "animal": animal, "county": county})


@mcp.tool()
async def flood_risk(location: str) -> dict:
    """FEMA flood-zone for a location."""
    return await run_tool("flood_risk", {"location": location})


@mcp.tool()
async def soil_report(location: str) -> dict:
    """USDA SSURGO soil summary at a location."""
    return await run_tool("soil_report", {"location": location})


@mcp.tool()
async def terrain(location: str) -> dict:
    """Ground elevation (feet) at a location."""
    return await run_tool("terrain", {"location": location})


@mcp.tool()
async def demographics(location: str) -> dict:
    """County population, median household income, and median home value (Census ACS)."""
    return await run_tool("demographics", {"location": location})


if __name__ == "__main__":
    mcp.run()
