"""Session CRUD: list / get / create / delete.

Public API surface intentionally hides platform implementation details
(project_name / skill_name / platform_session_id). The optional
``business`` field on create maps to the platform (project, skill) pair
via ``config.resolve_business``.
"""

from __future__ import annotations

import logging
import time

import httpx
from colab_sso import OAuth2AccessToken
from fastapi import APIRouter, Depends, HTTPException, Query

from src import pubsub
from src.agent import cancel_run, interrupt_run
from src.auth import current_user
from src.config import DATAVIBE_REPORTS_PER_USER, resolve_business
from src.credit import is_token_count_over_quota
from src.models import (
    ConversationSession,
    CreateSessionRequest,
    CreateSessionResponse,
    SessionListResponse,
    SessionStatusResponse,
    UpdateSessionRequest,
)
from src.observability import set_session
from src.results import remove_results_dir
from src.sessions import (
    confirm_done,
    create_session,
    delete_session,
    get_messages,
    get_session,
    get_user_quota_snapshot,
    list_sessions,
    set_archive_flag,
)

router = APIRouter()
logger = logging.getLogger("datavibe.api.sessions")


# ---------------------------------------------------------------------------
# Cursor (datetime ISO-8601) wire-format normalization
#
# Pydantic v2 emits ``Z`` suffix for UTC datetimes on the wire, but
# ``datetime.now(timezone.utc).isoformat()`` (used in ``sessions.py`` to
# write rows) produces ``+00:00``. Lexical SQL comparison
# (``WHERE updated_at < ?``) needs both sides in the same form, otherwise
# the page boundary row sneaks back onto the next page (``+00:00`` < ``Z``
# in ASCII so a ``Z``-suffixed cursor matches its own row). Two helpers
# bridge the two formats explicitly so the rest of the file doesn't have
# to know about it:
#   - inbound: client sends back what we emitted (``Z``); normalize to
#     ``+00:00`` for SQL.
#   - outbound: emit cursor in the same ``Z`` form as ``updated_at`` on
#     the wire, so a client that just copies the row's timestamp into
#     ``before=`` works uniformly.
# ---------------------------------------------------------------------------


def _cursor_for_sql(client_cursor: str) -> str:
    return client_cursor[:-1] + "+00:00" if client_cursor.endswith("Z") else client_cursor


def _cursor_to_wire(iso: str) -> str:
    return iso[:-6] + "+08:00" if iso.endswith("+00:00") else iso


def _to_status_response(
    s: ConversationSession,
    *,
    messages: list | None = None,
    resources: list | None = None,
) -> SessionStatusResponse:
    """Project a ``ConversationSession`` to the public response shape.

    Centralised here because list / get / patch (no-op) / patch (success)
    all build identical envelopes from a session row; an inline literal
    in each handler drifted when ``is_archived`` was added (only got
    plumbed through after the second pass). Optional ``messages`` /
    ``resources`` default to empty — the list endpoint strips them for
    its N+1 fix; only the get endpoint inlines the transcript.
    """
    return SessionStatusResponse(
        session_id=s.id,
        title=s.title,
        topic=s.topic,
        created_at=s.created_at,
        updated_at=s.updated_at,
        done=s.done,
        user_confirmed_done=s.user_confirmed_done,
        is_archived=s.is_archived,
        session_state=s.session_state,
        messages=messages or [],
        resources=resources or [],
    )


@router.post("/api/sessions", response_model=CreateSessionResponse, status_code=201)
async def api_create_session(
    req: CreateSessionRequest,
    user: OAuth2AccessToken = Depends(current_user),
):
    """Create a new conversation session. Does NOT start the run yet.

    Caller may pass an optional ``business`` id; backend maps it to the
    concrete platform (project, skill) coordinates. Today there's a single
    business so the field is effectively a placeholder for future
    multi-business support.
    """
    try:
        project_name, skill_name = resolve_business(req.business)
    except KeyError:
        raise HTTPException(400, f"Unknown business: {req.business}") from None
    # Per-user quota gates. Both ``completed_count`` and ``cumulative_tokens``
    # live in the same ``user_quota`` row, so we fetch them in one SELECT
    # instead of round-tripping the DB twice.
    #   - ``completed_count`` ≥ cap → 403 (lifetime report limit;
    #     deleting a finished session does NOT free a slot, since the
    #     user already consumed that report attempt).
    #   - ``cumulative_tokens`` exhausted → 402 (credit pool burned;
    #     block before queuing potentially-expensive platform work).
    # Bumped by the streamer when ``is_final`` first flips to true and
    # on every ``request_end`` event, respectively.
    completed, reports_limit, cumulative_tokens, credit_limit = await get_user_quota_snapshot(
        user_id=user.user_id
    )
    # Per-user override wins when set & positive; else the global default.
    # Non-positive override is ignored (fail-soft) — same posture as credit.
    reports_cap = (
        reports_limit
        if reports_limit is not None and reports_limit > 0
        else DATAVIBE_REPORTS_PER_USER
    )
    if completed >= reports_cap:
        logger.warning(
            "session create rejected reason=quota_completed user_id=%d completed=%d cap=%d",
            user.user_id,
            completed,
            reports_cap,
        )
        raise HTTPException(
            403,
            f"已达本账号的报告生成上限（{reports_cap} 份，累计计数，删除历史报告不会恢复额度）。",
        )
    if is_token_count_over_quota(cumulative_tokens, limit_tokens=credit_limit):
        logger.warning(
            "session create rejected reason=over_credit user_id=%d cumulative_tokens=%d",
            user.user_id,
            cumulative_tokens,
        )
        raise HTTPException(
            402,
            "Credit 余额不足,无法创建新会话。请联系管理员升级额度——"
            "已消耗的 token 不会随会话删除归还。",
        )
    session = await create_session(
        user_id=user.user_id,
        topic=req.topic,
        project_name=project_name,
        skill_name=skill_name,
    )
    set_session(session.id)
    # Topic snippet logged so operators can correlate session_id back to
    # what the user actually asked for. Truncate defensively — long
    # topics blow out log line width and rarely add information past
    # the first sentence.
    topic_snippet = req.topic[:60] + ("…" if len(req.topic) > 60 else "")
    logger.info(
        "session created user_id=%d session_id=%s topic=%r",
        user.user_id,
        session.id,
        topic_snippet,
    )
    return CreateSessionResponse(session_id=session.id, title=session.title)


@router.get("/api/sessions", response_model=SessionListResponse)
async def api_list_sessions(
    user: OAuth2AccessToken = Depends(current_user),
    limit: int = Query(50, ge=1, le=200, description="Page size; 1..200"),
    before: str | None = Query(
        None,
        description=(
            "Cursor — return rows with updated_at strictly less than this "
            "ISO-8601 string. Pass the ``next_cursor`` from a previous page."
        ),
    ),
):
    """Cursor-paginated session list, most recent first, scoped to the
    current user.

    Why pagination: the list response is the only call that scales with
    a user's history. After a few months of usage some power users will
    have hundreds of sessions; loading them all on every sidebar boot
    is both bandwidth-wasteful and a render-time hit. The default page
    of 50 covers the common case (sidebar shows recents); 加载更多
    pulls older pages on demand.

    The list response intentionally omits per-session message history
    and resource detail to keep the call O(1) DB queries — the previous
    shape did one ``get_messages`` and one platform HTTP call per row,
    which made the sidebar visibly slow with a dozen sessions. Frontend
    fetches ``GET /api/sessions/{id}`` for the full transcript and
    ``GET /api/sessions/{id}/resources`` for resources.

    ``next_cursor`` is the last item's ``updated_at`` when the page is
    full (== ``limit``), else ``null``. Strict less-than on the
    boundary means a row sharing the exact ``updated_at`` of the
    cursor would be skipped — acceptable because timestamps are
    microsecond-resolution UTC strings and ``updated_at`` is bumped
    on every state change.
    """
    sql_cursor = _cursor_for_sql(before) if before else None
    sessions = await list_sessions(
        user_id=user.user_id,
        limit=limit,
        before=sql_cursor,
    )
    items = [_to_status_response(s) for s in sessions]
    next_cursor = (
        _cursor_to_wire(sessions[-1].updated_at.isoformat())
        if len(sessions) == limit and sessions
        else None
    )
    return SessionListResponse(sessions=items, next_cursor=next_cursor)


@router.get("/api/sessions/{session_id}", response_model=SessionStatusResponse)
async def api_get_session(
    session_id: str,
    user: OAuth2AccessToken = Depends(current_user),
):
    """Get a single session with full message history.

    Resources are NOT inlined — that would force a synchronous platform
    HTTP call (50-300ms) on every session open. Frontend fetches them
    lazily via GET /api/sessions/{id}/resources after the main session
    body has rendered.
    """
    session = await get_session(session_id, user_id=user.user_id)
    if not session:
        # 404 (not 403) on cross-user access — never leak whether a session id exists.
        raise HTTPException(404, f"Session not found: {session_id}")
    messages = await get_messages(session_id)
    return _to_status_response(session, messages=messages)


@router.patch("/api/sessions/{session_id}", response_model=SessionStatusResponse)
async def api_update_session(
    session_id: str,
    payload: UpdateSessionRequest,
    user: OAuth2AccessToken = Depends(current_user),
):
    """Patch mutable session fields.

    Currently the only public-mutable field is ``is_archived`` (Library
    bin toggle). Sending an empty body is a no-op except for bumping
    ``updated_at``; we still do the work because no field present in the
    payload is the canonical "I just want the latest read" shape and
    callers can use GET for that instead.

    Ownership is enforced inside ``update_session`` via the ``user_id``
    filter; 404 on mismatch matches the GET endpoint's existence-leak
    posture.
    """
    set_session(session_id)
    if payload.is_archived is None:
        existing = await get_session(session_id, user_id=user.user_id)
        if not existing:
            raise HTTPException(404, f"Session not found: {session_id}")
        return _to_status_response(existing)

    updated = await set_archive_flag(
        session_id,
        user_id=user.user_id,
        archived=payload.is_archived,
    )
    if not updated:
        raise HTTPException(404, f"Session not found: {session_id}")

    logger.info(
        "session archive flag changed session_id=%s archived=%s",
        session_id,
        payload.is_archived,
    )

    # Re-read to return the canonical post-patch shape. Cheap — one
    # indexed lookup — and avoids hand-rolling a synthetic response that
    # drifts from ``_row_to_session``.
    session = await get_session(session_id, user_id=user.user_id)
    assert session is not None  # noqa: S101 — 刚确认 update 命中了行，不变量断言
    return _to_status_response(session)


@router.post("/api/sessions/{session_id}/confirm-done", status_code=204)
async def api_confirm_done(
    session_id: str,
    user: OAuth2AccessToken = Depends(current_user),
):
    """Mark a session as user-confirmed done.

    Called when the user clicks "确认完成" in the UI. Allows the user to
    review results and explicitly close the session rather than having
    ``is_final=True`` from the platform immediately lock the session.
    """
    session = await get_session(session_id, user_id=user.user_id)
    if not session:
        raise HTTPException(404, f"Session not found: {session_id}")

    confirmed = await confirm_done(session_id, user_id=user.user_id)
    if not confirmed:
        raise HTTPException(404, f"Session not found: {session_id}")

    logger.info(
        "session confirmed done user_id=%d session_id=%s",
        user.user_id,
        session_id,
    )


@router.post("/api/sessions/{session_id}/interrupt", status_code=204)
async def api_interrupt_session(
    session_id: str,
    user: OAuth2AccessToken = Depends(current_user),
):
    """Interrupt the in-flight platform turn for this session.

    Proxies to the platform's ``POST /sessions/{run_id}/interrupt`` —
    cancels the SDK turn + the inflight task but leaves the session
    alive so the user can re-input. Idempotent: clicking stop on an
    idle session is a no-op (platform returns both flags false).

    Returns 204 — the platform's ``client_interrupted`` / ``task_cancelled``
    flags are observability data only, the UI just needs to know the
    request was accepted. Frontend's idle state derives from SSE stream
    close, not from this response.

    Logged events (grep ``[interrupt-`` across backend + platform logs to
    reconstruct the user-click → thinking-cleared timeline):

    - ``[interrupt-recv]`` — request reached the backend
    - ``[interrupt-noop]`` — no platform_session_id, treated as success
    - ``[platform-interrupt]`` — round-trip + flags (in ``agent.runs``)
    - ``[interrupt-done]`` — total backend wall-clock + flags
    - ``[interrupt-failed]`` — upstream 5xx / network error
    """
    t0 = time.monotonic()
    logger.info(
        "[interrupt-recv] user_id=%d session_id=%s",
        user.user_id,
        session_id,
    )
    session = await get_session(session_id, user_id=user.user_id)
    if not session:
        logger.info(
            "[interrupt-reject] user_id=%d session_id=%s reason=not_found duration_ms=%d",
            user.user_id,
            session_id,
            int((time.monotonic() - t0) * 1000),
        )
        raise HTTPException(404, f"Session not found: {session_id}")

    set_session(session_id)

    if not session.platform_session_id:
        # No platform turn ever started — nothing to interrupt. Treat as
        # idempotent success so the UI doesn't have to gate the click.
        logger.info(
            "[interrupt-noop] user_id=%d session_id=%s reason=no_platform_session duration_ms=%d",
            user.user_id,
            session_id,
            int((time.monotonic() - t0) * 1000),
        )
        return

    try:
        result = await interrupt_run(session.platform_session_id)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            # Platform has no such run / nothing in-flight to cancel — benign
            # for a stop button. Idempotent noop (204), NOT a 502: a missing /
            # already-finished turn is not a gateway failure.
            logger.info(
                "[interrupt-noop] user_id=%d session_id=%s "
                "platform_session_id=%s reason=platform_404 duration_ms=%d",
                user.user_id,
                session_id,
                session.platform_session_id,
                int((time.monotonic() - t0) * 1000),
            )
            return
        logger.warning(
            "[interrupt-failed] user_id=%d session_id=%s "
            "platform_session_id=%s duration_ms=%d error=%r",
            user.user_id,
            session_id,
            session.platform_session_id,
            int((time.monotonic() - t0) * 1000),
            exc,
        )
        raise HTTPException(502, "interrupt upstream unavailable") from exc
    except httpx.HTTPError as exc:
        logger.warning(
            "[interrupt-failed] user_id=%d session_id=%s "
            "platform_session_id=%s duration_ms=%d error=%r",
            user.user_id,
            session_id,
            session.platform_session_id,
            int((time.monotonic() - t0) * 1000),
            exc,
        )
        # Don't surface upstream details — UI just retries via stream close.
        raise HTTPException(502, "interrupt upstream unavailable") from exc

    logger.info(
        "[interrupt-done] user_id=%d session_id=%s platform_session_id=%s "
        "client_interrupted=%s task_cancelled=%s duration_ms=%d",
        user.user_id,
        session_id,
        session.platform_session_id,
        result["client_interrupted"],
        result["task_cancelled"],
        int((time.monotonic() - t0) * 1000),
    )


@router.delete("/api/sessions/{session_id}", status_code=204)
async def api_delete_session(
    session_id: str,
    user: OAuth2AccessToken = Depends(current_user),
):
    """Delete a session.

    Cascade:
      1. Cancel any in-flight platform turn for the session's run id
         (best-effort — platform is generic compute, no per-user state).
      2. Cancel any in-process producer task feeding the SSE pubsub.
      3. Delete the datavibe DB row (cascade-deletes messages).

    Returns 204 on success; 404 when the session doesn't belong to the
    caller (same response shape as cross-user GET so existence isn't
    leaked).
    """
    session = await get_session(session_id, user_id=user.user_id)
    if not session:
        raise HTTPException(404, f"Session not found: {session_id}")

    set_session(session_id)

    # Stop any active producer first so it doesn't keep writing to a
    # row we're about to delete.
    pubsub.cancel_producer(session_id)

    # Best-effort platform cleanup — platform may not have a session if no
    # message was ever sent.
    if session.platform_session_id:
        try:
            await cancel_run(session.platform_session_id)
        except httpx.HTTPError as exc:
            logger.info(
                "platform cancel failed run_id=%s error=%s",
                session.platform_session_id,
                exc,
            )

    deleted = await delete_session(session_id, user_id=user.user_id)
    if not deleted:
        # Race: someone else deleted between get_session and delete_session.
        raise HTTPException(404, f"Session not found: {session_id}")

    # DB rows in ``session_resources`` go via ON DELETE CASCADE; the
    # on-disk mirror is independent state so we clean it here. Best-effort:
    # a leftover directory only wastes bytes, never breaks correctness.
    await remove_results_dir(session_id)

    logger.info(
        "session deleted user_id=%d session_id=%s run_id=%s",
        user.user_id,
        session_id,
        session.platform_session_id,
    )
