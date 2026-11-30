"""Magic-link login and cookie sessions.

Flow: POST /api/auth/request {email} -> one-time link emailed via Resend ->
GET /auth/verify?token=... sets an httpOnly session cookie.

Household model: if ALLOWED_EMAILS is set, only those addresses may sign in,
and they all share one household (one shared profile and search). If it is
empty, anyone can sign in and each new user gets their own household.
Only token hashes are stored, never raw tokens.
"""
from __future__ import annotations

import hashlib
import logging
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import httpx
from fastapi import HTTPException, Request

from app.config import get_settings
from app.db import get_pool, require_pool

log = logging.getLogger("shadowfax.auth")

SESSION_COOKIE = "sf_session"
LOGIN_TOKEN_MINUTES = 20


@dataclass(frozen=True)
class CurrentUser:
    id: uuid.UUID
    email: str
    name: str | None
    household_id: uuid.UUID


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def email_allowed(email: str) -> bool:
    allowed = get_settings().allowed_email_list
    return not allowed or email.lower() in allowed


async def create_login_token(email: str) -> str:
    pool = require_pool()
    token = secrets.token_urlsafe(32)
    await pool.execute(
        "INSERT INTO login_tokens (token_hash, email, expires_at) VALUES ($1, $2, $3)",
        _hash(token),
        email.lower(),
        _now() + timedelta(minutes=LOGIN_TOKEN_MINUTES),
    )
    return token


def login_link(token: str) -> str:
    return f"{get_settings().app_base_url.rstrip('/')}/auth/verify?token={token}"


async def send_login_email(email: str, link: str) -> None:
    s = get_settings()
    if not s.resend_api_key:
        raise RuntimeError("RESEND_API_KEY is not set, so login emails cannot be sent.")
    html = (
        "<p>Click to sign in to Shadowfax:</p>"
        f'<p><a href="{link}">Sign in</a></p>'
        f"<p>This link expires in {LOGIN_TOKEN_MINUTES} minutes. "
        "If you didn't ask for it, ignore this email.</p>"
    )
    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.post(
            "https://api.resend.com/emails",
            headers={"Authorization": f"Bearer {s.resend_api_key}"},
            json={"from": s.email_from, "to": [email], "subject": "Your Shadowfax sign-in link", "html": html},
        )
    if resp.status_code >= 300:
        log.error("Resend error %s: %s", resp.status_code, resp.text[:300])
        raise RuntimeError("Could not send the login email.")


async def _household_for_new_user(conn) -> uuid.UUID:
    """Shared household when an allow-list is configured, else a fresh one."""
    if get_settings().allowed_email_list:
        existing = await conn.fetchval("SELECT household_id FROM users ORDER BY created_at LIMIT 1")
        if existing:
            return existing
    return await conn.fetchval("INSERT INTO households DEFAULT VALUES RETURNING id")


async def redeem_login_token(token: str) -> str | None:
    """Exchange a login token for a new session token. None if invalid."""
    pool = require_pool()
    async with pool.acquire() as conn, conn.transaction():
        row = await conn.fetchrow(
            "UPDATE login_tokens SET used_at = now() "
            "WHERE token_hash = $1 AND used_at IS NULL AND expires_at > now() RETURNING email",
            _hash(token),
        )
        if row is None:
            return None
        email = row["email"]
        if not email_allowed(email):
            return None
        user_id = await conn.fetchval("SELECT id FROM users WHERE email = $1", email)
        if user_id is None:
            household_id = await _household_for_new_user(conn)
            user_id = await conn.fetchval(
                "INSERT INTO users (email, household_id) VALUES ($1, $2) RETURNING id", email, household_id
            )
        session = secrets.token_urlsafe(32)
        await conn.execute(
            "INSERT INTO sessions (token_hash, user_id, expires_at) VALUES ($1, $2, $3)",
            _hash(session),
            user_id,
            _now() + timedelta(days=get_settings().session_days),
        )
        return session


async def user_for_session(session_token: str | None) -> CurrentUser | None:
    pool = get_pool()
    if pool is None or not session_token:
        return None
    row = await pool.fetchrow(
        """
        SELECT u.id, u.email, u.name, u.household_id FROM sessions s
        JOIN users u ON u.id = s.user_id
        WHERE s.token_hash = $1 AND s.expires_at > now()
        """,
        _hash(session_token),
    )
    return CurrentUser(**dict(row)) if row else None


async def end_session(session_token: str | None) -> None:
    pool = get_pool()
    if pool is not None and session_token:
        await pool.execute("DELETE FROM sessions WHERE token_hash = $1", _hash(session_token))


async def current_user(request: Request) -> CurrentUser:
    """FastAPI dependency: the signed-in user, or 401."""
    if get_pool() is None:
        raise HTTPException(503, "Database not configured")
    user = await user_for_session(request.cookies.get(SESSION_COOKIE))
    if user is None:
        raise HTTPException(401, "Not signed in")
    return user
