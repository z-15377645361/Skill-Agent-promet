"""Session lifecycle: chat, continue, status, list, delete."""

from __future__ import annotations

import asyncio
import time

from fastapi import FastAPI, Request
from slowapi import Limiter

from _logging import current_client_ip, get_logger, set_session
from security import PromptInjectionError, get_audit_logger

from .. import inflight, runner
from .. import sessions as sessions_mod
from ..models import (
    AsyncContinueRequest,
    AsyncContinueResponse,
    AsyncStatusResponse,
    ChatRequest,
    ChatResponse,
    InterruptResponse,
)
from ._responses import http_error, to_chat_response

log = get_logger("api.routes.sessions")
_audit = get_audit_logger()


def register(app: FastAPI, limiter: Limiter) -> None:
    @app.post("/api/v1/sessions/{session_id}/chat", response_model=ChatResponse)
    @limiter.limit("60/minute")
    async def chat_endpoint(request: Request, session_id: str, req: ChatRequest):
        request_id = request.state.request_id
        set_session(session_id)
        log.info("[recv-chat] feedback_len=%d", len(req.feedback))

        # In-flight concurrency control:
        # - same session_id + same prompt fingerprint → attach to running task
        #   (idempotent retry / network reconnect path)
        # - same session_id + different prompt → 409 conflict
        # - no in-flight → register new task atomically
        # See ``api/inflight.py`` for the race-free registration semantics.
        prompt_fp = inflight.fingerprint(req.feedback)
        verdict, entry = await inflight.acquire(
            session_id,
            prompt_fp,
            lambda: asyncio.create_task(
                runner.chat(session_id=session_id, feedback=req.feedback),
            ),
        )

        # Trace the three-way decision so client retries (network reconnect /
        # idempotent retry) are observable. ``attach`` means we hooked onto
        # an already-running task — useful for debugging "user clicked send
        # twice, why is the second one fast".
        log.info("[inflight-verdict] verdict=%s prompt_fp=%s", verdict, prompt_fp[:8])
        if verdict == "conflict":
            log.warning(
                "[chat] in-flight conflict — different prompt for active session"
            )
            _audit.warning(
                "INFLIGHT_CONFLICT path=/chat session_id=%s client_ip=%s",
                session_id,
                current_client_ip(),
            )
            raise http_error(
                request_id,
                409,
                "Session has an in-flight turn with a different prompt. "
                "Wait for it to complete or query GET /api/v1/sessions/{session_id}.",
            )

        # Both 'new' and 'attach' carry a real entry (None only on conflict,
        # which raised above).
        assert entry is not None
        try:
            result = await entry.task
        except ValueError as exc:
            raise http_error(request_id, 404, str(exc)) from exc
        except PromptInjectionError as exc:
            raise http_error(request_id, 400, str(exc)) from exc
        except Exception as exc:
            log.exception("[unhandled-exception] chat endpoint")
            # Never surface upstream provider errors (429 quote msgs, 402 plan
            # limits, internal error text) to clients.  Log the real cause
            # server-side; return a generic message on the wire.
            raise http_error(
                request_id, 500, "Service temporarily unavailable. Please retry."
            ) from exc
        return to_chat_response(result)

    @app.post(
        "/api/v1/sessions/{session_id}/continue",
        response_model=AsyncContinueResponse,
        status_code=202,
    )
    @limiter.limit("60/minute")
    async def continue_async_endpoint(
        request: Request, session_id: str, req: AsyncContinueRequest
    ):
        request_id = request.state.request_id
        set_session(session_id)
        log.info("[recv-chat-async] feedback_len=%d", len(req.feedback))

        # Validate up front — the inflight factory runs inside a lock and
        # can't surface async errors cleanly; bouncing 404 here also avoids
        # registering a doomed task.
        if sessions_mod.get(session_id) is None:
            raise http_error(request_id, 404, f"Session not found: {session_id}")

        # Same in-flight semantics as /chat, but the response is just an ack —
        # the caller polls GET /api/v1/sessions/{id} for the actual result.
        prompt_fp = inflight.fingerprint(req.feedback)
        verdict, _entry = await inflight.acquire(
            session_id,
            prompt_fp,
            lambda: _kick_off_continue(session_id, req.feedback),
        )

        log.info("[inflight-verdict] verdict=%s prompt_fp=%s", verdict, prompt_fp[:8])
        if verdict == "conflict":
            log.warning(
                "[continue] in-flight conflict — different prompt for active session"
            )
            _audit.warning(
                "INFLIGHT_CONFLICT path=/continue session_id=%s client_ip=%s",
                session_id,
                current_client_ip(),
            )
            raise http_error(
                request_id,
                409,
                "Session has an in-flight turn with a different prompt. "
                "Wait for it to complete or query GET /api/v1/sessions/{session_id}.",
            )

        # 'new' = task scheduled this call; 'attach' = idempotent retry,
        # the existing task is still running. Both surface the same shape.
        return AsyncContinueResponse(
            session_id=session_id,
            status=sessions_mod.TurnStatus.QUEUED.value,
        )

    @app.get("/api/v1/sessions/{session_id}", response_model=AsyncStatusResponse)
    @limiter.limit("300/minute")
    async def session_status(request: Request, session_id: str):
        set_session(session_id)
        meta = sessions_mod.get(session_id)
        if meta is None:
            raise http_error(
                request.state.request_id, 404, f"Session not found: {session_id}"
            )
        turn = sessions_mod.get_turn_status(session_id) or {}
        turn_result = turn.get("result")
        live_total_tokens = (
            turn_result.get("total_tokens") if isinstance(turn_result, dict) else None
        )
        return AsyncStatusResponse(
            session_id=session_id,
            skill_name=meta.get("skill_name"),
            project_name=meta.get("project_name"),
            created_at=meta.get("created_at"),
            last_active_at=meta.get("last_active_at"),
            status=meta.get("status", "active"),
            # Idempotency key + persisted message (survive restart; from the row).
            turn_seq=meta.get("turn_seq", 0) or 0,
            message=meta.get("last_message"),
            total_tokens=live_total_tokens or meta.get("last_total_tokens"),
            # Last committed CSIP state — lets a recovering consumer decide
            # auto-continue vs gate-pause without the streaming state event.
            session_state=meta.get("session_state"),
            # Canonical axis-2 fields + deprecated async_* aliases (same values).
            turn_status=turn.get("status"),
            turn_result=turn_result,
            turn_error=turn.get("error"),
            turn_error_code=turn.get("error_code"),
            async_status=turn.get("status"),
            async_result=turn.get("result"),
            async_error=turn.get("error"),
            async_error_code=turn.get("error_code"),
        )

    @app.post(
        "/api/v1/sessions/{session_id}/interrupt",
        response_model=InterruptResponse,
    )
    @limiter.limit("60/minute")
    async def interrupt_session_endpoint(request: Request, session_id: str):
        """Cancel the in-flight turn without closing the session.

        Synchronous: blocks until the SDK-level interrupt is sent AND the
        inflight task has unwound (or a 5s safety timeout fires). When this
        endpoint returns, the next ``/chat`` or ``/continue`` is safe to
        send — the session resumes via SDK ``resume=`` from the last
        persisted turn; the cancelled turn is dropped, not committed.

        Use case: user sent a message, the LLM is still working, user wants
        to stop and re-input. Unlike ``DELETE /sessions/{id}`` which closes
        the session entirely, this leaves the session alive.

        Idempotent on idle sessions — both flags come back ``false``, status
        200, no error. That makes a "click stop" UI safe to wire to this
        endpoint without state checks on the caller.
        """
        request_id = request.state.request_id
        set_session(session_id)
        log.info("[interrupt-recv] session=%s", session_id)
        t0 = time.monotonic()
        # An in-flight turn may have no persisted session row yet —
        # ``run_skill`` upserts only at turn-done, so the FIRST turn (exactly
        # when "click stop" matters) has nothing in the session store. Gate on
        # the inflight registry too: 404 only when there is neither a known
        # session NOR an in-flight turn/stream to cancel. Without this, the
        # interrupt endpoint 404s the very case it exists for.
        known = sessions_mod.get(session_id) is not None
        in_flight = (
            inflight.get(session_id) is not None
            or inflight.get_stream(session_id) is not None
        )
        if not known and not in_flight:
            log.info(
                "[interrupt-reject] session=%s reason=not_found duration_ms=%d",
                session_id,
                int((time.monotonic() - t0) * 1000),
            )
            raise http_error(request_id, 404, f"Session not found: {session_id}")
        result = await runner.interrupt_turn(session_id)
        log.info(
            "[interrupt-reply] session=%s client_interrupted=%s task_cancelled=%s "
            "total_ms=%d",
            session_id,
            result["client_interrupted"],
            result["task_cancelled"],
            int((time.monotonic() - t0) * 1000),
        )
        return InterruptResponse(session_id=session_id, **result)

    @app.delete("/api/v1/sessions/{session_id}")
    @limiter.limit("100/minute")
    async def delete_session(request: Request, session_id: str):
        set_session(session_id)
        cancelled = await sessions_mod.cancel(session_id)
        closed = await sessions_mod.close(session_id)
        if not (cancelled or closed):
            raise http_error(
                request.state.request_id, 404, f"Session not found: {session_id}"
            )
        log.info("[session-deleted]")
        return {"message": "Session deleted", "session_id": session_id}

    @app.get("/api/v1/sessions")
    @limiter.limit("100/minute")
    async def list_sessions_endpoint(request: Request):
        return {"sessions": sessions_mod.list_all()}


def _kick_off_continue(session_id: str, feedback: str) -> asyncio.Task:
    """Schedule the async continuation and return a Task that resolves when
    the chat turn actually completes (not when scheduling completes).

    ``inflight.acquire`` calls this factory inside its lock; the factory must
    return synchronously. ``runner.continue_async`` is async because it writes
    QUEUED status to SQLite before spawning the inner task — so we wrap both
    the scheduling await and the inner-task await inside one outer Task. The
    inflight registry's done-callback fires when the wrapper resolves, which
    is the right moment to free the session for the next turn.
    """

    async def _outer():
        inner_task = await runner.continue_async(
            session_id=session_id, feedback=feedback
        )
        return await inner_task

    return asyncio.create_task(_outer())
