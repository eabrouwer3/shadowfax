import json

from tests.conftest import FakeAnthropic, login


def _events(body: str) -> list[dict]:
    return [json.loads(line[5:]) for line in body.split("\n\n") if line.startswith("data:")]


async def test_requires_login(app_client):
    r = await app_client.get("/api/me")
    assert r.status_code == 401
    r = await app_client.get("/", follow_redirects=False)
    assert r.headers["location"] == "/login"


async def test_disallowed_email_cannot_sign_in(app_client):
    r = await app_client.post("/api/auth/request", json={"email": "stranger@example.com"})
    assert r.json() == {"sent": True}  # no link, and no hint either way


async def test_login_token_is_single_use_and_household_is_shared(app_client):
    r = await app_client.post("/api/auth/request", json={"email": "a@example.com"})
    path = r.json()["dev_link"].replace("http://localhost:8000", "")
    assert (await app_client.get(path)).status_code == 303
    again = await app_client.get(path)
    assert again.headers["location"].startswith("/login?error")

    await login(app_client, "a@example.com")
    a = (await app_client.get("/api/me")).json()
    await login(app_client, "b@example.com")
    b = (await app_client.get("/api/me")).json()
    assert a["household_id"] == b["household_id"]


async def test_profile_edit_and_history(app_client):
    await login(app_client)
    prof = (await app_client.get("/api/profile")).json()["profile"]
    prof["goals"]["budget_max_price"] = 800000
    r = await app_client.put("/api/profile", json={"profile": prof})
    assert r.status_code == 200
    assert r.json()["compact"]["goals"]["budget_max_price"] == 800000
    hist = (await app_client.get("/api/profile/history")).json()
    assert hist[0]["path"] == "goals" and hist[0]["source"] == "user"

    prof["finances"]["liquid_savings"] = "a lot"
    assert (await app_client.put("/api/profile", json={"profile": prof})).status_code == 422


async def test_chat_runs_tools_persists_and_replays(app_client, monkeypatch):
    await login(app_client)
    fake = FakeAnthropic(
        [
            {
                "stop_reason": "tool_use",
                "content": [
                    {"type": "text", "text": "Got it, noting that."},
                    {
                        "type": "tool_use",
                        "id": "toolu_1",
                        "name": "profile_update",
                        "input": {
                            "changes": [
                                {"op": "append", "path": "criteria.animals", "value": "pigs"},
                                {"op": "set", "path": "criteria.min_acres", "value": 5},
                            ]
                        },
                    },
                ],
            },
            {"content": [{"type": "text", "text": "Saved: 5+ acres with pigs."}]},
            {"content": [{"type": "text", "text": "You wanted pigs."}]},
        ]
    )
    monkeypatch.setattr("app.specialists.base.get_client", lambda: fake)

    r = await app_client.post("/api/chat", json={"message": "We want 5 acres for pigs"})
    events = _events(r.text)
    conv_id = next(e["id"] for e in events if e["type"] == "conversation")
    assert any(e["type"] == "profile_updated" for e in events)
    assert "".join(e["text"] for e in events if e["type"] == "text").endswith("with pigs.")

    # The profile was written by the tool, and the first request carried a
    # profile snapshot as a mid-conversation system message.
    compact = (await app_client.get("/api/profile")).json()["compact"]
    assert compact["criteria"] == {"animals": ["pigs"], "min_acres": 5}
    first = fake.requests[0]
    assert [m["role"] for m in first["messages"]] == ["user", "system"]
    assert first["fallbacks"] == "default"

    # Second turn replays the saved transcript unchanged and injects a new
    # snapshot because the profile changed.
    r = await app_client.post("/api/chat", json={"message": "What did I want?", "conversation_id": conv_id})
    third = fake.requests[2]["messages"]
    second = fake.requests[1]["messages"]
    assert third[: len(second)] == second  # append-only
    assert [m["role"] for m in third[-2:]] == ["user", "system"]
    assert "pigs" in third[-1]["content"]

    conv = (await app_client.get(f"/api/conversations/{conv_id}")).json()
    assert [m["role"] for m in conv["messages"]] == ["user", "assistant", "user", "assistant"]
    convs = (await app_client.get("/api/conversations")).json()
    assert convs[0]["title"] == "We want 5 acres for pigs"


async def test_dangling_tool_call_is_repaired(app_client, monkeypatch):
    await login(app_client)
    from app.memory import store

    me = (await app_client.get("/api/me")).json()
    import uuid

    hid = uuid.UUID(me["household_id"])
    conv = await store.create_conversation(hid, None, "x")
    await store.append_message(conv, {"role": "user", "content": "hi"})
    await store.append_message(
        conv,
        {"role": "assistant", "content": [{"type": "tool_use", "id": "toolu_x", "name": "note_search", "input": {}}]},
    )
    fake = FakeAnthropic([{"content": [{"type": "text", "text": "ok"}]}])
    monkeypatch.setattr("app.specialists.base.get_client", lambda: fake)
    await app_client.post("/api/chat", json={"message": "again", "conversation_id": str(conv)})
    msgs = fake.requests[0]["messages"]
    assert msgs[2]["content"][0]["tool_use_id"] == "toolu_x"
