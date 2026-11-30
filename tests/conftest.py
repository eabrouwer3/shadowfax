"""Test setup.

DB-backed tests need a scratch Postgres database, given as TEST_DATABASE_URL.
They are skipped when it isn't set. All tables are truncated between tests.
"""
from __future__ import annotations

import os
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest

TEST_DB = os.environ.get("TEST_DATABASE_URL")


@pytest.fixture(autouse=True)
async def _fresh_http_client():
    """The shared httpx client is bound to an event loop; each test gets its own loop."""
    yield
    from app.clients import http

    await http.aclose()


@pytest.fixture
async def app_client(monkeypatch):
    if not TEST_DB:
        pytest.skip("TEST_DATABASE_URL not set")
    monkeypatch.setenv("DATABASE_URL", TEST_DB)
    monkeypatch.setenv("DEV_LOGIN", "true")
    monkeypatch.setenv("ALLOWED_EMAILS", "a@example.com,b@example.com")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")

    from app.config import get_settings

    get_settings.cache_clear()
    from app import db
    from app.main import app

    await db.init_db()
    await db.require_pool().execute(
        "TRUNCATE households, users, login_tokens, sessions, profiles, profile_changes, "
        "notes, conversations, messages, http_cache CASCADE"
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client
    await db.close_db()
    get_settings.cache_clear()


async def login(client: httpx.AsyncClient, email: str = "a@example.com") -> None:
    r = await client.post("/api/auth/request", json={"email": email})
    link = r.json()["dev_link"]
    r = await client.get(link.replace("http://localhost:8000", ""))
    assert r.status_code == 303
    client.cookies.set("sf_session", r.cookies["sf_session"])


# --------------------------------------------------------------------------- #
# Fake Anthropic streaming client
# --------------------------------------------------------------------------- #
class FakeStream:
    def __init__(self, message):
        self._message = message

    def __aiter__(self):
        return self._events()

    async def _events(self):
        from types import SimpleNamespace

        for block in self._message.content:
            if block.type == "text":
                yield SimpleNamespace(
                    type="content_block_delta", delta=SimpleNamespace(type="text_delta", text=block.text)
                )
            elif block.type == "tool_use":
                yield SimpleNamespace(type="content_block_start", content_block=block)

    async def get_final_message(self):
        return self._message


class FakeAnthropic:
    """Replays scripted assistant turns and records each request."""

    def __init__(self, turns: list[dict[str, Any]]):
        from anthropic.types.beta import BetaMessage

        self.requests: list[dict[str, Any]] = []
        self._turns = [
            BetaMessage.model_validate(
                {
                    "id": f"msg_{i}",
                    "type": "message",
                    "role": "assistant",
                    "model": "fake",
                    "stop_reason": t.get("stop_reason", "end_turn"),
                    "stop_sequence": None,
                    "content": t["content"],
                    "usage": {"input_tokens": 10, "output_tokens": 5},
                }
            )
            for i, t in enumerate(turns)
        ]
        outer = self

        class _Messages:
            @asynccontextmanager
            async def stream(self, **kwargs):
                import copy

                outer.requests.append(copy.deepcopy(kwargs))
                yield FakeStream(outer._turns.pop(0))

        class _Beta:
            messages = _Messages()

        self.beta = _Beta()
