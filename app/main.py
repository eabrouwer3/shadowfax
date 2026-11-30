"""FastAPI entrypoint: auth, chat, memory APIs and the static web app."""
from __future__ import annotations

import json
import logging
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, EmailStr, ValidationError

from app import auth
from app.auth import SESSION_COOKIE, CurrentUser, current_user
from app.config import get_settings
from app.db import close_db, get_pool, init_db
from app.memory import store
from app.memory.profile import compact

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("shadowfax")

WEB_DIR = Path(__file__).resolve().parent.parent / "web"


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    yield
    await close_db()


app = FastAPI(title="Shadowfax", lifespan=lifespan)


@app.get("/health")
async def health() -> dict:
    s = get_settings()
    return {
        "status": "ok",
        "has_db": get_pool() is not None,
        "anthropic": bool(s.anthropic_api_key),
        "email": bool(s.resend_api_key),
        "regrid": bool(s.regrid_api_token),
        "agent_model": s.agent_model,
        "priority_county": s.priority_county,
    }


# --------------------------------------------------------------------------- #
# Auth
# --------------------------------------------------------------------------- #
class LoginRequest(BaseModel):
    email: EmailStr


@app.post("/api/auth/request")
async def request_login(req: LoginRequest) -> dict:
    if get_pool() is None:
        raise HTTPException(503, "Database not configured")
    email = req.email.lower()
    s = get_settings()
    # Same response whether or not the address is allowed, so the endpoint
    # doesn't reveal who has access.
    if not auth.email_allowed(email):
        log.info("login requested for non-allowed address")
        return {"sent": True}
    token = await auth.create_login_token(email)
    link = auth.login_link(token)
    if s.dev_login:
        return {"sent": False, "dev_link": link}
    try:
        await auth.send_login_email(email, link)
    except RuntimeError as e:
        raise HTTPException(500, str(e)) from e
    return {"sent": True}


@app.get("/auth/verify")
async def verify_login(token: str) -> RedirectResponse:
    session = await auth.redeem_login_token(token) if get_pool() is not None else None
    if session is None:
        return RedirectResponse("/login?error=expired", status_code=303)
    s = get_settings()
    resp = RedirectResponse("/", status_code=303)
    resp.set_cookie(
        SESSION_COOKIE,
        session,
        max_age=s.session_days * 86400,
        httponly=True,
        secure=s.secure_cookies,
        samesite="lax",
    )
    return resp


@app.post("/api/auth/logout")
async def logout(request: Request, response: Response) -> dict:
    await auth.end_session(request.cookies.get(SESSION_COOKIE))
    response.delete_cookie(SESSION_COOKIE)
    return {"ok": True}


@app.get("/api/me")
async def me(user: CurrentUser = Depends(current_user)) -> dict:
    return {"email": user.email, "name": user.name, "household_id": str(user.household_id)}


# --------------------------------------------------------------------------- #
# Conversations + chat
# --------------------------------------------------------------------------- #
def _display_messages(transcript: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Turn the raw API transcript into what the chat UI shows."""
    out: list[dict[str, str]] = []
    for m in transcript:
        if m["role"] == "user" and isinstance(m["content"], str):
            out.append({"role": "user", "content": m["content"]})
        elif m["role"] == "assistant":
            text = "".join(b.get("text", "") for b in m["content"] if b.get("type") == "text")
            if not text:
                continue
            if out and out[-1]["role"] == "assistant":
                out[-1]["content"] += text
            else:
                out.append({"role": "assistant", "content": text})
    return out


@app.get("/api/conversations")
async def conversations(user: CurrentUser = Depends(current_user)) -> list[dict]:
    return await store.list_conversations(user.household_id)


@app.get("/api/conversations/{conversation_id}")
async def conversation(conversation_id: uuid.UUID, user: CurrentUser = Depends(current_user)) -> dict:
    conv = await store.get_conversation(user.household_id, conversation_id)
    if conv is None:
        raise HTTPException(404, "Conversation not found")
    transcript = await store.load_messages(conversation_id)
    return {"id": str(conversation_id), "title": conv["title"], "messages": _display_messages(transcript)}


class RenameRequest(BaseModel):
    title: str


@app.patch("/api/conversations/{conversation_id}")
async def rename(conversation_id: uuid.UUID, req: RenameRequest, user: CurrentUser = Depends(current_user)):
    await store.rename_conversation(user.household_id, conversation_id, req.title)
    return {"ok": True}


@app.delete("/api/conversations/{conversation_id}")
async def delete(conversation_id: uuid.UUID, user: CurrentUser = Depends(current_user)):
    await store.delete_conversation(user.household_id, conversation_id)
    return {"ok": True}


class ChatRequest(BaseModel):
    message: str
    conversation_id: uuid.UUID | None = None


@app.post("/api/chat")
async def chat(req: ChatRequest, user: CurrentUser = Depends(current_user)) -> StreamingResponse:
    from app.agent import stream_chat

    if not req.message.strip():
        raise HTTPException(400, "Empty message")

    async def event_source():
        try:
            async for event in stream_chat(user, req.conversation_id, req.message):
                yield f"data: {json.dumps(event, default=str)}\n\n"
        except Exception as e:  # surface errors to the UI instead of a dead stream
            log.exception("chat stream failed")
            yield f"data: {json.dumps({'type': 'error', 'message': str(e)})}\n\n"
        yield 'data: {"type": "done"}\n\n'

    return StreamingResponse(event_source(), media_type="text/event-stream")


# --------------------------------------------------------------------------- #
# Profile + notes
# --------------------------------------------------------------------------- #
@app.get("/api/profile")
async def get_profile(user: CurrentUser = Depends(current_user)) -> dict:
    data, version = await store.get_profile(user.household_id)
    return {"profile": data, "compact": compact(data), "version": version}


class ProfileReplace(BaseModel):
    profile: dict[str, Any]


@app.put("/api/profile")
async def put_profile(req: ProfileReplace, user: CurrentUser = Depends(current_user)) -> dict:
    try:
        data = await store.replace_profile(user.household_id, req.profile, user_id=user.id)
    except ValidationError as e:
        raise HTTPException(422, e.errors(include_url=False, include_context=False)) from e
    return {"profile": data, "compact": compact(data)}


@app.get("/api/profile/history")
async def history(user: CurrentUser = Depends(current_user)) -> list[dict]:
    return await store.profile_history(user.household_id, None, 50)


@app.get("/api/notes")
async def notes(q: str | None = None, user: CurrentUser = Depends(current_user)) -> list[dict]:
    return await store.search_notes(user.household_id, q, None, 100)


@app.delete("/api/notes/{note_id}")
async def delete_note(note_id: int, user: CurrentUser = Depends(current_user)) -> dict:
    return {"deleted": await store.delete_note(user.household_id, note_id)}


# --------------------------------------------------------------------------- #
# Pages
# --------------------------------------------------------------------------- #
@app.get("/")
async def index(request: Request):
    if await auth.user_for_session(request.cookies.get(SESSION_COOKIE)) is None:
        return RedirectResponse("/login", status_code=303)
    return FileResponse(WEB_DIR / "index.html")


@app.get("/login")
async def login_page() -> FileResponse:
    return FileResponse(WEB_DIR / "login.html")


# Static assets. Mounted last so it doesn't shadow API routes.
if WEB_DIR.exists():
    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")
