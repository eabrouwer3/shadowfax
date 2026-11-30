"""The shared tool-use loop.

The main chat agent and every specialist run through `run_loop`. It streams
one model turn at a time, executes client tools in parallel, and keeps going
until the model stops asking for tools.

`messages` is appended to in place. Each new message is also yielded as a
`{"type": "message"}` event so callers can persist the transcript exactly as
it was sent. Replaying it unchanged keeps prompt caching and preserved
thinking working.
"""
from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from typing import Any, AsyncGenerator, Callable

from app.clients.anthropic_client import get_client
from app.tools.context import ToolContext
from app.tools.registry import run_tool

log = logging.getLogger("shadowfax.loop")

WEB_SEARCH_TOOL = {"type": "web_search_20260209", "name": "web_search", "max_uses": 5}
FALLBACK_BETA = "server-side-fallback-2026-07-01"


@dataclass
class LoopConfig:
    model: str
    system: str
    tools: list[dict[str, Any]]
    effort: str = "medium"
    max_tokens: int = 32000
    max_iterations: int = 12
    # Server-side fallback: if the model declines on policy grounds, the API
    # retries the same request on a fallback model it picks per category.
    fallbacks: bool = True
    # Optional hook to shrink a tool result before it goes back to the model.
    compact_result: Callable[[str, Any], Any] | None = None
    extra: dict[str, Any] = field(default_factory=dict)


def _block_dicts(content: list[Any]) -> list[dict[str, Any]]:
    return [b.to_dict(mode="json") for b in content]


async def _run_one(name: str, args: dict, ctx: ToolContext | None) -> Any:
    try:
        return await run_tool(name, args, ctx)
    except Exception as e:  # run_tool already catches, this is a last resort
        log.exception("tool %s crashed", name)
        return {"error": f"{name} failed: {e}"}


async def run_loop(
    cfg: LoopConfig, messages: list[dict[str, Any]], ctx: ToolContext | None
) -> AsyncGenerator[dict[str, Any], None]:
    client = get_client()
    system = [{"type": "text", "text": cfg.system, "cache_control": {"type": "ephemeral"}}]

    for _ in range(cfg.max_iterations):
        kwargs: dict[str, Any] = dict(
            model=cfg.model,
            max_tokens=cfg.max_tokens,
            system=system,
            tools=cfg.tools,
            messages=messages,
            thinking={"type": "adaptive"},
            output_config={"effort": cfg.effort},
            # Cache the conversation so far, so each tool iteration and each
            # new turn only pays full price for what's new.
            cache_control={"type": "ephemeral"},
            **cfg.extra,
        )
        if cfg.fallbacks:
            kwargs["betas"] = [FALLBACK_BETA]
            kwargs["fallbacks"] = "default"

        async with client.beta.messages.stream(**kwargs) as stream:
            async for event in stream:
                if event.type == "content_block_delta" and event.delta.type == "text_delta":
                    yield {"type": "text", "text": event.delta.text}
                elif event.type == "content_block_start" and event.content_block.type in (
                    "tool_use",
                    "server_tool_use",
                ):
                    yield {"type": "tool", "name": event.content_block.name}
            final = await stream.get_final_message()

        if final.usage:
            yield {
                "type": "usage",
                "input_tokens": final.usage.input_tokens,
                "output_tokens": final.usage.output_tokens,
                "cache_read_input_tokens": final.usage.cache_read_input_tokens or 0,
                "cache_creation_input_tokens": final.usage.cache_creation_input_tokens or 0,
            }

        assistant = {"role": "assistant", "content": _block_dicts(final.content)}
        messages.append(assistant)
        yield {"type": "message", "message": assistant}

        if final.stop_reason == "tool_use":
            calls = [b for b in final.content if b.type == "tool_use"]
            results = await asyncio.gather(
                *(_run_one(b.name, b.input if isinstance(b.input, dict) else {}, ctx) for b in calls)
            )
            tool_results = []
            for block, result in zip(calls, results):
                yield {"type": "tool_result", "name": block.name, "input": block.input, "result": result}
                shown = cfg.compact_result(block.name, result) if cfg.compact_result else result
                entry: dict[str, Any] = {
                    "type": "tool_result",
                    "tool_use_id": block.id,
                    "content": json.dumps(shown, default=str),
                }
                if isinstance(result, dict) and "error" in result:
                    entry["is_error"] = True
                tool_results.append(entry)
            # All results go back in a single user message.
            user = {"role": "user", "content": tool_results}
            messages.append(user)
            yield {"type": "message", "message": user}
            continue

        if final.stop_reason == "pause_turn":
            # A server tool (web_search) paused a long turn. Resend to resume.
            continue

        if final.stop_reason == "refusal":
            yield {"type": "text", "text": "\n\n(I can't help with that one. Try asking another way.)"}
        elif final.stop_reason == "max_tokens":
            yield {"type": "text", "text": "\n\n(My reply hit the length limit. Ask me to continue.)"}
        yield {"type": "stop", "reason": final.stop_reason}
        return

    yield {"type": "text", "text": "\n\n(I hit my step limit for this turn. Say 'continue' to keep going.)"}
    yield {"type": "stop", "reason": "max_iterations"}


async def run_to_completion(
    cfg: LoopConfig, prompt: str, ctx: ToolContext | None
) -> tuple[str, list[dict[str, Any]]]:
    """Run a specialist to the end and return (final_text, tool_results)."""
    messages: list[dict[str, Any]] = [{"role": "user", "content": prompt}]
    tool_results: list[dict[str, Any]] = []
    for event in [e async for e in run_loop(cfg, messages, ctx)]:
        if event["type"] == "tool_result":
            tool_results.append(event)
    last = messages[-1]
    text = ""
    if last["role"] == "assistant":
        text = "".join(b.get("text", "") for b in last["content"] if b.get("type") == "text")
    return text, tool_results
