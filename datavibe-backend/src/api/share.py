"""Share links — short URL generation and access.

Short URL flow:
    POST /api/share          → create a share link (validates ownership)
    GET  /short/{hash}       → access short link (login required, claim logic)
    GET  /api/sessions/.../resources/{rid}?hash=xxx  → validate claim + serve

Share model (stored in SQLite share_links table):
    hash          TEXT PRIMARY KEY — base62 8-char generated ID
    original_uri  TEXT NOT NULL    — the resource URI being shared
    owner_id      INTEGER NOT NULL — user who created the share
    allowed_user_id INTEGER        — first visitor who claimed it (null = unclaimed)
    created_at    TEXT NOT NULL    — ISO timestamp
    expires_at    TEXT NOT NULL    — ISO timestamp, default 3 days from creation

Claim logic:
    - owner access → always allowed, no claim
    - unclaimed (allowed_user_id=null) → first visitor atomically claims it
    - claimed to visitor → allowed
    - otherwise → 403 forbidden
"""

from __future__ import annotations

import logging
import secrets
from datetime import datetime, timedelta, timezone

from colab_sso import OAuth2AccessToken
from fastapi import APIRouter, Body, Depends, HTTPException, Request
from pydantic import BaseModel
from starlette.responses import RedirectResponse

from src.auth import current_user
from src.sessions import _connect, get_session

router = APIRouter()
logger = logging.getLogger("datavibe.api.share")

_HASH_CHARSET = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
_HASH_LENGTH = 8
_DEFAULT_TTL_DAYS = 3


def _cstnow() -> datetime:
    return datetime.now(timezone(timedelta(hours=8)))


def _generate_hash() -> str:
    result = []
    for _ in range(_HASH_LENGTH):
        result.append(_HASH_CHARSET[secrets.randbelow(62)])
    return "".join(result)


class ShareLinkResponse(BaseModel):
    hash: str
    short_url: str
    original_uri: str
    expires_at: str


def _validate_resource_uri(uri: str) -> tuple[str, str]:
    parts = uri.strip("/").split("/")
    if len(parts) != 5 or parts[0] != "api" or parts[1] != "sessions" or parts[3] != "resources":
        raise HTTPException(400, "Invalid resource URI format")
    return parts[2], parts[4]


@router.post("/api/share", response_model=ShareLinkResponse)
async def create_share_link(
    request: Request,
    body: dict = Body(...),
    user: OAuth2AccessToken = Depends(current_user),
):
    """Create a share link for a resource.

    Validates that:
    1. caller is authenticated
    2. the session_id in the URI belongs to the caller
    3. the resource exists in the session

    If an unclaimed, unexpired share link already exists for this user's
    resource, return the existing one (refresh expiry). Otherwise create new.
    """
    uri = body.get("uri")
    if not uri:
        raise HTTPException(400, "uri is required in body")

    session_id, resource_id = _validate_resource_uri(uri)

    session = await get_session(session_id, user_id=user.user_id)
    if not session:
        raise HTTPException(404, "Session not found")

    from src.results import get_captured

    row = await get_captured(session_id, resource_id)
    if not row:
        raise HTTPException(404, "Resource not found in session")

    cst = _cstnow()
    expires_at = cst + timedelta(days=_DEFAULT_TTL_DAYS)

    async with _connect() as db:
        # Check for existing unclaimed, unexpired link for this user+resource
        async with db.execute(
            """SELECT hash, expires_at FROM share_links
               WHERE original_uri = ? AND owner_id = ? AND allowed_user_id IS NULL
               ORDER BY created_at DESC LIMIT 1""",
            (uri, user.user_id),
        ) as cur:
            existing = await cur.fetchone()

        if existing:
            hash_val = existing[0]
            # Refresh expiry
            await db.execute(
                "UPDATE share_links SET expires_at = ? WHERE hash = ?",
                (expires_at.isoformat(), hash_val),
            )
            await db.commit()
        else:
            for _ in range(10):
                hash_val = _generate_hash()
                try:
                    await db.execute(
                        """
                        INSERT INTO share_links (hash, original_uri, owner_id, created_at, expires_at)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (hash_val, uri, user.user_id, cst.isoformat(), expires_at.isoformat()),
                    )
                    await db.commit()
                    break
                except Exception:
                    continue
            else:
                raise HTTPException(500, "Failed to generate unique share link")

    # Build full short URL with host
    host = request.headers.get("host", "datavibe.aquria-dev.cn")
    scheme = request.headers.get("x-forwarded-proto", "https")
    prefix = request.scope.get("root_path", "")
    short_url = f"{scheme}://{host}{prefix}/api/short/{hash_val}"

    logger.info(
        "share link created/refreshed hash=%s owner=%d uri=%s expires=%s",
        hash_val,
        user.user_id,
        uri,
        expires_at.isoformat(),
    )

    return ShareLinkResponse(
        hash=hash_val,
        short_url=short_url,
        original_uri=uri,
        expires_at=expires_at.isoformat(),
    )


@router.get("/api/short/{hash}")
async def access_short_link(
    hash: str,
    request: Request,
    user: OAuth2AccessToken = Depends(current_user),
):
    """Access a share link.

    Logic:
    1. If not authenticated → redirect to login with ?next= pointing back
    2. If hash not found → 404
    3. If hash expired → 410 gone
    4. If visitor == owner → redirect to original_uri?hash=<hash>
    5. If allowed_user_id == null → atomic claim (first visitor wins)
    6. If allowed_user_id == visitor → redirect
    7. Otherwise → 403 forbidden
    """
    async with _connect() as db:
        async with db.execute(
            "SELECT hash, original_uri, owner_id, allowed_user_id, expires_at FROM share_links WHERE hash = ?",
            (hash,),
        ) as cur:
            row = await cur.fetchone()

    if not row:
        raise HTTPException(404, "Share link not found")

    hash_val, original_uri, owner_id, allowed_user_id, expires_at_str = row
    expires_dt = datetime.fromisoformat(expires_at_str)
    if expires_dt.tzinfo is None:
        expires_dt = expires_dt.replace(tzinfo=timezone(timedelta(hours=8)))

    if _cstnow() > expires_dt:
        raise HTTPException(410, "Share link has expired")

    visitor_id = user.user_id

    # Owner always has access
    if visitor_id == owner_id:
        prefix = request.scope.get("root_path", "")
        target = f"{prefix}{original_uri}?hash={hash_val}"
        return RedirectResponse(target, status_code=302)

    # Claim logic for non-owner visitors
    if allowed_user_id is None:
        async with (
            _connect() as db,
            db.execute(
                """
                UPDATE share_links
                SET allowed_user_id = ?
                WHERE hash = ? AND allowed_user_id IS NULL
                """,
                (visitor_id, hash_val),
            ) as cur,
        ):
            await db.commit()
            rows_affected = cur.rowcount

        if rows_affected == 0:
            raise HTTPException(403, "Share link already claimed by another user")

        logger.info("share link claimed hash=%s visitor=%d", hash_val, visitor_id)
        prefix = request.scope.get("root_path", "")
        target = f"{prefix}{original_uri}?hash={hash_val}"
        return RedirectResponse(target, status_code=302)

    if allowed_user_id == visitor_id:
        prefix = request.scope.get("root_path", "")
        target = f"{prefix}{original_uri}?hash={hash_val}"
        return RedirectResponse(target, status_code=302)

    raise HTTPException(403, "You are not authorized to access this share link")
