"""``sessions`` table CRUD + state mutators.

Public read path is ``get_session`` / ``list_sessions``. Public write
paths are the dedicated mutators (``bind_platform_run`` /
``update_session_state`` / ``set_archive_flag`` / ``delete_session``).
``update_session`` is a legacy multi-field wrapper retained for tests.
"""

from __future__ import annotations

import contextlib
import json
import logging
import uuid
from datetime import UTC, datetime

import aiosqlite

from src import metrics
from src.models import ConversationSession, SessionState
from src.sessions.connection import _connect
from src.sessions.quota import bump_user_completed_count

logger = logging.getLogger("datavibe.sessions")


def _row_to_session(row: dict) -> ConversationSession:
    state_json = row.get("session_state_json")
    session_state = None
    if state_json:
        with contextlib.suppress(Exception):
            session_state = SessionState(**json.loads(state_json))
    # Single source of truth for "workflow finished" is platform's
    # ``is_final`` inside SessionState; the DB ``done`` column was dropped
    # in migration v3.
    done = bool(session_state.is_final) if session_state else False
    return ConversationSession(
        id=row["id"],
        user_id=row["user_id"],
        title=row["title"],
        topic=row["topic"],
        project_name=row["project_name"],
        skill_name=row["skill_name"],
        created_at=datetime.fromisoformat(row["created_at"]),
        updated_at=datetime.fromisoformat(row["updated_at"]),
        done=done,
        is_archived=bool(row.get("is_archived", 0)),
        platform_session_id=row.get("platform_session_id"),
        session_state=session_state,
        user_confirmed_done=bool(row.get("user_confirmed_done", 0)),
        cumulative_tokens=int(row.get("cumulative_tokens") or 0),
        messages=[],  # loaded separately
    )


async def create_session(
    *,
    user_id: int,
    topic: str,
    project_name: str,
    skill_name: str,
) -> ConversationSession:
    session_id = str(uuid.uuid4())
    title = topic[:30] + ("..." if len(topic) > 30 else "")
    now = datetime.now(UTC).isoformat()
    async with _connect() as db:
        await db.execute(
            """INSERT INTO sessions (id, user_id, title, topic, project_name,
                                    skill_name, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                session_id,
                user_id,
                title,
                topic,
                project_name,
                skill_name,
                now,
                now,
            ),
        )
        await db.commit()
    metrics.biz_session_started(project_name, skill_name)  # 业务指标：发起会话数
    return ConversationSession(
        id=session_id,
        user_id=user_id,
        title=title,
        topic=topic,
        project_name=project_name,
        skill_name=skill_name,
        created_at=datetime.fromisoformat(now),
        updated_at=datetime.fromisoformat(now),
        done=False,
    )


async def get_session(
    session_id: str,
    *,
    user_id: int | None = None,
) -> ConversationSession | None:
    """Fetch a session.

    Pass ``user_id`` to enforce ownership: returns ``None`` (treated as
    404 by the API layer) if the session belongs to another user.
    Internal callers that already verified ownership — e.g. the
    streaming producer with a trusted session_id captured during POST
    /messages — can omit it.
    """
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        if user_id is None:
            async with db.execute(
                "SELECT * FROM sessions WHERE id = ?",
                (session_id,),
            ) as cur:
                row = await cur.fetchone()
        else:
            async with db.execute(
                "SELECT * FROM sessions WHERE id = ? AND user_id = ?",
                (session_id, user_id),
            ) as cur:
                row = await cur.fetchone()
    if not row:
        return None
    return _row_to_session(dict(row))


async def list_sessions(
    *,
    user_id: int,
    limit: int = 50,
    before: str | None = None,
) -> list[ConversationSession]:
    """Cursor-paginated session list for a user, newest first.

    ``before`` is the ``updated_at`` ISO-8601 string from a prior page's
    last row — the next page returns rows STRICTLY older than it.
    Strict less-than keeps the boundary row from appearing on two
    consecutive pages; pages are de-duped by client keying on ``id``
    anyway.

    The API layer caps ``limit`` (1..200); this function trusts whatever
    the caller passes so unit tests can drive smaller pages.
    """
    sql = "SELECT * FROM sessions WHERE user_id = ?"
    params: list[object] = [user_id]
    if before:
        sql += " AND updated_at < ?"
        params.append(before)
    sql += " ORDER BY updated_at DESC LIMIT ?"
    params.append(limit)
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(sql, params) as cur:
            rows = await cur.fetchall()
    return [_row_to_session(dict(row)) for row in rows]


async def list_unfinished_runs() -> list[ConversationSession]:
    """重启续跑用：宽口径捞「绑了平台 run 且未到 final」的会话。

    粗筛——调用方再用 ``streaming.recovery.is_orphaned_inflight`` 精筛掉 gate
    暂停 / 等用户的会话。``json_extract`` 在 is_final 为 true 时返回 1；用
    ``IS NOT 1`` 覆盖 false / null（NULL session_state 也算未完成——可能是 bind
    了 run_id 后、首个 state 帧到达前被打断）。无 user 过滤：启动时不分用户全捞。
    """
    sql = (
        "SELECT * FROM sessions "
        "WHERE platform_session_id IS NOT NULL "
        "AND (session_state_json IS NULL "
        "     OR json_extract(session_state_json, '$.is_final') IS NOT 1)"
    )
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(sql) as cur:
            rows = await cur.fetchall()
    return [_row_to_session(dict(row)) for row in rows]


async def update_session_state(
    session_id: str,
    *,
    session_state: SessionState,
) -> None:
    """Persist the streamer's latest ``SessionState`` JSON.

    Internal producer path — no ``user_id`` check needed because the
    spawning POST /messages handler already verified ownership and the
    producer body captured the trusted ``session_id``. Bumps
    ``updated_at`` so list_sessions ordering reflects activity.
    ``ConversationSession.done`` is derived from ``is_final`` at row→
    model time (migration v3 made this the single source of truth);
    writing state IS writing done.
    """
    now = datetime.now(UTC).isoformat()
    async with _connect() as db:
        await db.execute(
            """
            UPDATE sessions SET updated_at = ?, session_state_json = ?
            WHERE id = ?
            """,
            (now, session_state.model_dump_json(), session_id),
        )
        await db.commit()


async def bind_platform_run(session_id: str, *, run_id: str) -> None:
    """Link the datavibe session to the platform's allocated run id.

    Internal first-turn path — the streamer calls this after the
    platform's ``session_id`` SSE frame announces the run. Trusted
    internal caller (no ownership check); the spawning POST /messages
    already verified.
    """
    now = datetime.now(UTC).isoformat()
    async with _connect() as db:
        await db.execute(
            """
            UPDATE sessions SET updated_at = ?, platform_session_id = ?
            WHERE id = ?
            """,
            (now, run_id, session_id),
        )
        await db.commit()


async def set_archive_flag(
    session_id: str,
    *,
    user_id: int,
    archived: bool,
) -> bool:
    """Public PATCH path — toggle ``is_archived`` with ownership filter.

    Returns ``True`` when a row was found+updated, ``False`` on no match.
    The API layer translates ``False`` into 404 to keep the cross-user
    existence-leak contract aligned with GET / DELETE.
    """
    now = datetime.now(UTC).isoformat()
    async with _connect() as db:
        cur = await db.execute(
            """
            UPDATE sessions SET updated_at = ?, is_archived = ?
            WHERE id = ? AND user_id = ?
            """,
            (now, 1 if archived else 0, session_id, user_id),
        )
        await db.commit()
        return cur.rowcount > 0


async def confirm_done(session_id: str, *, user_id: int) -> bool:
    """Mark a session as user-confirmed done.

    Called when the user clicks "确认完成" in the UI. Sets
    ``user_confirmed_done=True`` and bumps the user's completed-count
    quota. Idempotent — subsequent calls on an already-confirmed session
    are no-ops (no double-bump).
    """
    now = datetime.now(UTC).isoformat()
    async with _connect() as db:
        # Idempotent: only update if not already confirmed.
        cur = await db.execute(
            """
            UPDATE sessions SET updated_at = ?, user_confirmed_done = 1
            WHERE id = ? AND user_id = ? AND user_confirmed_done = 0
            """,
            (now, session_id, user_id),
        )
        await db.commit()
        if cur.rowcount == 0:
            # Either not found or already confirmed — no double-bump.
            return False
    # Bump quota after the confirm bit is set so they happen atomically
    # from the user's perspective.
    new_total = await bump_user_completed_count(user_id=user_id)
    logger.info(
        "user confirmed done user_id=%d session_id=%s total=%d",
        user_id,
        session_id,
        new_total,
    )
    return True


async def update_session(
    session_id: str,
    *,
    platform_session_id: str | None = None,
    session_state: SessionState | None = None,
    is_archived: bool | None = None,
    user_id: int | None = None,
) -> bool:
    """Test-only compatibility wrapper around the three split mutators.

    Production code routes through the dedicated helpers
    (``update_session_state`` / ``bind_platform_run`` /
    ``set_archive_flag``). Tests historically chained mutations via one
    call; keeping this wrapper avoids touching ~10 fixture rows. New
    call sites should NOT use this — pick the specific mutator.

    Returns ``True`` if a row was updated (only meaningful for the
    archive path).
    """
    if platform_session_id is not None:
        await bind_platform_run(session_id, run_id=platform_session_id)
    if session_state is not None:
        await update_session_state(session_id, session_state=session_state)
    if is_archived is not None:
        if user_id is None:
            now = datetime.now(UTC).isoformat()
            async with _connect() as db:
                cur = await db.execute(
                    "UPDATE sessions SET updated_at = ?, is_archived = ? WHERE id = ?",
                    (now, 1 if is_archived else 0, session_id),
                )
                await db.commit()
                return cur.rowcount > 0
        return await set_archive_flag(
            session_id,
            user_id=user_id,
            archived=is_archived,
        )
    return True


async def delete_session(session_id: str, *, user_id: int) -> bool:
    """Delete a session row (cascade to messages + session_resources) if owned.

    Returns ``True`` when a row was actually deleted; ``False`` when no
    matching row existed (translated to 404 by the API layer).
    """
    async with _connect() as db:
        cur = await db.execute(
            "DELETE FROM sessions WHERE id = ? AND user_id = ?",
            (session_id, user_id),
        )
        await db.commit()
        return cur.rowcount > 0
