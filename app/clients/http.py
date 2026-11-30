"""Async HTTP helper with a Postgres-backed (or in-memory) TTL response cache.

Public property data moves slowly, so caching identical lookups avoids re-hitting
free APIs (which are rate-limited and slow) and keeps the agent cheap and fast.
"""
from __future__ import annotations

import hashlib
import json
import logging
import time
from typing import Any

import httpx

from app.config import get_settings
from app.db import get_pool

log = logging.getLogger("shadowfax.http")

_client: httpx.AsyncClient | None = None
# Fallback cache when no Postgres: key -> (expires_at_epoch, value)
_mem_cache: dict[str, tuple[float, Any]] = {}


def _get_client() -> httpx.AsyncClient:
    global _client
    if _client is None:
        s = get_settings()
        _client = httpx.AsyncClient(
            timeout=httpx.Timeout(30.0, connect=10.0),
            headers={"User-Agent": s.user_agent},
            follow_redirects=True,
        )
    return _client


async def aclose() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None


def _cache_key(method: str, url: str, params: Any, body: Any) -> str:
    raw = json.dumps(
        {"m": method, "u": url, "p": params, "b": body},
        sort_keys=True,
        default=str,
    )
    return hashlib.sha256(raw.encode()).hexdigest()


async def _cache_get(key: str, ttl: int) -> Any | None:
    pool = get_pool()
    if pool is not None:
        row = await pool.fetchrow(
            "SELECT response, extract(epoch FROM created_at) AS ts "
            "FROM http_cache WHERE key = $1",
            key,
        )
        if row and (time.time() - row["ts"]) < ttl:
            return row["response"]  # JSONB codec decodes to Python
        return None
    hit = _mem_cache.get(key)
    if hit and hit[0] > time.time():
        return hit[1]
    return None


async def _cache_put(key: str, value: Any, ttl: int) -> None:
    pool = get_pool()
    if pool is not None:
        await pool.execute(
            "INSERT INTO http_cache (key, response, created_at) "
            "VALUES ($1, $2, now()) "
            "ON CONFLICT (key) DO UPDATE SET response = $2, created_at = now()",
            key,
            value,  # JSONB codec encodes
        )
    else:
        _mem_cache[key] = (time.time() + ttl, value)


async def request_json(
    url: str,
    *,
    method: str = "GET",
    params: dict | None = None,
    json_body: Any | None = None,
    data: dict | None = None,
    headers: dict | None = None,
    ttl: int | None = None,
    use_cache: bool = True,
    timeout: float | None = None,
) -> Any:
    """Make an HTTP request and return parsed JSON, with transparent caching.

    Raises httpx.HTTPStatusError on non-2xx and ValueError on non-JSON bodies.
    """
    settings = get_settings()
    ttl = settings.http_cache_ttl_seconds if ttl is None else ttl
    key = _cache_key(method, url, params or data, json_body)

    if use_cache:
        cached = await _cache_get(key, ttl)
        if cached is not None:
            return cached

    client = _get_client()
    extra = {"timeout": timeout} if timeout is not None else {}
    resp = await client.request(
        method, url, params=params, json=json_body, data=data, headers=headers, **extra
    )
    resp.raise_for_status()
    try:
        value = resp.json()
    except json.JSONDecodeError as e:
        raise ValueError(f"Non-JSON response from {url}: {resp.text[:200]}") from e

    if use_cache:
        try:
            await _cache_put(key, value, ttl)
        except Exception:  # caching must never break a request
            log.warning("cache write failed for %s", url, exc_info=True)
    return value
