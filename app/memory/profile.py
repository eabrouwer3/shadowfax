"""The household profile: everything the agent knows about the search.

The model is deliberately loose. Each section has typed fields for the things
the agent relies on (budget, income, must-haves), but `extra="allow"` lets the
agent record anything else the user brings up without a schema change.

Changes are applied as a list of patch operations and the whole document is
re-validated afterwards, so a bad patch never corrupts the stored profile.
"""
from __future__ import annotations

import copy
import hashlib
import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError


class _Loose(BaseModel):
    model_config = ConfigDict(extra="allow")


class Person(_Loose):
    name: str | None = None
    relationship: str | None = Field(None, description="e.g. me, spouse, partner, parent")
    occupation: str | None = None
    employer: str | None = None
    work_location: str | None = Field(None, description="Address or place of their workplace")
    work_arrangement: Literal["onsite", "hybrid", "remote", "not_working", "other"] | None = None
    office_days_per_week: float | None = None
    max_commute_minutes: int | None = None
    annual_income: float | None = None
    income_type: str | None = Field(None, description="W-2, self-employed, commission, etc.")
    job_stability_notes: str | None = None


class Debt(_Loose):
    kind: str = Field(..., description="car, student, credit card, etc.")
    balance: float | None = None
    monthly_payment: float | None = None
    interest_rate: float | None = None


class CurrentHousing(_Loose):
    status: Literal["rent", "own", "with_family", "other"] | None = None
    monthly_payment: float | None = None
    home_value: float | None = None
    mortgage_balance: float | None = None
    plan_to_sell: bool | None = None
    lease_end: str | None = None


class Finances(_Loose):
    household_annual_income: float | None = None
    monthly_debt_payments: float | None = None
    debts: list[Debt] = Field(default_factory=list)
    liquid_savings: float | None = None
    retirement_savings: float | None = None
    down_payment_available: float | None = None
    down_payment_sources: list[str] = Field(default_factory=list)
    credit_score_band: str | None = Field(None, description="e.g. 760+, 700-759")
    veteran_or_military: bool | None = None
    first_time_buyer: bool | None = None
    current_housing: CurrentHousing = Field(default_factory=CurrentHousing)
    pre_approval: str | None = Field(None, description="Lender, amount, date if pre-approved")


class Goals(_Loose):
    path: Literal["buy_existing", "build", "either", "undecided"] | None = None
    timeline: str | None = None
    target_move_date: str | None = None
    budget_max_price: float | None = None
    comfortable_monthly_payment: float | None = None
    motivations: list[str] = Field(default_factory=list)
    long_term_plans: str | None = None


class Criteria(_Loose):
    property_types: list[str] = Field(default_factory=list, description="house, land, farm, townhome...")
    min_beds: float | None = None
    min_baths: float | None = None
    min_sqft: float | None = None
    min_acres: float | None = None
    max_acres: float | None = None
    animals: list[str] = Field(default_factory=list, description="Animals they want to keep, e.g. pigs")
    land_uses: list[str] = Field(default_factory=list, description="garden, shop, ADU, horses...")
    must_haves: list[str] = Field(default_factory=list)
    nice_to_haves: list[str] = Field(default_factory=list)
    deal_breakers: list[str] = Field(default_factory=list)


class Location(_Loose):
    name: str
    kind: str | None = Field(None, description="city, county, region, neighborhood")
    status: Literal["considering", "favorite", "ruled_out"] = "considering"
    reasons: list[str] = Field(default_factory=list)
    notes: str | None = None


class Household(_Loose):
    size: int | None = None
    kids: list[str] = Field(default_factory=list, description="Ages or notes, e.g. 'age 6'")
    pets: list[str] = Field(default_factory=list)
    schools_matter: bool | None = None
    accessibility_needs: str | None = None


class Journey(_Loose):
    track: Literal["buy", "build", "undecided"] = "undecided"
    stage: str = "getting_started"
    completed_steps: list[str] = Field(default_factory=list)


class Profile(_Loose):
    household: Household = Field(default_factory=Household)
    people: list[Person] = Field(default_factory=list)
    finances: Finances = Field(default_factory=Finances)
    goals: Goals = Field(default_factory=Goals)
    criteria: Criteria = Field(default_factory=Criteria)
    locations: list[Location] = Field(default_factory=list)
    journey: Journey = Field(default_factory=Journey)
    open_questions: list[str] = Field(
        default_factory=list, description="Things the agent still needs to learn"
    )


SECTIONS = list(Profile.model_fields)


# --------------------------------------------------------------------------- #
# Rendering
# --------------------------------------------------------------------------- #
def _prune(value: Any) -> Any:
    """Drop None, empty strings, empty lists and empty dicts recursively."""
    if isinstance(value, dict):
        out = {k: _prune(v) for k, v in value.items()}
        return {k: v for k, v in out.items() if v not in (None, "", [], {})}
    if isinstance(value, list):
        out = [_prune(v) for v in value]
        return [v for v in out if v not in (None, "", [], {})]
    return value


def compact(data: dict) -> dict:
    """The profile with empty fields removed: what the model actually sees."""
    return _prune(Profile.model_validate(data).model_dump(mode="json"))


def render_for_model(data: dict) -> str:
    c = compact(data)
    if not c or c == {"journey": {"track": "undecided", "stage": "getting_started"}}:
        return "(The profile is empty. Nothing is known about this household yet.)"
    return json.dumps(c, indent=1, sort_keys=True)


def profile_hash(data: dict) -> str:
    return hashlib.sha256(json.dumps(compact(data), sort_keys=True).encode()).hexdigest()[:16]


# --------------------------------------------------------------------------- #
# Patching
# --------------------------------------------------------------------------- #
class PatchError(ValueError):
    pass


def _split(path: str) -> list[str | int]:
    if not path or not isinstance(path, str):
        raise PatchError("path is required")
    parts: list[str | int] = []
    for raw in path.strip(".").split("."):
        if raw == "":
            raise PatchError(f"bad path: {path!r}")
        parts.append(int(raw) if raw.lstrip("-").isdigit() else raw)
    if parts and isinstance(parts[0], str) and parts[0] not in SECTIONS:
        raise PatchError(f"unknown section {parts[0]!r}; sections are {', '.join(SECTIONS)}")
    return parts


def _get(container: Any, key: str | int) -> Any:
    if isinstance(container, list):
        if not isinstance(key, int):
            raise PatchError(f"expected a list index, got {key!r}")
        try:
            return container[key]
        except IndexError:
            raise PatchError(f"index {key} out of range") from None
    if isinstance(container, dict):
        return container.get(key)
    raise PatchError(f"cannot descend into {type(container).__name__}")


def _parent(doc: dict, parts: list[str | int], create: bool) -> Any:
    node: Any = doc
    for i, key in enumerate(parts[:-1]):
        nxt = _get(node, key)
        if nxt is None:
            if not create or not isinstance(node, dict):
                raise PatchError(f"path does not exist: {'.'.join(map(str, parts[: i + 1]))}")
            nxt = [] if isinstance(parts[i + 1], int) else {}
            node[key] = nxt
        node = nxt
    return node


def apply_op(doc: dict, op: dict) -> tuple[Any, Any]:
    """Apply one operation in place. Returns (old_value, new_value)."""
    kind = op.get("op", "set")
    parts = _split(op.get("path", ""))
    value = op.get("value")

    if kind == "set":
        parent = _parent(doc, parts, create=True)
        key = parts[-1]
        old = copy.deepcopy(_get(parent, key)) if not (isinstance(parent, list) and key == len(parent)) else None
        if isinstance(parent, list):
            if not isinstance(key, int):
                raise PatchError("list items are addressed by index")
            if key == len(parent):
                parent.append(value)
            else:
                _get(parent, key)
                parent[key] = value
        else:
            parent[key] = value
        return old, value

    if kind == "append":
        parent = _parent(doc, parts, create=True)
        key = parts[-1]
        target = _get(parent, key)
        if target is None:
            target = []
            if isinstance(parent, dict):
                parent[key] = target
        if not isinstance(target, list):
            raise PatchError(f"{op['path']} is not a list")
        if value in target:
            return None, value  # idempotent
        target.append(value)
        return None, value

    if kind == "remove":
        parent = _parent(doc, parts, create=False)
        key = parts[-1]
        if value is not None:
            # Remove a matching item from a list at `path`.
            target = _get(parent, key)
            if not isinstance(target, list):
                raise PatchError(f"{op['path']} is not a list")
            if value not in target:
                raise PatchError(f"{value!r} not found in {op['path']}")
            target.remove(value)
            return value, None
        old = copy.deepcopy(_get(parent, key))
        if isinstance(parent, list):
            parent.pop(key)
        elif isinstance(parent, dict):
            parent.pop(key, None)
        return old, None

    raise PatchError(f"unknown op {kind!r}; use set, append or remove")


def apply_patch(data: dict, ops: list[dict]) -> tuple[dict, list[dict]]:
    """Apply `ops` to a copy of `data`, validate, and return (new_data, applied).

    Ops are applied one at a time. An op that fails, or that would make the
    profile invalid, is skipped and reported; the rest still apply.
    `applied` lists each op with old/new values or an `error`.
    """
    doc = Profile.model_validate(data or {}).model_dump(mode="json")
    results: list[dict] = []
    for op in ops:
        trial = copy.deepcopy(doc)
        try:
            old, new = apply_op(trial, op)
            doc = Profile.model_validate(trial).model_dump(mode="json")
        except PatchError as e:
            results.append({**op, "error": str(e)})
            continue
        except ValidationError as e:
            msgs = "; ".join(f"{'.'.join(map(str, err['loc']))}: {err['msg']}" for err in e.errors()[:3])
            results.append({**op, "error": f"invalid value: {msgs}"})
            continue
        results.append({**op, "old_value": old, "new_value": new})
    return doc, results
