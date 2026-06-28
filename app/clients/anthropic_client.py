"""Anthropic client + cheap Haiku one-shot helpers for subtasks.

The expensive Sonnet agent loop lives in app/agent.py; this module owns the
shared client and the small, structured Haiku calls (filter parsing, ranking,
summarisation) that keep the Sonnet turns focused and cheap.
"""
from __future__ import annotations

import json
import logging
from typing import Any

import anthropic

from app.config import get_settings

log = logging.getLogger("shadowfax.anthropic")

_client: anthropic.AsyncAnthropic | None = None


def get_client() -> anthropic.AsyncAnthropic:
    global _client
    if _client is None:
        _client = anthropic.AsyncAnthropic(api_key=get_settings().anthropic_api_key)
    return _client


def _first_text(message: anthropic.types.Message) -> str:
    for block in message.content:
        if block.type == "text":
            return block.text
    return ""


async def haiku_json(
    system: str,
    user: str,
    schema: dict,
    *,
    max_tokens: int = 2048,
) -> dict[str, Any]:
    """One-shot structured extraction with Haiku 4.5 (cheap).

    `schema` is a JSON Schema object; the response is constrained to it.
    Haiku does not support the effort/thinking params, so they are omitted.
    """
    s = get_settings()
    client = get_client()
    message = await client.messages.create(
        model=s.subtask_model,
        max_tokens=max_tokens,
        system=system,
        messages=[{"role": "user", "content": user}],
        output_config={"format": {"type": "json_schema", "schema": schema}},
    )
    text = _first_text(message)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        log.warning("haiku_json got non-JSON: %s", text[:200])
        return {}


async def haiku_text(system: str, user: str, *, max_tokens: int = 1024) -> str:
    """One-shot plain-text completion with Haiku 4.5 (cheap)."""
    s = get_settings()
    client = get_client()
    message = await client.messages.create(
        model=s.subtask_model,
        max_tokens=max_tokens,
        system=system,
        messages=[{"role": "user", "content": user}],
    )
    return _first_text(message)
