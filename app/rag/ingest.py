"""Ingest ordinance / zoning / livestock documents into the knowledge base.

Usage:
    python -m app.rag.ingest <path-or-dir> --county "Larimer County, CO" \
        --topic livestock --source "Larimer County Land Use Code"
"""
from __future__ import annotations

import argparse
import asyncio
import logging
from pathlib import Path

from app.db import close_db, init_db
from app.rag.store import upsert_chunks

log = logging.getLogger("shadowfax.ingest")


def chunk_text(text: str, *, size: int = 900, overlap: int = 150) -> list[str]:
    text = " ".join(text.split())
    if len(text) <= size:
        return [text] if text else []
    chunks, start = [], 0
    while start < len(text):
        end = start + size
        chunks.append(text[start:end])
        start = end - overlap
    return chunks


async def ingest_text(content: str, *, source: str, county: str | None, topic: str | None) -> int:
    chunks = [
        {"source": source, "county": county, "topic": topic, "content": c}
        for c in chunk_text(content)
    ]
    return await upsert_chunks(chunks)


async def ingest_path(path: Path, *, source: str, county: str | None, topic: str | None) -> int:
    files = [path] if path.is_file() else sorted(path.glob("**/*"))
    total = 0
    for f in files:
        if f.is_file() and f.suffix.lower() in {".txt", ".md"}:
            total += await ingest_text(
                f.read_text(errors="ignore"),
                source=source or f.name,
                county=county,
                topic=topic,
            )
            log.info("ingested %s", f)
    return total


async def _main() -> None:
    ap = argparse.ArgumentParser(description="Ingest docs into the Shadowfax knowledge base.")
    ap.add_argument("path", help="File or directory of .txt/.md ordinance documents")
    ap.add_argument("--county", default=None)
    ap.add_argument("--topic", default=None, help="e.g. livestock, zoning, setbacks")
    ap.add_argument("--source", default="", help="Human-readable source name")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO)
    await init_db()
    try:
        n = await ingest_path(Path(args.path), source=args.source, county=args.county, topic=args.topic)
        print(f"Stored {n} chunks.")
    finally:
        await close_db()


if __name__ == "__main__":
    asyncio.run(_main())
