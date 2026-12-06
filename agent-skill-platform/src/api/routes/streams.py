"""Streaming SSE endpoints — main /chat/stream + sidecar /thinking/stream.

Both endpoints are gated by env flags so deployments can ship the change
dark and enable them per environment:

- ``STREAM_ENDPOINT_ENABLED`` controls ``POST /chat/stream``
- ``STREAM_THINKING_SIDECAR_ENABLED`` controls ``GET /thinking/stream``

When disabled, the route returns 404 (matches "endpoint does not exist"
from a client's perspective).
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator

from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse
from slowapi import Limiter

from _logging import current_client_ip, get_logger, set_session
from security import get_audit_logger

from .. import inflight, runner
from .. import sessions as sessions_mod
from .. import sse_protocol as proto
from ..chat.channel import EventChannel
from ..chat.sse import encode_event
from ..models import ChatRequest, SkillRunRequest
from ._responses import http_error
from .skills import _check_project_exists, _check_skill_declared

log = get_logger("api.routes.streams")
_audit = get_audit_logger()

# Strong references to fire-and-forget SSE producer tasks. CPython's event loop
# only holds a *weak* reference to tasks created via ``create_task``, so without
# this set the producer could be garbage-collected mid-stream (RUF006). Tasks
# self-remove on completion via the done-callback below.
_producer_tasks: set[asyncio.Task[None]] = set()


def _spawn_producer(coro) -> asyncio.Task[None]:
    task = asyncio.create_task(coro)
    _producer_tasks.add(task)
    task.add_done_callback(_producer_tasks.discard)
    return task


def _flag(name: str) -> bool:
    return os.environ.get(name, "false").lower() in ("true", "1", "yes")


def register(app: FastAPI, limiter: Limiter) -> None:

    @app.post("/api/v1/sessions/{session_id}/chat/stream")
    @limiter.limit("60/minute")
    async def chat_stream_endpoint(
        request: Request,
        session_id: str,
        req: ChatRequest,
        lang: str = "zh",
    ):
        request_id = request.state.request_id
        set_session(session_id)
        if not _flag("STREAM_ENDPOINT_ENABLED"):
            raise http_error(request_id, 404, "Streaming endpoint disabled")
        if sessions_mod.get(session_id) is None:
            raise http_error(request_id, 404, f"Session not found: {session_id}")

        prompt_fp = inflight.fingerprint(req.feedback)
        verdict, entry = await inflight.acquire_stream(
            session_id,
            prompt_fp,
            EventChannel,
        )
        if verdict == "conflict":
            _audit.warning(
                "INFLIGHT_CONFLICT path=/chat/stream session_id=%s client_ip=%s",
                session_id,
                current_client_ip(),
            )
            raise http_error(
                request_id,
                409,
                "Session has an in-flight stream with a different prompt. "
                "Wait for it to complete or query GET /api/v1/sessions/{session_id}.",
            )
        # None only on conflict (raised above) — new/attach carry a real entry.
        assert entry is not None

        # On 'new' kick off the producer; 'attach' shares the live channel.
        #
        # Register the thinking channel SYNCHRONOUSLY here, BEFORE the
        # producer task is scheduled. The previous arrangement (channel
        # registered inside ``_stream_producer`` at line 392) raced with
        # the downstream consumer: datavibe-backend's chat-stream
        # handler spawns its own ``_consume_thinking`` task on the same
        # event loop tick that this POST handler returns, and that
        # consumer issues GET /thinking/stream against us. If the
        # producer task hadn't run yet (it's only ``create_task``-d, not
        # awaited), ``inflight.get_thinking_channel`` returned None →
        # 404 → consumer gave up → user saw only fake rotation labels
        # for the entire turn. Hoisting the registration up makes the
        # channel available the moment the endpoint returns.
        if verdict == "new":
            thinking_channel = EventChannel(backlog=200)
            inflight.register_thinking_channel(session_id, thinking_channel)
            task = _spawn_producer(
                runner._stream_producer(
                    session_id=session_id,
                    feedback=req.feedback,
                    lang=lang,
                    main_channel=entry.channel,
                    thinking_channel=thinking_channel,
                )
            )
            inflight.set_stream_task(session_id, task)

        sub = await entry.channel.subscribe()

        async def _gen() -> AsyncIterator[bytes]:
            event_id = 0
            async for evt in sub:
                event_id += 1
                yield encode_event(
                    event=evt["event"],
                    id=str(event_id),
                    data=evt["data"],
                ).encode("utf-8")

        return StreamingResponse(_gen(), media_type="text/event-stream")

    @app.post("/api/v1/projects/{project_name}/conversations/{skill_name}/start/stream")
    @limiter.limit("60/minute")
    async def conversation_start_stream_endpoint(
        request: Request,
        project_name: str,
        skill_name: str,
        req: SkillRunRequest,
        lang: str = "zh",
    ):
        """SSE-streaming counterpart of POST /conversations/{skill}/start.

        Allocates a fresh ``session_id``, kicks off
        ``runner._run_skill_stream_producer`` and returns the SSE event
        stream. The first event is a synthetic ``session_id`` frame so
        clients learn the session id before any turn-level events arrive.
        """
        request_id = request.state.request_id
        if not _flag("STREAM_ENDPOINT_ENABLED"):
            raise http_error(request_id, 404, "Streaming endpoint disabled")

        # Same skill-declaration gate as the sync/async start endpoints — keep
        # the three start paths consistent so an undeclared skill can't be
        # invoked via the streaming endpoint.
        _check_project_exists(request_id, project_name)
        _check_skill_declared(request_id, project_name, skill_name)

        session_id = sessions_mod.new_session_id()
        set_session(session_id)

        prompt_fp = inflight.fingerprint(req.topic)
        verdict, entry = await inflight.acquire_stream(
            session_id,
            prompt_fp,
            EventChannel,
        )
        # A freshly-allocated session_id can never collide; treat anything
        # other than 'new' as a server-side bug rather than client conflict.
        if verdict != "new":
            raise http_error(
                request_id,
                500,
                f"Unexpected inflight verdict for new session_id: {verdict}",
            )
        assert entry is not None  # 'new' carries a real entry

        # Subscribe first (the channel drops events when nobody's
        # listening), then publish the synthetic session_id frame so
        # it's the first event delivered to the subscriber.
        sub = await entry.channel.subscribe()
        await entry.channel.publish(
            {
                "event": proto.EVENT_SESSION_ID,
                "data": {"session_id": session_id},
            }
        )

        # See ``conversation_continue_stream_endpoint`` above for why the
        # register happens here synchronously rather than inside the
        # producer task — same thinking-sidecar race applies for the
        # first turn (datavibe-backend's _consume_thinking issues GET
        # /thinking the moment it receives our ``session_id`` event).
        thinking_channel = EventChannel(backlog=200)
        inflight.register_thinking_channel(session_id, thinking_channel)
        task = _spawn_producer(
            runner._run_skill_stream_producer(
                session_id=session_id,
                skill_name=skill_name,
                topic=req.topic,
                project_name=project_name,
                lang=lang,
                main_channel=entry.channel,
                thinking_channel=thinking_channel,
                upstream=req.upstream,
                attachments=req.attachments,
            )
        )
        inflight.set_stream_task(session_id, task)

        async def _gen() -> AsyncIterator[bytes]:
            event_id = 0
            async for evt in sub:
                event_id += 1
                yield encode_event(
                    event=evt["event"],
                    id=str(event_id),
                    data=evt["data"],
                ).encode("utf-8")

        return StreamingResponse(_gen(), media_type="text/event-stream")

    @app.get("/api/v1/sessions/{session_id}/thinking/stream")
    @limiter.limit("60/minute")
    async def thinking_stream_endpoint(
        request: Request,
        session_id: str,
        lang: str = "zh",
    ):
        request_id = request.state.request_id
        set_session(session_id)
        if not _flag("STREAM_THINKING_SIDECAR_ENABLED"):
            raise http_error(request_id, 404, "Thinking sidecar disabled")
        # Do NOT check ``sessions_mod.get`` here: the session row is only
        # upserted in ``runner/stream.py`` AFTER the turn completes, but
        # the sidecar must be subscribable from the first ``thinking_delta``.
        # Channel registration (below) is the authoritative liveness signal —
        # it's registered synchronously before the producer task is scheduled.
        # Bridges the common race where the caller spawns POST /chat/stream
        # and GET /thinking/stream on the same event-loop tick — without
        # this await, ~50% of turns 404 here on attempt 1 and the caller's
        # 20× retry loop (datavibe-backend `_consume_thinking`) burns ~0.5s
        # before recovering. Bound the wait (default 1.5s) so a genuinely-
        # absent session still gets a clean 404 rather than hanging on the
        # connection. Override via env for slow CI.
        wait_seconds = float(
            os.environ.get(
                "THINKING_CHANNEL_WAIT_SECONDS",
                "1.5",
            )
        )
        channel = await inflight.await_thinking_channel(
            session_id,
            timeout=wait_seconds,
        )
        if channel is None:
            # Beyond the race window — there is genuinely no in-flight turn
            # for this session.
            raise http_error(
                request_id,
                404,
                "No in-flight turn for this session — sidecar has nothing to "
                "stream. Start a /chat/stream first.",
                expected=True,
            )

        sub = await channel.subscribe()

        async def _gen() -> AsyncIterator[bytes]:
            event_id = 0
            async for evt in sub:
                event_id += 1
                yield encode_event(
                    event=evt["event"],
                    id=str(event_id),
                    data=evt["data"],
                ).encode("utf-8")
            event_id += 1
            yield encode_event(
                event="done",
                id=str(event_id),
                data={},
            ).encode("utf-8")

        return StreamingResponse(_gen(), media_type="text/event-stream")
