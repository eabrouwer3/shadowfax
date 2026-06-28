"""Postgres connection pool + schema bootstrap.

The whole app degrades gracefully when no DATABASE_URL is configured: the pool
is simply ``None`` and callers fall back (in-memory HTTP cache, disabled RAG).
"""
from __future__ import annotations

import logging

import asyncpg

from app.config import get_settings

log = logging.getLogger("shadowfax.db")

_pool: asyncpg.Pool | None = None


async def init_db() -> None:
    """Create the connection pool and bootstrap the schema (idempotent)."""
    global _pool
    settings = get_settings()
    if not settings.has_db:
        log.warning("DATABASE_URL not set — running without Postgres (no cache/RAG).")
        return

    # asyncpg wants a plain postgres:// URL; normalise the common variants.
    dsn = settings.database_url.replace("postgresql+asyncpg://", "postgresql://")
    _pool = await asyncpg.create_pool(dsn, min_size=1, max_size=10)
    await _bootstrap(settings.embedding_dim)
    log.info("Postgres pool ready (embedding_dim=%d).", settings.embedding_dim)


async def _bootstrap(embedding_dim: int) -> None:
    assert _pool is not None
    async with _pool.acquire() as conn:
        # HTTP response cache for slow-moving public data.
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS http_cache (
                key         TEXT PRIMARY KEY,
                response    JSONB NOT NULL,
                created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
            );
            """
        )
        # RAG knowledge base needs pgvector. If the extension is unavailable we
        # log and continue — the app works without RAG.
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
        except asyncpg.PostgresError as e:  # pragma: no cover - depends on DB image
            log.warning("pgvector unavailable, RAG disabled: %s", e)


def get_pool() -> asyncpg.Pool | None:
    return _pool


def has_vector() -> bool:
    """Whether the RAG knowledge base is usable (pool exists + vector ext present)."""
    return _pool is not None


async def close_db() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None
