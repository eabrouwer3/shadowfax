"""Postgres connection pool + schema bootstrap.

Postgres is required for the agent's memory (households, profiles, notes,
conversations) and for login. Without DATABASE_URL the app still starts so
`/health` can report the problem, but chat and login return 503.
The HTTP cache falls back to memory and RAG is disabled.
"""
from __future__ import annotations

import json
import logging

import asyncpg

from app.config import get_settings

log = logging.getLogger("shadowfax.db")

_pool: asyncpg.Pool | None = None
_has_vector = False

# Core schema. Every statement is idempotent so bootstrap can run on each start.
CORE_SCHEMA = """
CREATE TABLE IF NOT EXISTS http_cache (
    key         TEXT PRIMARY KEY,
    response    JSONB NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS households (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name        TEXT NOT NULL DEFAULT 'Home',
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS users (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    email         TEXT NOT NULL UNIQUE,
    name          TEXT,
    household_id  UUID NOT NULL REFERENCES households(id) ON DELETE CASCADE,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS login_tokens (
    token_hash  TEXT PRIMARY KEY,
    email       TEXT NOT NULL,
    expires_at  TIMESTAMPTZ NOT NULL,
    used_at     TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS sessions (
    token_hash  TEXT PRIMARY KEY,
    user_id     UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at  TIMESTAMPTZ NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS profiles (
    household_id  UUID PRIMARY KEY REFERENCES households(id) ON DELETE CASCADE,
    data          JSONB NOT NULL DEFAULT '{}'::jsonb,
    version       INTEGER NOT NULL DEFAULT 0,
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS profile_changes (
    id               BIGSERIAL PRIMARY KEY,
    household_id     UUID NOT NULL REFERENCES households(id) ON DELETE CASCADE,
    op               TEXT NOT NULL,
    path             TEXT NOT NULL,
    old_value        JSONB,
    new_value        JSONB,
    reason           TEXT,
    source           TEXT NOT NULL,
    user_id          UUID,
    conversation_id  UUID,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS profile_changes_household_idx
    ON profile_changes (household_id, created_at DESC);

CREATE TABLE IF NOT EXISTS notes (
    id               BIGSERIAL PRIMARY KEY,
    household_id     UUID NOT NULL REFERENCES households(id) ON DELETE CASCADE,
    content          TEXT NOT NULL,
    tags             TEXT[] NOT NULL DEFAULT '{}',
    conversation_id  UUID,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS notes_household_idx ON notes (household_id, created_at DESC);

CREATE TABLE IF NOT EXISTS conversations (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    household_id  UUID NOT NULL REFERENCES households(id) ON DELETE CASCADE,
    user_id       UUID REFERENCES users(id) ON DELETE SET NULL,
    title         TEXT NOT NULL DEFAULT 'New conversation',
    profile_hash  TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS conversations_household_idx
    ON conversations (household_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS messages (
    id               BIGSERIAL PRIMARY KEY,
    conversation_id  UUID NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role             TEXT NOT NULL,
    content          JSONB NOT NULL,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS messages_conversation_idx ON messages (conversation_id, id);

-- Researched answers to ordinance questions (e.g. "pigs in Wasatch County A-20"),
-- shared across households because the law is the same for everyone.
CREATE TABLE IF NOT EXISTS ordinance_answers (
    key         TEXT PRIMARY KEY,
    answer      JSONB NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""


async def _init_conn(conn: asyncpg.Connection) -> None:
    # Return JSONB columns as Python objects and accept them as Python objects.
    for typ in ("json", "jsonb"):
        await conn.set_type_codec(
            typ, encoder=lambda v: json.dumps(v, default=str), decoder=json.loads, schema="pg_catalog"
        )


async def init_db() -> None:
    """Create the connection pool and bootstrap the schema (idempotent)."""
    global _pool
    settings = get_settings()
    if not settings.has_db:
        log.warning("DATABASE_URL not set. Memory, login and chat are unavailable.")
        return

    # asyncpg wants a plain postgres:// URL; normalise the common variants.
    dsn = settings.database_url.replace("postgresql+asyncpg://", "postgresql://")
    _pool = await asyncpg.create_pool(dsn, min_size=1, max_size=10, init=_init_conn)
    await _bootstrap(settings.embedding_dim)
    log.info("Postgres pool ready (vector=%s).", _has_vector)


async def _bootstrap(embedding_dim: int) -> None:
    global _has_vector
    assert _pool is not None
    async with _pool.acquire() as conn:
        await conn.execute(CORE_SCHEMA)
        # RAG knowledge base needs pgvector. If the extension is unavailable we
        # log and continue. The app works without RAG.
        try:
            await conn.execute("CREATE EXTENSION IF NOT EXISTS vector;")
            await conn.execute(
                f"""
                CREATE TABLE IF NOT EXISTS kb_chunks (
                    id          BIGSERIAL PRIMARY KEY,
                    source      TEXT NOT NULL,
                    county      TEXT,
                    topic       TEXT,
                    content     TEXT NOT NULL,
                    embedding   VECTOR({embedding_dim}) NOT NULL,
                    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
                );
                """
            )
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS kb_chunks_embedding_idx "
                "ON kb_chunks USING hnsw (embedding vector_cosine_ops);"
            )
            _has_vector = True
        except asyncpg.PostgresError as e:  # pragma: no cover - depends on DB image
            log.warning("pgvector unavailable, RAG disabled: %s", e)


def get_pool() -> asyncpg.Pool | None:
    return _pool


def require_pool() -> asyncpg.Pool:
    if _pool is None:
        raise RuntimeError("Database not configured (set DATABASE_URL).")
    return _pool


def has_vector() -> bool:
    """Whether the RAG knowledge base is usable (pool exists + vector ext present)."""
    return _pool is not None and _has_vector


async def close_db() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None
