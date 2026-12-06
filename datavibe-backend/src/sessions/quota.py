"""Per-user lifetime quotas: completed-report count + cumulative tokens.

Stored in ``user_quota`` (one row per user_id). Both counters **survive
session deletion** — a finished report stays consumed, and tokens stay
consumed, regardless of whether the underlying session row is still
around.

The session-level ``cumulative_tokens`` column on ``sessions`` is bumped
jointly with the user-level counter inside
``bump_session_and_user_tokens`` to keep the two in sync without a
foreign-key cascade.
"""

from __future__ import annotations

from src.sessions.connection import _connect


async def get_user_completed_count(*, user_id: int) -> int:
    """Lifetime count of finished reports for ``user_id`` (0 for new users)."""
    async with (
        _connect() as db,
        db.execute(
            "SELECT completed_count FROM user_quota WHERE user_id = ?",
            (user_id,),
        ) as cur,
    ):
        row = await cur.fetchone()
    return int(row[0]) if row else 0


async def bump_user_completed_count(*, user_id: int) -> int:
    """Atomically increment ``user_quota.completed_count``.

    UPSERT — creates the row with count=1 on first call, otherwise
    increments by 1. Returns the new total.

    Idempotency is the caller's responsibility: this function bumps
    unconditionally. The streamer guards against double-counting via
    edge detection on ``is_final`` (false → true transition only).
    """
    async with _connect() as db:
        async with db.execute(
            """
            INSERT INTO user_quota (user_id, completed_count) VALUES (?, 1)
            ON CONFLICT(user_id) DO UPDATE SET
                completed_count = completed_count + 1
            RETURNING completed_count
            """,
            (user_id,),
        ) as cur:
            row = await cur.fetchone()
        await db.commit()
    return int(row[0]) if row else 0


async def get_user_cumulative_tokens(*, user_id: int) -> int:
    """Lifetime tokens consumed by ``user_id`` across all sessions."""
    async with (
        _connect() as db,
        db.execute(
            "SELECT cumulative_tokens FROM user_quota WHERE user_id = ?",
            (user_id,),
        ) as cur,
    ):
        row = await cur.fetchone()
    return int(row[0]) if row else 0


async def get_user_credit_state(
    *,
    user_id: int,
) -> tuple[int, int | None]:
    """Single-RTT fetch of credit usage + per-user override.

    Returns ``(cumulative_tokens, credit_limit_tokens)``. ``credit_limit_tokens``
    is ``None`` when the user has no row or no override set — the caller then
    falls back to the global default (see :func:`src.credit._effective_quota_tokens`).
    """
    async with (
        _connect() as db,
        db.execute(
            "SELECT cumulative_tokens, credit_limit_tokens FROM user_quota WHERE user_id = ?",
            (user_id,),
        ) as cur,
    ):
        row = await cur.fetchone()
    if row is None:
        return (0, None)
    return (int(row[0]), int(row[1]) if row[1] is not None else None)


async def get_user_quota_snapshot(
    *,
    user_id: int,
) -> tuple[int, int | None, int, int | None]:
    """Single-RTT fetch of both quotas + their per-user overrides — used on
    the create-session hot path.

    Returns ``(completed_count, reports_limit, cumulative_tokens,
    credit_limit_tokens)``. The two ``*_limit`` fields are ``None`` when no
    per-user override is set (caller falls back to the global default).
    ``(0, None, 0, None)`` for users without a quota row.
    """
    async with (
        _connect() as db,
        db.execute(
            "SELECT completed_count, reports_limit, cumulative_tokens, "
            "credit_limit_tokens FROM user_quota WHERE user_id = ?",
            (user_id,),
        ) as cur,
    ):
        row = await cur.fetchone()
    if row is None:
        return (0, None, 0, None)
    return (
        int(row[0]),
        int(row[1]) if row[1] is not None else None,
        int(row[2]),
        int(row[3]) if row[3] is not None else None,
    )


async def bump_session_and_user_tokens(
    *,
    session_id: str,
    tokens: int,
) -> tuple[int, int, int | None]:
    """Atomically add ``tokens`` to session-level and user-level totals.

    Called per ``request_end`` SSE event (multiple times per turn).
    Returns ``(session_total, user_total, credit_limit_tokens)`` after the
    bump. ``credit_limit_tokens`` is the user's per-user override (``None`` →
    global default) — returned so the streamer can compute the credit
    percentage against the *same* denominator the quota gate uses, without a
    second round-trip. No-op (``(0, 0, None)``) when the session row doesn't
    exist — happens if the streamer fires request_end after the session was
    deleted.

    Folds the reads into three round-trips using SQLite 3.35+ ``RETURNING``:
    one ``SELECT user_id``, two ``UPDATE ... RETURNING`` (sessions +
    UPSERT user_quota).
    """
    if tokens <= 0:
        return (0, 0, None)
    async with _connect() as db:
        async with db.execute(
            "SELECT user_id FROM sessions WHERE id = ?",
            (session_id,),
        ) as cur:
            row = await cur.fetchone()
        if row is None:
            return (0, 0, None)
        user_id = int(row[0])
        async with db.execute(
            """
            UPDATE sessions SET cumulative_tokens = cumulative_tokens + ?
            WHERE id = ?
            RETURNING cumulative_tokens
            """,
            (tokens, session_id),
        ) as cur:
            srow = await cur.fetchone()
        async with db.execute(
            """
            INSERT INTO user_quota (user_id, cumulative_tokens)
                VALUES (?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                cumulative_tokens = cumulative_tokens + excluded.cumulative_tokens
            RETURNING cumulative_tokens, credit_limit_tokens
            """,
            (user_id, tokens),
        ) as cur:
            urow = await cur.fetchone()
        await db.commit()
    return (
        int(srow[0]) if srow else 0,
        int(urow[0]) if urow else 0,
        int(urow[1]) if urow and urow[1] is not None else None,
    )
