"""FastAPI entrypoint: health, static web app, and the streaming chat endpoint."""
from __future__ import annotations

import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app.config import get_settings
from app.db import close_db, init_db

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("shadowfax")

WEB_DIR = Path(__file__).resolve().parent.parent / "web"


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    yield
    await close_db()


app = FastAPI(title="Shadowfax", lifespan=lifespan)


class ChatMessage(BaseModel):
    role: str
    content: str


class ChatRequest(BaseModel):
    messages: list[ChatMessage]


@app.get("/health")
async def health() -> dict:
    s = get_settings()
    return {
        "status": "ok",
        "has_db": s.has_db,
        "regrid": bool(s.regrid_api_token),
        "embeddings": s.embeddings,
        "priority_county": s.priority_county,
    }


@app.post("/api/chat")
async def chat(req: ChatRequest) -> StreamingResponse:
    # Lazy import so the module graph stays importable even mid-build.
    from app.agent import stream_chat

    history = [m.model_dump() for m in req.messages]

    async def event_source():
        try:
            async for event in stream_chat(history):
                yield f"data: {json.dumps(event)}\n\n"
        except Exception as e:  # surface errors to the UI instead of a dead stream
            log.exception("chat stream failed")
            yield f"data: {json.dumps({'type': 'error', 'message': str(e)})}\n\n"
        yield "data: {\"type\": \"done\"}\n\n"

    return StreamingResponse(event_source(), media_type="text/event-stream")


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(WEB_DIR / "index.html")


# Static assets (app.js, styles.css). Mounted last so it doesn't shadow API routes.
if WEB_DIR.exists():
    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")
