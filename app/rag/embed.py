"""Embeddings for the RAG knowledge base.

Default: fastembed (BAAI/bge-small-en-v1.5, 384-dim) — runs in-process, no API
cost. Optional: Voyage (voyage-3-lite, 512-dim) when EMBEDDINGS=voyage.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from app.config import get_settings

log = logging.getLogger("shadowfax.embed")

_fastembed_model: Any = None
_voyage_client: Any = None


def _get_fastembed():
    global _fastembed_model
    if _fastembed_model is None:
        from fastembed import TextEmbedding

        s = get_settings()
        log.info("Loading fastembed model %s …", s.fastembed_model)
        _fastembed_model = TextEmbedding(model_name=s.fastembed_model)
    return _fastembed_model


def _get_voyage():
    global _voyage_client
    if _voyage_client is None:
        import voyageai

        _voyage_client = voyageai.Client(api_key=get_settings().voyage_api_key)
    return _voyage_client


def _embed_sync(texts: list[str], input_type: str) -> list[list[float]]:
    s = get_settings()
    if s.embeddings == "voyage":
        vo = _get_voyage()
        res = vo.embed(texts, model=s.voyage_model, input_type=input_type)
        return [list(map(float, e)) for e in res.embeddings]
    model = _get_fastembed()
    return [list(map(float, vec)) for vec in model.embed(texts)]


async def embed_documents(texts: list[str]) -> list[list[float]]:
    if not texts:
        return []
    return await asyncio.to_thread(_embed_sync, texts, "document")


async def embed_query(text: str) -> list[float]:
    out = await asyncio.to_thread(_embed_sync, [text], "query")
    return out[0]
