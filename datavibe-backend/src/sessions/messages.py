"""``messages`` table CRUD.

One row per assistant or user message, FK → ``sessions(id)`` ON DELETE
CASCADE. Read path orders by ``timestamp ASC``; the composite index
``idx_messages_session_ts`` (migration v3) covers that scan.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import aiosqlite

from src.models import Message
from src.sessions.connection import _connect


async def add_message(
    session_id: str,
    role: str,
    content: str,
    turn_seq: int | None = None,
) -> Message:
    """Append one message row.

    ``turn_seq`` is the platform's per-session monotonic turn key (migration
    v13). The restart-recovery path passes it so a turn auto-resumed at-least-
    once by the platform — and re-recovered by more than one trigger — records
    its assistant message exactly once: ``UNIQUE(session_id, turn_seq)`` +
    ``ON CONFLICT DO NOTHING`` makes the write idempotent, and on conflict we
    return the *existing* row so the SSE broadcast reuses its stable id and the
    frontend's id-dedupe collapses the replay instead of showing a twin. Live
    (SSE done) and user messages pass no ``turn_seq`` (NULL = distinct in
    SQLite), so they never dedupe and behave exactly as before.
    """
    msg_id = str(uuid.uuid4())
    now = datetime.now(UTC)
    timestamp = now.isoformat()
    async with _connect() as db:
        cur = await db.execute(
            "INSERT INTO messages (id, session_id, role, content, timestamp, turn_seq) "
            "VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(session_id, turn_seq) DO NOTHING",
            (msg_id, session_id, role, content, timestamp, turn_seq),
        )
        await db.commit()
        if turn_seq is not None and cur.rowcount == 0:
            # Conflict: a message for this (session_id, turn_seq) already exists
            # (recovery fired more than once for the same resumed turn). Return
            # the existing row so the broadcast reuses its id and the frontend
            # collapses the replay rather than rendering a twin.
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT id, role, content, timestamp FROM messages "
                "WHERE session_id = ? AND turn_seq = ?",
                (session_id, turn_seq),
            ) as c2:
                row = await c2.fetchone()
            if row is not None:
                return Message(
                    id=row["id"],
                    role=row["role"],
                    content=row["content"],
                    timestamp=datetime.fromisoformat(row["timestamp"]),
                )
    return Message(id=msg_id, role=role, content=content, timestamp=now)


async def get_messages(session_id: str) -> list[Message]:
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM messages WHERE session_id = ? ORDER BY timestamp ASC",
            (session_id,),
        ) as cur:
            rows = await cur.fetchall()
    return [
        Message(
            id=row["id"],
            role=row["role"],
            content=row["content"],
            timestamp=datetime.fromisoformat(row["timestamp"]),
        )
        for row in rows
    ]


async def get_last_message_id(session_id: str) -> str | None:
    """Id of the most recent message (by timestamp), or ``None`` if the
    session has no messages yet. Used as the optimistic-concurrency tail
    token for the ``POST /messages`` stale-view check."""
    async with (
        _connect() as db,
        db.execute(
            "SELECT id FROM messages WHERE session_id = ? ORDER BY timestamp DESC LIMIT 1",
            (session_id,),
        ) as cur,
    ):
        row = await cur.fetchone()
    return row[0] if row else None
