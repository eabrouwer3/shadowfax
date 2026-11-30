"""pgvector-backed storage and similarity search for the knowledge base.

All functions degrade to no-ops / empty results when Postgres+pgvector is not
available, so the agent works (with reduced ordinance context) without a DB.
"""
from __future__ import annotations

import logging
from typing import Any

from app.db import get_pool, has_vector
from app.rag.embed import embed_documents, embed_query

log = logging.getLogger("shadowfax.rag")


def _vec_literal(vec: list[float]) -> str:
    return "[" + ",".join(f"{x:.6f}" for x in vec) + "]"


async def upsert_chunks(chunks: list[dict[str, Any]]) -> int:
    """Insert chunks: each is {source, county, topic, content}. Returns count stored."""
    if not has_vector() or not chunks:
        return 0
    pool = get_pool()
    embeddings = await embed_documents([c["content"] for c in chunks])
    rows = [
        (c.get("source", ""), c.get("county"), c.get("topic"), c["content"], _vec_literal(e))
        for c, e in zip(chunks, embeddings)
    ]
    async with pool.acquire() as conn:
        await conn.executemany(
            "INSERT INTO kb_chunks (source, county, topic, content, embedding) "
            "VALUES ($1, $2, $3, $4, $5::vector)",
            rows,
        )
    return len(rows)


async def search_kb(query: str, *, k: int = 5, county: str | None = None) -> list[dict[str, Any]]:
    """Cosine-similarity search; optionally bias to a county (falls back to global)."""
    if not has_vector():
        return []
    pool = get_pool()
    # Skip embedding (which loads a ~100 MB model) when the knowledge base is empty.
    if not await pool.fetchval("SELECT EXISTS (SELECT 1 FROM kb_chunks)"):
        return []
    qvec = _vec_literal(await embed_query(query))

    async def run(where_county: str | None):
        if where_county:
            sql = (
                "SELECT content, source, county, topic, 1 - (embedding <=> $1::vector) AS score "
                "FROM kb_chunks WHERE county ILIKE $3 "
                "ORDER BY embedding <=> $1::vector LIMIT $2"
            )
            return await pool.fetch(sql, qvec, k, f"%{where_county}%")
        sql = (
            "SELECT content, source, county, topic, 1 - (embedding <=> $1::vector) AS score "
            "FROM kb_chunks ORDER BY embedding <=> $1::vector LIMIT $2"
        )
        return await pool.fetch(sql, qvec, k)

    rows = await run(county)
    if not rows and county:
        rows = await run(None)
    return [dict(r) for r in rows]
