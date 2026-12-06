"""Resource endpoints — list + download served from local mirror.

Architecture invariant: the browser MUST NOT see a platform URL, and the
backend MUST NOT depend on the platform's availability to serve a
previously-finished session. Resources captured at SSE-done time live in
``DATAVIBE_RESULTS_DIR/{session_id}/{resource_id}`` with metadata in the
``session_resources`` table; both endpoints read from there.

Lazy migration: a session that finished before this feature shipped (or
one whose capture failed) has zero rows in ``session_resources``. The
list endpoint triggers a synchronous capture in that case so the very
first click on the sidebar entry returns a populated list — anything
async would still leave the user with an empty right panel.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from colab_sso import OAuth2AccessToken
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse

from src.auth import current_user
from src.models import ConversationSession
from src.observability import set_session
from src.results import (
    capture_resources,
    get_captured,
    list_captured,
    result_file_path,
)
from src.sessions import _connect, get_session

router = APIRouter()
logger = logging.getLogger("datavibe.api.resources")


def _cstnow() -> datetime:
    return datetime.now(timezone(timedelta(hours=8)))


async def _ensure_owned_session(session_id: str, user_id: int):
    """Load + ownership-check a session. 404 (not 403) on cross-user."""
    session = await get_session(session_id, user_id=user_id)
    if not session:
        raise HTTPException(404, f"Session not found: {session_id}")
    return session


async def _ensure_captured(session: ConversationSession) -> None:
    """Refresh the local mirror against the platform before serving.

    Runs on every list request (not just when local rows are missing): the
    SSE-done capture trigger can miss a regenerated deliverable — e.g. when
    the final CSIP marker only arrived on the platform's retry drain, the
    ``is_final`` ``state`` frame never reaches us and ``schedule_capture``
    never fires — so the read path is the backstop that guarantees the right
    panel reflects the latest platform bytes.

    Cheap + safe to call always: ``capture_resources`` diffs the platform's
    ``content_hash`` and only re-downloads deliverables that actually changed,
    is per-session locked + idempotent, and **fail-soft** — a platform 5xx /
    outage logs + returns 0, and we fall back to serving the existing local
    mirror (the decoupling invariant in this module's header still holds: a
    platform outage degrades to "possibly-stale local", never to a read
    failure). No-op when there is no platform run to capture from.
    """
    if not session.platform_session_id:
        return
    logger.info(
        "capture refresh triggered session_id=%s run_id=%s done=%s",
        session.id,
        session.platform_session_id,
        session.done,
    )
    await capture_resources(session.id, session.platform_session_id)


async def _validate_share_link_access(
    hash: str,
    session_id: str,
    resource_id: str,
    user_id: int,
) -> None:
    """Validate a share link hash for resource access.

    Raises HTTPException(404) if hash not found.
    Raises HTTPException(410) if hash expired.
    Raises HTTPException(403) if user is not owner and not the claimed user.
    """
    async with _connect() as db:
        async with db.execute(
            "SELECT original_uri, owner_id, allowed_user_id, expires_at FROM share_links WHERE hash = ?",
            (hash,),
        ) as cur:
            row = await cur.fetchone()

    if not row:
        raise HTTPException(404, "Share link not found")

    original_uri, owner_id, allowed_user_id, expires_at = row

    # Handle NULL allowed_user_id from SQLite
    if allowed_user_id is None:
        allowed_user_id = 0

    expires_dt = datetime.fromisoformat(expires_at)
    # Ensure timezone-aware comparison with CST
    if expires_dt.tzinfo is None:
        expires_dt = expires_dt.replace(tzinfo=timezone(timedelta(hours=8)))

    if _cstnow() > expires_dt:
        raise HTTPException(410, "Share link has expired")

    expected_uri = f"/api/sessions/{session_id}/resources/{resource_id}"
    if original_uri != expected_uri:
        raise HTTPException(400, "Share link URI mismatch")

    if user_id != owner_id and user_id != allowed_user_id:
        raise HTTPException(403, "You are not authorized to access this share link")


@router.get("/api/sessions/{session_id}/resources")
async def api_get_session_resources(
    session_id: str,
    user: OAuth2AccessToken = Depends(current_user),
) -> dict:
    """List captured resources for a session.

    Returns ``{"resources": [...]}`` with same-origin ``download_url``
    paths the browser hits through this backend. Always refreshes the
    local mirror against the platform first (``_ensure_captured`` →
    content-hash diff, fail-soft) so a regenerated report never shows
    stale even when the SSE-done capture trigger missed it. Empty when
    the session has no platform run id or platform returned nothing.
    """
    set_session(session_id)
    session = await _ensure_owned_session(session_id, user.user_id)

    await _ensure_captured(session)
    rows = await list_captured(session_id)

    return {"resources": [r.model_dump() for r in rows]}


@router.get("/api/sessions/{session_id}/resources/{resource_id}")
async def api_get_resource(
    session_id: str,
    resource_id: str,
    share_hash: str | None = Query(None, alias="hash"),
    user: OAuth2AccessToken = Depends(current_user),
):
    """Serve a single resource's bytes from the local mirror.

    Supports optional share link access via ?hash= query param:
    - If hash is provided, validates the claim (owner or claimed user only)
    - Falls back to normal session ownership check if no hash

    The captured row is the source of truth for content-type +
    user-facing filename. Triggers a lazy capture if the row is missing
    (same fallback as the list endpoint, narrower scope) so a direct hit
    on a download URL still works for a session that hasn't been migrated
    yet. 404 when the resource was never produced or capture
    legitimately couldn't fetch it.
    """
    set_session(session_id)

    if share_hash:
        await _validate_share_link_access(share_hash, session_id, resource_id, user.user_id)
    else:
        await _ensure_owned_session(session_id, user.user_id)

    row = await get_captured(session_id, resource_id)
    if not row:
        session = await get_session(session_id, user_id=user.user_id)
        if session:
            await _ensure_captured(session)
        row = await get_captured(session_id, resource_id)
    if not row:
        raise HTTPException(404, f"Resource not found: {resource_id}")

    path = result_file_path(session_id, resource_id)
    if not path.exists():
        logger.error(
            "captured row present but file missing session=%s rid=%s path=%s",
            session_id,
            resource_id,
            path,
        )
        raise HTTPException(502, "Resource file unavailable")

    original_name = row["original_name"]
    return FileResponse(
        path=path,
        media_type=row["media_type"],
        headers={
            "Content-Disposition": (
                f'inline; filename="{original_name}"; '
                f"filename*=UTF-8''{quote(original_name, safe='')}"
            ),
        },
    )
