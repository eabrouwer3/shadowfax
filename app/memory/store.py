"""Persistence for profiles, the change log, notes and conversations."""
from __future__ import annotations

import uuid
from typing import Any

from app.db import require_pool
from app.memory.profile import Profile, apply_patch


# --------------------------------------------------------------------------- #
# Profiles
# --------------------------------------------------------------------------- #
async def get_profile(household_id: uuid.UUID) -> tuple[dict, int]:
    pool = require_pool()
    row = await pool.fetchrow(
        "SELECT data, version FROM profiles WHERE household_id = $1", household_id
    )
    if row is None:
        return Profile().model_dump(mode="json"), 0
    return Profile.model_validate(row["data"]).model_dump(mode="json"), row["version"]


async def update_profile(
    household_id: uuid.UUID,
    ops: list[dict],
    *,
    source: str,
    user_id: uuid.UUID | None = None,
    conversation_id: uuid.UUID | None = None,
) -> tuple[dict, list[dict]]:
    """Apply patch ops atomically and record each successful change."""
    pool = require_pool()
    async with pool.acquire() as conn, conn.transaction():
        row = await conn.fetchrow(
            "SELECT data FROM profiles WHERE household_id = $1 FOR UPDATE", household_id
        )
        current = row["data"] if row else {}
        new_data, results = apply_patch(current, ops)
        applied = [r for r in results if "error" not in r]
        if applied:
            await conn.execute(
                """
                INSERT INTO profiles (household_id, data, version, updated_at)
                VALUES ($1, $2, 1, now())
                ON CONFLICT (household_id) DO UPDATE
                    SET data = $2, version = profiles.version + 1, updated_at = now()
                """,
                household_id,
                new_data,
            )
            await conn.executemany(
                """
                INSERT INTO profile_changes
                    (household_id, op, path, old_value, new_value, reason, source, user_id, conversation_id)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
                """,
                [
                    (
                        household_id,
                        r.get("op", "set"),
                        r["path"],
                        r.get("old_value"),
                        r.get("new_value"),
                        r.get("reason"),
                        source,
                        user_id,
                        conversation_id,
                    )
                    for r in applied
                ],
            )
        return new_data, results


async def replace_profile(
    household_id: uuid.UUID, data: dict, *, user_id: uuid.UUID | None = None
) -> dict:
    """Replace the whole profile (the user's edit in the UI). Each changed
    top-level section is logged as one change."""
    validated = Profile.model_validate(data).model_dump(mode="json")
    current, _ = await get_profile(household_id)
    ops = [
        {"op": "set", "path": key, "value": validated[key], "reason": "Edited in the profile panel"}
        for key in validated
        if validated.get(key) != current.get(key)
    ]
    if not ops:
        return current
    new_data, _ = await update_profile(household_id, ops, source="user", user_id=user_id)
    return new_data


async def profile_history(household_id: uuid.UUID, path_prefix: str | None = None, limit: int = 30) -> list[dict]:
    pool = require_pool()
    rows = await pool.fetch(
        """
        SELECT op, path, old_value, new_value, reason, source, created_at
        FROM profile_changes
        WHERE household_id = $1 AND ($2::text IS NULL OR path LIKE $2 || '%')
        ORDER BY created_at DESC, id DESC
        LIMIT $3
        """,
        household_id,
        path_prefix,
        limit,
    )
    return [dict(r) for r in rows]


# --------------------------------------------------------------------------- #
# Notes
# --------------------------------------------------------------------------- #
async def add_note(
    household_id: uuid.UUID, content: str, tags: list[str] | None = None, conversation_id: uuid.UUID | None = None
) -> dict:
    pool = require_pool()
    row = await pool.fetchrow(
        """
        INSERT INTO notes (household_id, content, tags, conversation_id)
        VALUES ($1, $2, $3, $4) RETURNING id, content, tags, created_at
        """,
        household_id,
        content,
        [t.lower() for t in (tags or [])],
        conversation_id,
    )
    return dict(row)


async def search_notes(
    household_id: uuid.UUID, query: str | None = None, tag: str | None = None, limit: int = 20
) -> list[dict]:
    pool = require_pool()
    rows = await pool.fetch(
        """
        SELECT id, content, tags, created_at FROM notes
        WHERE household_id = $1
          AND ($2::text IS NULL OR content ILIKE '%' || $2 || '%')
          AND ($3::text IS NULL OR $3 = ANY(tags))
        ORDER BY created_at DESC LIMIT $4
        """,
        household_id,
        query,
        tag.lower() if tag else None,
        limit,
    )
    return [dict(r) for r in rows]


async def delete_note(household_id: uuid.UUID, note_id: int) -> bool:
    pool = require_pool()
    res = await pool.execute("DELETE FROM notes WHERE household_id = $1 AND id = $2", household_id, note_id)
    return res.endswith("1")


# --------------------------------------------------------------------------- #
# Conversations
# --------------------------------------------------------------------------- #
async def create_conversation(household_id: uuid.UUID, user_id: uuid.UUID, title: str) -> uuid.UUID:
    pool = require_pool()
    return await pool.fetchval(
        "INSERT INTO conversations (household_id, user_id, title) VALUES ($1, $2, $3) RETURNING id",
        household_id,
        user_id,
        title[:80] or "New conversation",
    )


async def get_conversation(household_id: uuid.UUID, conversation_id: uuid.UUID) -> dict | None:
    pool = require_pool()
    row = await pool.fetchrow(
        "SELECT id, title, profile_hash, created_at, updated_at FROM conversations "
        "WHERE id = $1 AND household_id = $2",
        conversation_id,
        household_id,
    )
    return dict(row) if row else None


async def list_conversations(household_id: uuid.UUID, limit: int = 50) -> list[dict]:
    pool = require_pool()
    rows = await pool.fetch(
        "SELECT id, title, updated_at FROM conversations WHERE household_id = $1 "
        "ORDER BY updated_at DESC LIMIT $2",
        household_id,
        limit,
    )
    return [dict(r) for r in rows]


async def rename_conversation(household_id: uuid.UUID, conversation_id: uuid.UUID, title: str) -> None:
    pool = require_pool()
    await pool.execute(
        "UPDATE conversations SET title = $3 WHERE id = $1 AND household_id = $2",
        conversation_id,
        household_id,
        title[:80],
    )


async def delete_conversation(household_id: uuid.UUID, conversation_id: uuid.UUID) -> None:
    pool = require_pool()
    await pool.execute(
        "DELETE FROM conversations WHERE id = $1 AND household_id = $2", conversation_id, household_id
    )


async def load_messages(conversation_id: uuid.UUID) -> list[dict[str, Any]]:
    """The full API transcript, in order, exactly as it was sent."""
    pool = require_pool()
    rows = await pool.fetch(
        "SELECT role, content FROM messages WHERE conversation_id = $1 ORDER BY id", conversation_id
    )
    return [{"role": r["role"], "content": r["content"]} for r in rows]


async def append_message(conversation_id: uuid.UUID, message: dict[str, Any]) -> None:
    pool = require_pool()
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute(
            "INSERT INTO messages (conversation_id, role, content) VALUES ($1, $2, $3)",
            conversation_id,
            message["role"],
            message["content"],
        )
        await conn.execute("UPDATE conversations SET updated_at = now() WHERE id = $1", conversation_id)


async def set_conversation_profile_hash(conversation_id: uuid.UUID, h: str) -> None:
    pool = require_pool()
    await pool.execute("UPDATE conversations SET profile_hash = $2 WHERE id = $1", conversation_id, h)
