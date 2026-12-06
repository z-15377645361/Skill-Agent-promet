"""SSE endpoints — main session stream + thinking sidecar.

Both endpoints are passive subscribers: they don't kick off platform work
themselves (that's done by ``POST /api/sessions/{id}/messages``). The
main stream subscribes to the in-process pubsub fed by the producers in
``src.streaming``; the thinking sidecar opens its own per-client SSE
connection straight to the platform's ``/thinking/stream``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time

from colab_sso import OAuth2AccessToken
from fastapi import APIRouter, Depends, HTTPException, Request
from sse_starlette.sse import EventSourceResponse

from src import pubsub
from src.auth import current_user
from src.observability import set_session
from src.sessions import get_messages, get_session
from src.streaming import (
    get_inflight,
    is_orphaned_inflight,
    spawn_recovery_turn,
    thinking_topic,
)

router = APIRouter()
logger = logging.getLogger("datavibe.api.stream")


def _should_close_after(event: dict) -> bool:
    """Whether this event terminates the SSE connection.

    ``error`` always closes. ``done`` closes EXCEPT when it carries
    ``auto_continue=true`` — that means the producer's ``finally`` already
    spawned the next turn (auto-stage), whose ``phase`` / ``text_delta`` /
    ``message`` events must keep flowing on THIS same socket. Closing there
    forced the browser's native EventSource to reconnect; the connect-replay
    never re-sends the assistant ``message``, so a turn that finished inside
    the reconnect window lost its result to the live UI until a refresh.
    A non-JSON ``done`` payload closes defensively (never wedge the socket)."""
    name = event.get("event") if isinstance(event, dict) else None
    if name == "error":
        return True
    if name != "done":
        return False
    data = event.get("data")
    if not isinstance(data, str):
        return True
    try:
        payload = json.loads(data)
    except (json.JSONDecodeError, TypeError):
        return True
    return not payload.get("auto_continue", False)


async def _final_assistant_message_event(session_id: str) -> dict | None:
    """SSE ``message`` event for the latest assistant reply, IFF it is the
    transcript tail. Replayed on connect when no turn is in flight so a late
    or reconnecting subscriber recovers a result it missed on the live
    broadcast — that broadcast is fire-and-forget and was otherwise
    unrecoverable without a full page refresh (only session_state /
    turn_resume are replayed). Returns ``None`` when the tail is a user
    message (a turn is mid-flight or failed — nothing completed to recover)
    or the session has no messages. Idempotent on the client: the frontend
    de-dupes ``message`` events by id, so replaying one it already rendered
    is a no-op."""
    msgs = await get_messages(session_id)
    if not msgs or msgs[-1].role != "assistant":
        return None
    last = msgs[-1]
    return pubsub.sse_event(
        "message",
        {
            "id": last.id,
            "role": "assistant",
            "content": last.content,
        },
    )


# ---------------------------------------------------------------------------
# Main session SSE stream
# ---------------------------------------------------------------------------


@router.get("/api/sessions/{session_id}/stream")
async def api_stream(
    session_id: str,
    request: Request,
    user: OAuth2AccessToken = Depends(current_user),
):
    """SSE stream for session updates.

    Subscribes to the per-session pubsub fed by the active streaming
    producer. The producer is started in ``api_send_message``; an SSE
    connect alone never starts one — that would either duplicate work
    or stream a session that already finished. Late subscribers get the
    last known ``session_state`` replayed from the DB on connect, then
    live events from the queue.
    """
    set_session(session_id)
    session = await get_session(session_id, user_id=user.user_id)
    if not session:
        raise HTTPException(404, f"Session not found: {session_id}")

    async def event_generator():
        # Bind session_id inside the generator too — the outer ``set_session``
        # binds the request-scoped Task, but ``EventSourceResponse`` may
        # drive the generator from a sibling Task whose contextvar slot
        # is detached. Without this, mid-stream log lines show ``sid=-``.
        set_session(session_id)
        queue = pubsub.subscribe(session_id)
        inflight = get_inflight(session_id)
        logger.info(
            "sse subscribe session_id=%s has_inflight=%s",
            session_id,
            inflight is not None,
        )

        # Lazy heal：会话是自重启遗留的孤儿（in_progress、绑了平台 run、当前无活跃
        # producer）→ 就地起恢复 turn。spawn_recovery_turn 同步注册 inflight，所以
        # 紧接着的 turn_resume 回放能接住，前端无缝续上。启动 reconcile 还没扫到、
        # 或恢复曾超时的会话，都在用户真正连上时被这条兜住（与 resources 懒迁移同
        # 模式：platform → 写 DB → 读 DB，不把 platform 拉回常规读路径）。
        if inflight is None and is_orphaned_inflight(session):
            logger.info("sse lazy-heal spawn recovery session_id=%s", session_id)
            # ``is_orphaned_inflight`` already guaranteed platform_session_id
            # is not None (returns False otherwise) — narrow for the checker.
            spawn_recovery_turn(session_id, session.platform_session_id)  # type: ignore
            inflight = get_inflight(session_id)
        try:
            if session.session_state:
                yield pubsub.sse_event(
                    "session_state",
                    session.session_state.model_dump(),
                )

            # Recover the last completed assistant reply on EVERY (re)connect,
            # not only when no turn is in flight. ``run_streamer``'s finally
            # persists + broadcasts the final ``message`` while ``inflight`` is
            # STILL registered, then awaits the thinking-sidecar cancellation
            # before unregistering inflight and broadcasting ``done``. A
            # subscriber that reconnects in that window — common, given the
            # SPA's stall detector + backoff reconnect mid-turn — used to hit
            # the ``inflight is not None`` branch below, miss the
            # already-broadcast ``message``, then receive ``done`` and wipe the
            # in-flight bubble: the reply was persisted but never rendered until
            # a manual refresh. Replaying here regardless of inflight closes
            # that window. Self-guards to ``None`` when the transcript tail is a
            # user message (a genuinely mid-flight turn — nothing completed to
            # recover); the client de-dupes ``message`` by id, so a replay it
            # already holds is a no-op. Emitted BEFORE ``turn_resume`` so the
            # completed reply lands in the transcript first, then the in-flight
            # bubble (if any) rebuilds on top.
            replay = await _final_assistant_message_event(session_id)
            if replay is not None:
                yield replay

            # Mid-turn refresh recovery: if a producer is currently running
            # for this session, hand the new subscriber a snapshot of the
            # accumulated text + the turn's wall-clock start. The SPA uses
            # this to rebuild the in-flight bubble and resume the
            # "已思考 Ns" timer without restarting from 0. Authorization is
            # already guaranteed by the ``get_session`` check above —
            # ``get_inflight`` is keyed by session_id but we only reach it
            # for a session the caller actually owns.
            if inflight is not None:
                # All elapsed math is computed here in datavibe-backend's
                # wall-clock space (``time.time() - inflight_anchor``) and
                # sent as ``elapsed_ms``, a same-clock delta. The frontend
                # then anchors in browser-clock space via
                # ``Date.now() - elapsed_ms``; subsequent ticking compares
                # two browser ``Date.now()`` readings, so the elapsed
                # counter is correct even when the browser's wall clock
                # is wildly out of sync with the container's.
                now_ms = int(time.time() * 1000)
                yield pubsub.sse_event(
                    "turn_resume",
                    {
                        "elapsed_ms": max(0, now_ms - inflight.started_at_ms),
                        "accumulated_text": "".join(inflight.accumulated_text),
                    },
                )
                # Replay the progress observables — phase pill, latest
                # heartbeat label, and any tool rows still open at the
                # moment of subscription. Without these, a mid-turn
                # refresh would clear the in-flight UI back to a blank
                # "已思考 Ns" timer until the next live event arrives
                # (which can be many seconds away during quiet phases
                # like long LLM reasoning or slow web fetches).
                if inflight.phase is not None:
                    yield pubsub.sse_event("phase", inflight.phase)
                if inflight.heartbeat_label is not None:
                    yield pubsub.sse_event("heartbeat", inflight.heartbeat_label)
                for tool_use_id, row in inflight.active_tool_rows.items():
                    payload: dict = {
                        "kind": row["kind"],
                        "tool_use_id": tool_use_id,
                        "label": row["label"],
                    }
                    # Same elapsed contract as turn_resume — emit a delta in
                    # the backend's own clock so the SPA's "已运行 Ns" counter
                    # resumes from the true tool-call inception, not the
                    # moment of refresh, without cross-clock comparison.
                    started_ms = row.get("started_at_ms")
                    if isinstance(started_ms, int):
                        payload["elapsed_ms"] = max(0, now_ms - started_ms)
                    yield pubsub.sse_event("tool_progress", payload)
            else:
                # 对账帧：明确告诉订阅者「当前没有 turn 在跑」。``done``/``waiting``
                # 是 fire-and-forget、断线不重放；客户端在断线窗口（如设备休眠）错过
                # 终态帧后，loading 闩锁会永远挂起——计时气泡跑到几万秒、确认按钮被
                # 禁用、stall watchdog 反复误判重连（geo 2026-06-11 事故，同源代码
                # 同病，随 geo d111556 一并修）。重放的 ``session_state`` 故意不做
                # 终态信号（gate 等待时 is_final=False，见前端 handleSessionState），
                # 所以由这帧补上「无 in-flight producer」的事实。放在 session_state /
                # message 重放之后：客户端先拿到最新状态与补发的回复，再解除闩锁。
                yield pubsub.sse_event("turn_idle", {})

            while True:
                if await request.is_disconnected():
                    break

                try:
                    event = await asyncio.wait_for(queue.get(), timeout=30.0)
                except TimeoutError:
                    yield pubsub.sse_event("ping", "")
                    continue

                yield event

                if _should_close_after(event):
                    break
        finally:
            pubsub.unsubscribe(session_id, queue)
            logger.debug("sse unsubscribe session_id=%s", session_id)

    return EventSourceResponse(event_generator())


# ---------------------------------------------------------------------------
# Thinking sidecar — pubsub-fed, with replay of pre-subscribe reasoning.
#
# Architecture (2026-05-11): a single backend-side consumer per turn (in
# ``src.streaming._consume_thinking``) reads the platform's
# ``/thinking/stream`` and fans out to the ``thinking:<session_id>``
# pubsub topic, while also buffering chunks into ``_TurnState``. This
# endpoint subscribes to that topic — on connect it first replays the
# buffer (so a mid-turn refresh recovers the reasoning emitted before
# subscribe), then forwards live events. The previous design opened a
# fresh platform connection per client which both wasted upstream
# resources AND lost everything from before time-of-connect.
#
# Behaviour for clients that connect when no turn is in flight:
# return 200 with a single ``done`` event and close (after a brief grace
# poll to absorb the POST /messages vs. GET /thinking race). Frontend
# dispatcher treats ``done`` as "sidecar terminal" and stops cleanly.
# Previously this branch raised 404, which lit up the browser network
# panel red on every page refresh / auto-mount even though nothing was
# actually wrong — the session exists and the request is well-formed,
# there's just nothing to stream right now.
# ---------------------------------------------------------------------------


@router.get("/api/sessions/{session_id}/thinking")
async def api_stream_thinking(
    session_id: str,
    request: Request,
    user: OAuth2AccessToken = Depends(current_user),
):
    """SSE stream of reasoning tokens for the active turn.

    Replays everything buffered by ``_consume_thinking`` before the
    subscriber connected, then yields live events. Closes on ``done`` /
    ``error`` events from the consumer task. If the user expanded the
    sidecar mid-turn (or refreshed the page), they see the full
    reasoning trace up to the buffer cap (see
    ``_THINKING_BUFFER_CHAR_CAP``), not just future tokens.
    """
    set_session(session_id)
    session = await get_session(session_id, user_id=user.user_id)
    if not session:
        raise HTTPException(404, f"Session not found: {session_id}")

    # Brief grace window: the frontend opens /thinking in parallel with
    # POST /messages, so the in-flight registration may lag the sidecar
    # connect by a few tens of ms. Poll for up to 1s before giving up.
    inflight = get_inflight(session_id)
    if inflight is None:
        for _ in range(20):
            await asyncio.sleep(0.05)
            inflight = get_inflight(session_id)
            if inflight is not None:
                break

    # Still no in-flight after the grace window → return a clean,
    # immediately-terminated SSE stream (200 with a single ``done`` event)
    # rather than a 404. The session exists and the request is well-formed;
    # there's just nothing to stream right now. A 404 in this case lights
    # up the browser network panel red on every page refresh and
    # auto-mount, even though nothing is actually broken. The frontend
    # dispatcher already treats ``done`` as "sidecar terminal" and stops
    # cleanly, so this is a strictly better UX with the same semantics.
    # (Cross-user / nonexistent session still 404s above — that's a real
    # authorization error.)
    if inflight is None:

        def empty_stream():
            yield pubsub.sse_event("done", {})

        return EventSourceResponse(empty_stream())

    async def event_generator():
        topic = thinking_topic(session_id)
        queue = pubsub.subscribe(topic)
        try:
            # Replay phase: drain whatever the consumer task buffered
            # BEFORE this subscriber connected. Without this, a user
            # opening the sidecar mid-turn would only see future tokens
            # — the entire pre-subscribe reasoning would be lost.
            # Emit ONE ``thinking_full`` so the frontend REPLACES its
            # accumulated text (instead of appending each chunk again):
            # appending duplicates whenever the SSE auto-reconnects
            # without a full page reload (React state survives).
            if inflight.thinking_buffer:
                yield pubsub.sse_event(
                    "thinking_full",
                    {"text": "".join(inflight.thinking_buffer)},
                )

            while True:
                if await request.is_disconnected():
                    break

                try:
                    event = await asyncio.wait_for(queue.get(), timeout=30.0)
                except TimeoutError:
                    yield pubsub.sse_event("ping", "")
                    continue

                yield event

                event_name = event.get("event") if isinstance(event, dict) else None
                if event_name in ("done", "error"):
                    break
        finally:
            pubsub.unsubscribe(topic, queue)

    return EventSourceResponse(event_generator())
