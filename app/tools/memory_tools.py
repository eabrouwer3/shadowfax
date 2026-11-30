"""Tools the agent uses to read and write what it knows about the household."""
from __future__ import annotations

from typing import Any

from app.memory import store
from app.memory.profile import SECTIONS, compact
from app.tools.context import ToolContext

PROFILE_SECTIONS_DOC = (
    "Sections: household (size, kids, pets, schools_matter), people (list: name, relationship, "
    "occupation, employer, work_location, work_arrangement onsite|hybrid|remote, office_days_per_week, "
    "max_commute_minutes, annual_income, income_type), finances (household_annual_income, "
    "monthly_debt_payments, debts list of {kind, balance, monthly_payment, interest_rate}, liquid_savings, "
    "retirement_savings, down_payment_available, down_payment_sources, credit_score_band, "
    "veteran_or_military, first_time_buyer, current_housing {status, monthly_payment, home_value, "
    "mortgage_balance, plan_to_sell, lease_end}, pre_approval), goals (path buy_existing|build|either|"
    "undecided, timeline, target_move_date, budget_max_price, comfortable_monthly_payment, motivations, "
    "long_term_plans), criteria (property_types, min_beds, min_baths, min_sqft, min_acres, max_acres, "
    "animals, land_uses, must_haves, nice_to_haves, deal_breakers), locations (list: name, kind, "
    "status considering|favorite|ruled_out, reasons, notes), journey (track buy|build|undecided, stage, "
    "completed_steps), open_questions. Any section also accepts extra fields for things not listed."
)

MEMORY_TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "name": "profile_get",
        "description": (
            "Read the household profile (everything known about their search). The current profile "
            "is already shown to you in a system message, so call this only to re-check after updates "
            "or to read specific sections."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "sections": {
                    "type": "array",
                    "items": {"type": "string", "enum": SECTIONS},
                    "description": "Limit to these sections; omit for all.",
                }
            },
        },
    },
    {
        "name": "profile_update",
        "description": (
            "Record facts about the household in their profile. Call it whenever the user tells you "
            "something durable about their situation, goals, finances, jobs, locations or criteria, "
            "even in passing. Each change is an op on a dotted path. 'set' replaces a value "
            "(e.g. path 'finances.liquid_savings'), 'append' adds an item to a list "
            "(e.g. path 'criteria.animals', value 'pigs'), and 'remove' deletes a value or, with "
            "a value, removes that item from a list. Use list indexes in paths, e.g. 'people.0.employer'; "
            "to add a person or location, append an object to 'people' or 'locations'. "
            "Numbers must be plain numbers (no $ or commas). " + PROFILE_SECTIONS_DOC
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "changes": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "op": {"type": "string", "enum": ["set", "append", "remove"]},
                            "path": {"type": "string"},
                            "value": {"description": "New value or list item. Omit for remove."},
                            "reason": {
                                "type": "string",
                                "description": "Short note on where this came from, e.g. 'user said'",
                            },
                        },
                        "required": ["op", "path"],
                    },
                }
            },
            "required": ["changes"],
        },
    },
    {
        "name": "profile_history",
        "description": (
            "See past changes to the profile (what changed, when, and why). Use it when the user asks "
            "what they said before, or when values seem to conflict."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "path_prefix": {"type": "string", "description": "e.g. 'finances' or 'goals.budget'"},
                "limit": {"type": "integer", "default": 20},
            },
        },
    },
    {
        "name": "note_add",
        "description": (
            "Save a freeform note for later: impressions of a place or listing, decisions and their "
            "reasons, to-dos, or anything that doesn't fit a profile field. Notes persist across "
            "conversations."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "content": {"type": "string"},
                "tags": {"type": "array", "items": {"type": "string"}, "description": "e.g. ['heber', 'todo']"},
            },
            "required": ["content"],
        },
    },
    {
        "name": "note_search",
        "description": "Search saved notes by text and/or tag. With no arguments, returns the most recent notes.",
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "tag": {"type": "string"},
                "limit": {"type": "integer", "default": 20},
            },
        },
    },
]


async def profile_get(ctx: ToolContext, sections: list[str] | None = None) -> dict:
    data, version = await store.get_profile(ctx.household_id)
    c = compact(data)
    if sections:
        c = {k: v for k, v in c.items() if k in sections}
    return {"profile": c, "version": version}


async def profile_update(ctx: ToolContext, changes: list[dict]) -> dict:
    if not isinstance(changes, list) or not changes:
        return {"error": "changes must be a non-empty list"}
    _, results = await store.update_profile(
        ctx.household_id,
        changes,
        source="agent",
        user_id=ctx.user_id,
        conversation_id=ctx.conversation_id,
    )
    applied = [{"op": r.get("op"), "path": r["path"]} for r in results if "error" not in r]
    errors = [{"path": r.get("path"), "error": r["error"]} for r in results if "error" in r]
    out: dict[str, Any] = {"applied": applied}
    if errors:
        out["errors"] = errors
    return out


async def profile_history(ctx: ToolContext, path_prefix: str | None = None, limit: int = 20) -> dict:
    rows = await store.profile_history(ctx.household_id, path_prefix, min(int(limit), 100))
    return {"changes": rows}


async def note_add(ctx: ToolContext, content: str, tags: list[str] | None = None) -> dict:
    note = await store.add_note(ctx.household_id, content, tags, ctx.conversation_id)
    return {"saved": note}


async def note_search(
    ctx: ToolContext, query: str | None = None, tag: str | None = None, limit: int = 20
) -> dict:
    return {"notes": await store.search_notes(ctx.household_id, query, tag, min(int(limit), 100))}


MEMORY_DISPATCH = {
    "profile_get": profile_get,
    "profile_update": profile_update,
    "profile_history": profile_history,
    "note_add": note_add,
    "note_search": note_search,
}
