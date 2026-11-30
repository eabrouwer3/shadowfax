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
    """One-shot structured extraction with the subtask model (cheap).

    `schema` is a JSON Schema object; the response is constrained to it.
    Effort and thinking are left at the model defaults.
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
    """One-shot plain-text completion with the subtask model (cheap)."""
    s = get_settings()
    client = get_client()
    message = await client.messages.create(
        model=s.subtask_model,
        max_tokens=max_tokens,
        system=system,
        messages=[{"role": "user", "content": user}],
    )
    return _first_text(message)


RESEARCH_TOOLS = [
    {"type": "web_search_20260209", "name": "web_search", "max_uses": 4},
    {"type": "web_fetch_20260209", "name": "web_fetch", "max_uses": 3},
]


async def research(system: str, prompt: str, *, max_turns: int = 4) -> tuple[str, list[str]]:
    """Answer a question using web search + fetch. Returns (answer_text, source_urls).

    Runs on the agent model at the research effort level. The answer is free
    text; callers structure it with `haiku_json` if they need fields.
    """
    s = get_settings()
    client = get_client()
    messages: list[dict[str, Any]] = [{"role": "user", "content": prompt}]
    text_parts: list[str] = []
    sources: list[str] = []
    for _ in range(max_turns):
        message = await client.beta.messages.create(
            model=s.agent_model,
            max_tokens=16000,
            system=system,
            messages=messages,
            tools=RESEARCH_TOOLS,
            thinking={"type": "adaptive"},
            output_config={"effort": s.research_effort},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
        for block in message.content:
            if block.type == "text":
                text_parts.append(block.text)
                for c in getattr(block, "citations", None) or []:
                    url = getattr(c, "url", None)
                    if url and url not in sources:
                        sources.append(url)
            elif block.type == "web_fetch_tool_result":
                url = getattr(getattr(block, "content", None), "url", None)
                if url and url not in sources:
                    sources.append(url)
        if message.stop_reason == "pause_turn":
            # Server tools paused a long turn; send it back to continue.
            messages.append({"role": "assistant", "content": [b.to_dict(mode="json") for b in message.content]})
            text_parts = []
            continue
        break
    return "".join(text_parts).strip(), sources
