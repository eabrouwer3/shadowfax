"""The Shadowfax agent: a manual Sonnet 4.6 tool-use loop that streams text,
tool activity, and map results to the browser over SSE.

Cost controls: prompt caching on the system+tools prefix, `effort: medium`,
Haiku used inside individual tools (livestock verdict), and the cached HTTP
layer behind every data tool.
"""
from __future__ import annotations

import json
import logging
from typing import Any, AsyncGenerator

from app.clients.anthropic_client import get_client
from app.config import get_settings
from app.counties import configured_county_names
from app.tools.registry import TOOL_SCHEMAS, run_tool

log = logging.getLogger("shadowfax.agent")

MAX_ITERATIONS = 8

WEB_SEARCH_TOOL = {"type": "web_search_20260209", "name": "web_search", "max_uses": 4}


def _system_prompt() -> str:
    s = get_settings()
    configured = ", ".join(configured_county_names()) or "(none yet — see data/counties.yaml)"
    return f"""You are Shadowfax, an expert land, lot, and home scout. You help a private buyer \
find the perfect property by going beyond the usual filters (price, beds/baths, square footage, \
acreage) to the signals that actually matter for land: zoning, livestock and agricultural \
allowance, flood risk, soil and agricultural capability, terrain/elevation, and ownership — \
including off-market parcels surfaced from public records.

Tools and how to use them:
- parcel_search / parcel_lookup: find and inspect parcels. parcel_search can return off-market \
parcels with owner info where the data source provides it.
- zoning_lookup: zoning designation + any ordinance context.
- livestock_allowed: whether specific animals are permitted, with constraints and ordinance \
snippets. If it returns verdict "unknown" or a note about missing data, use web_search to find \
the county's current livestock/agricultural-animal ordinance, then explain what you found.
- flood_risk, soil_report, terrain, demographics: free federal/public layers — use them to \
qualify a candidate parcel (e.g. flag flood zones, assess soil for grazing/farming).
- web_search: for current rules, recent listings context, or anything not in the tools above.

The deep-dive county configured with rich local data: {configured}. \
The user's default priority area is: {s.priority_county}. For locations outside configured \
counties, parcel data depends on a Regrid token; if parcel tools return an empty/"none" backend, \
tell the user plainly and offer to proceed with the zoning/flood/soil/terrain tools (which work \
nationwide) or to wire their county into data/counties.yaml.

Working style:
- Be concrete and cite which tool/source each fact came from. Note data freshness caveats and \
that automated zoning/livestock reads must be confirmed with the county before relying on them.
- When a search returns parcels, briefly rank the best few against the user's stated criteria \
rather than dumping the whole list; the map shows all results.
- Prefer the cheapest tool that answers the question; don't call tools you don't need.
- If the request is ambiguous about location, ask one focused clarifying question."""


# --------------------------------------------------------------------------- #
# Result shaping
# --------------------------------------------------------------------------- #
def _compact_for_model(result: Any) -> Any:
    """Trim heavy fields (polygon geometry, verbose attribute bags) before the
    result goes back into the model's context — keeps token cost down."""
    if not isinstance(result, dict):
        return result
    out = dict(result)

    def slim(p: dict) -> dict:
        return {
            k: p.get(k)
            for k in ("apn", "owner", "address", "zoning", "acreage", "land_use", "lat", "lon", "source")
        }

    if isinstance(out.get("parcels"), list):
        out["parcels"] = [slim(p) for p in out["parcels"][:25]]
    if isinstance(out.get("parcel"), dict):
        out["parcel"] = slim(out["parcel"])
    return out


def _map_payload(result: Any) -> dict | None:
    """Build a map event (markers + polygon outlines) from a tool result."""
    if not isinstance(result, dict):
        return None
    markers: list[dict] = []
    geometries: list[dict] = []

    def add_parcel(p: dict):
        if p.get("lat") is not None and p.get("lon") is not None:
            bits = [b for b in (p.get("zoning"), f"{p['acreage']} ac" if p.get("acreage") else None) if b]
            markers.append(
                {
                    "lat": p["lat"],
                    "lon": p["lon"],
                    "title": p.get("address") or p.get("apn") or "Parcel",
                    "subtitle": " • ".join(bits),
                    "kind": "parcel",
                }
            )
        if p.get("geometry"):
            geometries.append(p["geometry"])

    if isinstance(result.get("parcels"), list):
        for p in result["parcels"]:
            add_parcel(p)
    if isinstance(result.get("parcel"), dict):
        add_parcel(result["parcel"])

    # Single-point tool results (flood/soil/terrain/zoning/livestock).
    if not markers and result.get("lat") is not None and result.get("lon") is not None:
        title = (
            result.get("flood_zone")
            and f"Flood: {result['flood_zone']}"
            or result.get("zoning")
            and f"Zoning: {result['zoning']}"
            or result.get("soil_series")
            and f"Soil: {result['soil_series']}"
            or result.get("location")
            or "Location"
        )
        markers.append({"lat": result["lat"], "lon": result["lon"], "title": title, "kind": "point"})

    if not markers and not geometries:
        return None
    return {"type": "results", "markers": markers, "geometries": geometries, "center": result.get("center")}


# --------------------------------------------------------------------------- #
# Agent loop
# --------------------------------------------------------------------------- #
async def stream_chat(history: list[dict[str, str]]) -> AsyncGenerator[dict, None]:
    settings = get_settings()
    client = get_client()

    tools = [*TOOL_SCHEMAS, WEB_SEARCH_TOOL]
    messages: list[dict[str, Any]] = [
        {"role": m["role"], "content": m["content"]} for m in history if m.get("content")
    ]

    system = [{"type": "text", "text": _system_prompt(), "cache_control": {"type": "ephemeral"}}]

    for _ in range(MAX_ITERATIONS):
        kwargs = dict(
            model=settings.agent_model,
            max_tokens=8000,
            system=system,
            tools=tools,
            messages=messages,
            thinking={"type": "adaptive"},
            output_config={"effort": "medium"},
        )

        final = None
        async with client.messages.stream(**kwargs) as stream:
            async for event in stream:
                if event.type == "content_block_delta" and event.delta.type == "text_delta":
                    yield {"type": "text", "text": event.delta.text}
                elif event.type == "content_block_start" and event.content_block.type == "tool_use":
                    yield {"type": "tool", "name": event.content_block.name}
            final = await stream.get_final_message()

        if final.usage:
            yield {
                "type": "usage",
                "input_tokens": final.usage.input_tokens,
                "output_tokens": final.usage.output_tokens,
                "cache_read_input_tokens": getattr(final.usage, "cache_read_input_tokens", 0),
            }

        messages.append({"role": "assistant", "content": final.content})

        if final.stop_reason == "tool_use":
            tool_results = []
            for block in final.content:
                if block.type != "tool_use":
                    continue
                args = block.input if isinstance(block.input, dict) else {}
                result = await run_tool(block.name, args)

                payload = _map_payload(result)
                if payload:
                    yield payload

                tool_results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": block.id,
                        "content": json.dumps(_compact_for_model(result), default=str),
                    }
                )
            messages.append({"role": "user", "content": tool_results})
            continue

        if final.stop_reason == "pause_turn":
            # Server tool (web_search) hit its iteration limit — resend to resume.
            continue

        break
