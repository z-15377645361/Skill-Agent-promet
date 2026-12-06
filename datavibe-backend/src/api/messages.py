"""POST /api/sessions/{id}/messages — send a user message.

Drives the platform via the streaming producers in ``src.streaming``.
Returns immediately with ``status=queued``; the frontend listens to the
SSE stream for actual progress.
"""

from __future__ import annotations

import asyncio
import logging

import httpx
from colab_sso import OAuth2AccessToken
from fastapi import APIRouter, Depends, HTTPException

from src import streaming
from src.agent import poll_run
from src.auth import current_user
from src.credit import is_user_over_quota
from src.models import SendMessageRequest, SendMessageResponse
from src.observability import set_session
from src.ratelimit import rate_limit_send_message
from src.sessions import add_message, get_last_message_id, get_session

router = APIRouter()
logger = logging.getLogger("datavibe.api.messages")


@router.post(
    "/api/sessions/{session_id}/messages",
    response_model=SendMessageResponse,
)
async def api_send_message(
    session_id: str,
    req: SendMessageRequest,
    user: OAuth2AccessToken = Depends(current_user),
    # Per-user 429 budget. ``rate_limit_send_message`` re-resolves
    # ``current_user`` internally; FastAPI dedupes the dependency call so
    # we still only introspect the SSO token once per request.
    _rl: None = Depends(rate_limit_send_message),
):
    # Bind session_id to the contextvar so every log line below — and
    # any deferred work (e.g. streaming producer spawned downstream) —
    # carries it without each call site repeating the prefix.
    set_session(session_id)
    # ``get_session`` (per-session table) and ``is_user_over_quota``
    # (per-user quota table) are independent reads — run them in
    # parallel so the user pays one RTT instead of two for the per-turn
    # hot path. If either raises, the other awaits cancellation
    # naturally; nothing is committed yet.
    session, over_quota = await asyncio.gather(
        get_session(session_id, user_id=user.user_id),
        is_user_over_quota(user_id=user.user_id),
    )
    if not session:
        raise HTTPException(404, f"Session not found: {session_id}")
    if session.done and session.user_confirmed_done:
        raise HTTPException(400, "Session is already done")
    # Block BEFORE persisting the message + spawning the streaming
    # producer so an over-quota user can't queue another (expensive)
    # turn against the platform.
    if over_quota:
        raise HTTPException(
            402,
            "Credit 余额不足,无法继续发送消息。请联系管理员升级额度——"
            "已消耗的 token 不会随会话删除归还。",
        )

    # Reject immediately if a previous turn is still in flight — both
    # first and continued turns. Without this, two rapid requests (double
    # click, network retry) both pass the session.done check, both add
    # their message to the DB, both spawn a producer — the second
    # producer's _spawn_with_inflight cancels the first and the second
    # HTTP response returns 200 "发送成功" while its producer is killed
    # moments later. The fix: if _inflight already has an entry for this
    # session, reject with 409 so the frontend's retry logic fires
    # naturally and the user sees the pending turn complete before their
    # message is retried.
    if streaming.get_inflight(session_id) is not None:
        logger.info(
            "send_message rejected reason=409 session_id=%s previous turn still in flight",
            session_id,
        )
        raise HTTPException(
            409,
            "上一条消息还在处理中，请等待完成后再发送。",
        )

    # Optimistic-concurrency / stale-view guard. The client sends the id of
    # the last message it has rendered; if that no longer matches the
    # session's tail, the client missed a reply (typically a dropped SSE
    # ``message`` event — confirmed reproducible, a page reload surfaces it).
    # Reject so the user reviews the missed reply before this message is
    # processed, rather than blind-sending against a stale view. ``None``
    # (first message / opt-out) skips the check. Distinct ``code`` so the
    # frontend tells this apart from the in-flight 409 above.
    if req.expected_last_message_id is not None:
        tail_id = await get_last_message_id(session_id)
        if tail_id != req.expected_last_message_id:
            logger.info(
                "send_message rejected reason=stale_messages session_id=%s "
                "client_tail=%s server_tail=%s",
                session_id,
                req.expected_last_message_id,
                tail_id,
            )
            # Structured detail (vs the string detail of the in-flight 409
            # above) so the frontend tells the two apart by ``code``. The
            # client recovers by refetching the session — that restores the
            # missed reply AND any session_state change it carried, and rolls
            # back its optimistic append in one step — so we don't embed the
            # transcript here.
            raise HTTPException(
                409,
                detail={
                    "code": "stale_messages",
                    "message": "刚收到新回复，请确认后再发送。",
                },
            )

    user_msg = await add_message(session_id, "user", req.content)

    if session.platform_session_id is None:
        # First message — drive the platform's first-turn streaming endpoint
        # (/start/stream). The platform allocates the session_id on its
        # side and emits it as the first SSE frame; the streamer captures
        # and persists it as our ``platform_session_id`` before any other
        # event reaches the translator.
        logger.info(
            "first turn dispatched session_id=%s user_id=%d skill=%s",
            session_id,
            user.user_id,
            session.skill_name,
        )
        streaming.spawn_first_turn(
            session_id=session_id,
            skill_name=session.skill_name,
            topic=session.topic,
            project_name=session.project_name,
        )
    else:
        # Continued turn — use the streaming path. The platform's
        # /chat/stream endpoint creates the in-flight turn itself, so we
        # do NOT call /continue first; the streamer's POST is the trigger.
        # Reject the request early if a previous turn is still in flight,
        # mirroring the existing 409 behaviour so the frontend's UX
        # (button enable/disable) doesn't change.
        try:
            status = await poll_run(session.platform_session_id)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                # The platform TTL-evicted this session (default 24h idle), so
                # it no longer exists there. Fail loud instead of swallowing the
                # 404 as "done": otherwise we'd dispatch a continued turn against
                # the dead platform_session_id, the platform 404s the
                # /chat/stream POST too, and the user sees a misleading
                # "streaming endpoint disabled" error. Structured detail (code)
                # — mirroring the stale_messages 409 — lets the frontend tell
                # this 410 apart from other 410s (e.g. an expired share link)
                # and guide the user to start a new conversation.
                logger.info(
                    "continued turn rejected reason=platform_session_expired "
                    "session_id=%s run_id=%s",
                    session_id,
                    session.platform_session_id,
                )
                raise HTTPException(
                    410,
                    detail={
                        "code": "platform_session_expired",
                        "message": (
                            "此会话已过期（服务端闲置超时已被清理），无法继续。请新建会话重新开始。"
                        ),
                    },
                ) from exc
            # Other HTTP errors (5xx / unexpected status): keep the optimistic
            # behaviour of treating the turn as not-in-flight so the send still
            # proceeds.
            status = {"status": "done"}
        except httpx.HTTPError:
            status = {"status": "done"}
        if status["status"] in ("queued", "running", "interrupted_resumable"):
            logger.info(
                "continued turn rejected reason=409 session_id=%s run_id=%s platform_status=%s",
                session_id,
                session.platform_session_id,
                status["status"],
            )
            raise HTTPException(
                409,
                f"Run {session.platform_session_id} is already {status['status']}",
            )

        logger.info(
            "continued turn dispatched session_id=%s user_id=%d run_id=%s",
            session_id,
            user.user_id,
            session.platform_session_id,
        )
        streaming.spawn_continued_turn(
            session_id,
            session.platform_session_id,
            req.content,
        )

    return SendMessageResponse(
        session_id=session_id,
        status="queued",
        message_id=user_msg.id,
    )
