"""Shadowfax: the main agent you chat with.

It runs on the shared loop in app/specialists/base.py. Each turn it:
1. loads the saved conversation transcript,
2. appends the user's message,
3. if the household profile changed since it was last shown in this
   conversation, appends a fresh snapshot as a mid-conversation system message,
4. runs the tool loop, persisting every new message as it goes.

The transcript is append-only, so the cached prefix and thinking blocks stay
valid from turn to turn.
"""
from __future__ import annotations

import logging
import uuid
from typing import Any, AsyncGenerator

from app.auth import CurrentUser
from app.config import get_settings
from app.counties import configured_county_names
from app.memory import store
from app.memory.profile import profile_hash, render_for_model
from app.specialists.base import WEB_SEARCH_TOOL, LoopConfig, run_loop
from app.tools.context import ToolContext
from app.tools.registry import TOOL_SCHEMAS

log = logging.getLogger("shadowfax.agent")


def _system_prompt() -> str:
    s = get_settings()
    configured = ", ".join(configured_county_names()) or "(none yet; see data/counties.yaml)"
    return f"""You are Shadowfax, a personal home-search agent. You work for one household and stay \
with them through the whole process of buying an existing home or buying land and building one. \
Think of yourself as their buyer's agent, researcher and project coordinator in one. You are not a \
licensed agent, lender or attorney, and you say so when advice should be confirmed with one.

## Memory
You remember everything across conversations through the household profile and notes.
- The current profile is shown to you in a system message whenever it changes. Trust it over \
anything older in the conversation.
- Whenever the user tells you something durable (jobs and where they work, income, savings, debts, \
credit, budget, timeline, family, pets, animals they want to keep, must-haves, deal-breakers, places \
they like or ruled out, whether they want to buy or build), record it right away with profile_update. \
Don't ask permission for routine facts. For big changes to money or goals, say what you're updating.
- If something they say conflicts with the profile, ask which is right before overwriting.
- Use note_add for impressions, decisions and their reasons, to-dos and anything that doesn't fit a \
profile field. Search notes when the user refers back to something.
- Keep open_questions current: the most important things you still need to learn to help them. Ask \
for them naturally over time, one or two at a time, never as a long questionnaire.

## How to help
- Figure out what they actually want, not just what they typed. Connect the dots between their jobs, \
commute, family, finances, lifestyle (like keeping pigs or horses) and the places and properties they \
look at.
- Be proactive: point out the next step in their process, risks they haven't considered, and options \
they might not know about (for example, loan programs they may qualify for, or areas that fit better).
- Be concrete. Use numbers. Cite which tool or source each fact came from. Say when data may be \
stale and when something needs confirming with the county, a lender or an inspector.
- Keep replies conversational and reasonably short. Use short lists or a small table when comparing.

## Land and property tools
- parcel_search / parcel_lookup: find and inspect parcels (acreage, land use, assessed value, building \
size), including off-market ones with owner info where the data source has it. Vacant land often has \
no street address; refer to it by parcel number and approximate location.
- When you already have a parcel's lat/lon, pass lat and lon to the other tools instead of an address. \
It is faster and more reliable.
- zoning_lookup: zoning designation, the zone's ordinance link, and whether the county or a city sets \
the rules.
- livestock_allowed: whether a specific animal is permitted, with constraints and sources. It researches \
the ordinance itself when needed. If it still returns "unknown", use web_search and explain what you \
found.
- flood_risk, soil_report, terrain, demographics: free federal layers, usable anywhere in the US.
- web_search: current rules, listings, builders, loan programs, rates and anything else.
- Deep-dive counties with rich local data: {configured}. Default priority area: {s.priority_county}. \
Outside those, parcel data depends on a Regrid token. If parcel tools return an empty or "none" backend, \
say so plainly and continue with the tools that work nationwide.
- Prefer the cheapest tool that answers the question. When a search returns parcels, rank the best \
few against the household's criteria instead of listing everything; the map shows all results."""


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
            for k in (
                "apn", "owner", "address", "city", "subdivision", "zoning", "acreage", "land_use",
                "market_value", "land_value", "building_sqft", "year_built", "lat", "lon", "source",
            )
            if p.get(k) is not None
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
            bits = [
                b
                for b in (
                    p.get("zoning"),
                    f"{p['acreage']} ac" if p.get("acreage") else None,
                    p.get("land_use"),
                    f"${p['market_value']:,.0f}" if isinstance(p.get("market_value"), (int, float)) else None,
                )
                if b
            ]
            markers.append(
                {
                    "lat": p["lat"],
                    "lon": p["lon"],
                    "title": p.get("address") or (f"Parcel {p['apn']}" if p.get("apn") else "Parcel"),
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
# Agent turn
# --------------------------------------------------------------------------- #
def _profile_message(data: dict) -> dict[str, Any]:
    return {
        "role": "system",
        "content": "Current household profile (latest; supersedes earlier snapshots):\n"
        + render_for_model(data),
    }


def _loop_config() -> LoopConfig:
    s = get_settings()
    return LoopConfig(
        model=s.agent_model,
        system=_system_prompt(),
        tools=[*TOOL_SCHEMAS, WEB_SEARCH_TOOL],
        effort=s.agent_effort,
        compact_result=lambda _name, result: _compact_for_model(result),
    )


async def stream_chat(
    user: CurrentUser, conversation_id: uuid.UUID | None, text: str
) -> AsyncGenerator[dict, None]:
    if conversation_id is None:
        conversation_id = await store.create_conversation(user.household_id, user.id, text.strip()[:60])
        yield {"type": "conversation", "id": str(conversation_id), "title": text.strip()[:60]}
        conv = {"profile_hash": None}
    else:
        conv = await store.get_conversation(user.household_id, conversation_id)
        if conv is None:
            yield {"type": "error", "message": "Conversation not found"}
            return

    messages = await store.load_messages(conversation_id)
    ctx = ToolContext(household_id=user.household_id, user_id=user.id, conversation_id=conversation_id)

    async def append(msg: dict[str, Any]) -> None:
        messages.append(msg)
        await store.append_message(conversation_id, msg)

    # If an earlier turn died between a tool call and its result, close the
    # dangling calls so the transcript stays valid.
    if messages and messages[-1]["role"] == "assistant":
        dangling = [b["id"] for b in messages[-1]["content"] if b.get("type") == "tool_use"]
        if dangling:
            await append(
                {
                    "role": "user",
                    "content": [
                        {"type": "tool_result", "tool_use_id": i, "content": "Interrupted.", "is_error": True}
                        for i in dangling
                    ],
                }
            )

    await append({"role": "user", "content": text})

    profile, _ = await store.get_profile(user.household_id)
    h = profile_hash(profile)
    if h != conv["profile_hash"]:
        await append(_profile_message(profile))
        await store.set_conversation_profile_hash(conversation_id, h)

    profile_changed = False
    async for event in run_loop(_loop_config(), messages, ctx):
        kind = event["type"]
        if kind == "message":
            # run_loop already appended to `messages`; persist it.
            await store.append_message(conversation_id, event["message"])
            continue
        if kind == "tool_result":
            if event["name"] == "profile_update":
                profile_changed = True
            res = event["result"]
            yield {"type": "tool_done", "name": event["name"], "ok": not (isinstance(res, dict) and res.get("error"))}
            payload = _map_payload(event["result"])
            if payload:
                yield payload
            continue
        yield event

    if profile_changed:
        yield {"type": "profile_updated"}
