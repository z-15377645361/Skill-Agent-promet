"""Per-frame translator: platform SSE → frontend event + DB writes.

Called by both producers (``run_streamer`` and ``run_skill_streamer``)
once per platform frame. Returns ``"done"`` to signal loop exit (after
``done`` / ``error`` events); ``None`` otherwise.

All persistence (DB writes, message append, schedule_capture) happens
inside this helper so both producers get identical semantics from a
single code path.
"""

from __future__ import annotations

import logging
import time

from src import pubsub
from src.credit import credit_used_percentage
from src.models import SessionState
from src.results import schedule_capture
from src.sessions import (
    add_message,
    bump_session_and_user_tokens,
    get_session,
    update_session_state,
)
from src.streaming.state import _TurnState
from src.urls import resource_download_url

logger = logging.getLogger("datavibe.streaming")


async def translate_platform_frame(
    frame: dict,
    session_id: str,
    run_id: str,
    state: _TurnState,
) -> str | None:
    """Translate one platform SSE frame; broadcast + persist as needed.

    Returns ``"done"`` when the producer should stop (platform emitted
    ``done`` or ``error``); ``None`` otherwise.
    """
    event = frame.get("event")
    data = frame.get("data") or {}
    if not isinstance(data, dict):
        # Non-JSON payload — skip; the platform never emits this on
        # the events we care about.
        return None

    if event == "phase":
        phase_payload = {
            "phase": data.get("phase"),
            "label": data.get("label"),
        }
        state.phase = phase_payload
        pubsub.broadcast(session_id, pubsub.sse_event("phase", phase_payload))
    elif event == "heartbeat":
        # Per STREAMING-CONTRACT.md the frontend rotates placeholder
        # text in the in-flight bubble using these. Forward
        # elapsed_ms / phase / label unchanged; the platform already
        # picks the rotated label.
        heartbeat_payload = {
            "elapsed_ms": data.get("elapsed_ms"),
            "phase": data.get("phase"),
            "label": data.get("label"),
        }
        state.heartbeat_label = heartbeat_payload
        pubsub.broadcast(session_id, pubsub.sse_event("heartbeat", heartbeat_payload))
    elif event in ("tool_use", "tool_result"):
        # Raw ToolUseBlock / ToolResultBlock payloads are intentionally
        # hidden from the wire — operators inspect them via the audit
        # log. Defensively drop here in case an older platform version
        # still emits them.
        pass
    elif event == "tool_progress":
        # Whitelisted, sanitized live status for known long-running
        # tools (KB queries, web fetches). Platform produces the
        # payload already sanitized and ≤80-char label. We do an extra
        # whitelist check on ``kind`` so a platform regression that
        # leaks an unexpected payload shape can't reach the frontend.
        kind = data.get("kind")
        if kind not in ("kb_query", "web_fetch", "skill_load"):
            return None
        tool_use_id = data.get("tool_use_id")
        label = data.get("label")
        if not isinstance(tool_use_id, str) or not isinstance(label, str):
            return None
        # Stamp the tool-start instant in datavibe-backend's own wall
        # clock. All elapsed math (live broadcast below + replay in
        # api/stream.py) is computed as ``now - started_at_ms`` within
        # this same clock space, so the SPA never has to compare its
        # browser clock against the container's clock. The wire payload
        # carries ``elapsed_ms`` (a same-clock delta) instead of an
        # absolute epoch — the frontend then anchors via
        # ``Date.now() - elapsed_ms`` in browser-clock space, keeping
        # all subsequent ticks (``Date.now() - anchor``) immune to any
        # browser/server clock skew.
        started_at_ms = int(time.time() * 1000)
        state.active_tool_rows[tool_use_id] = {
            "kind": kind,
            "label": label,
            "started_at_ms": started_at_ms,
        }
        pubsub.broadcast(
            session_id,
            pubsub.sse_event(
                "tool_progress",
                {
                    "kind": kind,
                    "tool_use_id": tool_use_id,
                    "label": label,
                    "elapsed_ms": 0,
                },
            ),
        )
    elif event == "tool_progress_done":
        tool_use_id = data.get("tool_use_id")
        if not isinstance(tool_use_id, str):
            return None
        state.active_tool_rows.pop(tool_use_id, None)
        pubsub.broadcast(
            session_id,
            pubsub.sse_event(
                "tool_progress_done",
                {
                    "tool_use_id": tool_use_id,
                    "ok": bool(data.get("ok", True)),
                },
            ),
        )
    elif event == "text_chunk":
        text = data.get("text", "")
        if text:
            state.accumulated_text.append(text)
            pubsub.broadcast(
                session_id,
                pubsub.sse_event(
                    "text_delta",
                    {"delta": text},
                ),
            )
    elif event == "state":
        new_state = SessionState(
            **{
                k: v
                for k in (
                    "stage_id",
                    "stage_label",
                    "gate_id",
                    "gate_label",
                    "status",
                    "user_action_required",
                    "is_final",
                )
                if (v := data.get(k)) is not None
            }
        )
        # Detect the false→true edge for ``is_final`` BEFORE writing.
        # Cache ``user_id`` + the row's initial ``is_final`` on the
        # FIRST state event of the turn, then track transitions in
        # memory. Platform broadcasts state events freely during a
        # turn (per stage / gate transition); without the cache, every
        # event round-trips the DB. The cache is invalidated only by
        # the bump itself — after recording "is_final flipped true",
        # subsequent events see prior_is_final=True and the bump never
        # re-runs even on platform re-emit.
        if state._db_row_cache is None:
            existing = await get_session(session_id)
            if existing is None:
                # Session deleted mid-turn; drop the state event and
                # let the producer's outer error path take over. Don't
                # set the cache — a future fetch may succeed if the
                # row comes back.
                return None
            state._db_row_cache = (
                existing.user_id,
                bool(existing.session_state and existing.session_state.is_final),
            )

        user_id, prior_is_final = state._db_row_cache
        if new_state.is_final and not prior_is_final:
            # Mark in-memory cache so subsequent events don't re-trigger.
            # Quota bump is deferred to the user's explicit "confirm done" act
            # (POST /api/sessions/{id}/confirm-done) rather than happening
            # automatically when the platform reaches is_final=True.
            state._db_row_cache = (user_id, True)
        state.final_state = new_state
        state.workflow_done = bool(new_state.is_final)
        # ``done`` bit is derived from ``session_state.is_final`` at
        # read time (single source of truth — see
        # ``sessions.repository._row_to_session`` and migration v3).
        # One write, one fact.
        await update_session_state(session_id, session_state=new_state)
        pubsub.broadcast(
            session_id,
            pubsub.sse_event(
                "session_state",
                new_state.model_dump(),
            ),
        )
    elif event == "warnings":
        resources = data.get("resources") or []
        if resources:
            annotated = [
                {
                    **r,
                    "download_url": resource_download_url(
                        session_id,
                        r["resource_id"],
                    ),
                }
                for r in resources
                if isinstance(r, dict) and r.get("resource_id")
            ]
            pubsub.broadcast(
                session_id,
                pubsub.sse_event(
                    "resources",
                    {"resources": annotated},
                ),
            )
    elif event == "summary":
        state.summary_text = data.get("summary", "") or None
    elif event == "turn_end":
        # turn_end carries done flag and timing; the contract has no
        # backend event for this. We rely on the ``done`` frame that
        # follows for the lifecycle signal.
        pass
    elif event == "request_end":
        # Platform emits this once per /chat round-trip (just before
        # ``done``), carrying total_tokens. We accumulate internally
        # (DB / logs) but never expose to the frontend — only the
        # derived ``credit_used_percentage``.
        tokens_dict = data.get("total_tokens") or {}
        request_total = int(tokens_dict.get("total") or 0)
        if request_total > 0:
            session_total, user_total, credit_limit = await bump_session_and_user_tokens(
                session_id=session_id,
                tokens=request_total,
            )
            logger.info(
                "tokens bumped session_id=%s delta=%d session_total=%d user_total=%d",
                session_id,
                request_total,
                session_total,
                user_total,
            )
            pubsub.broadcast(
                session_id,
                pubsub.sse_event(
                    "credit_status",
                    {
                        # Honour the per-user override (credit_limit) so the live
                        # badge matches /sso/auth/me and the quota gate. Without
                        # it a user granted a larger pool sees a wrong (often
                        # saturated-to-100%) "额度用完" the moment a turn streams.
                        "credit_used_percentage": credit_used_percentage(
                            user_total, limit_tokens=credit_limit
                        ),
                    },
                ),
            )
    elif event == "error":
        # Platform shape is {code, message}; contract wants {error, code}.
        pubsub.broadcast(
            session_id,
            pubsub.sse_event(
                "error",
                {
                    "error": data.get("message", "unknown error"),
                    "code": data.get("code"),
                },
            ),
        )
        logger.warning(
            "platform error session_id=%s code=%s message=%r",
            session_id,
            data.get("code"),
            data.get("message"),
        )
        return "done"
    elif event == "done":
        # Persist the final assistant message exactly once. Prefer the
        # clean summary; fall back to concatenated deltas so a session
        # that completes without a summary event still leaves a usable
        # transcript.
        final_text = state.summary_text or "".join(state.accumulated_text).strip()
        if final_text:
            msg = await add_message(session_id, "assistant", final_text)
            # Remember the id so the producer's ``done`` frame can advertise it
            # — the client detects a dropped ``message`` by id and self-heals.
            state.final_message_id = msg.id
            pubsub.broadcast(
                session_id,
                pubsub.sse_event(
                    "message",
                    {
                        "id": msg.id,
                        "role": "assistant",
                        "content": final_text,
                    },
                ),
            )
        # Capture platform's terminal classification BEFORE returning so
        # ``producers._broadcast_turn_end`` (which fires in the producer's
        # ``finally`` block after this translator returns "done") can ride
        # it onto the frontend broadcast. Field absent on older platform
        # versions — leave ``state.terminal_reason`` as ``None`` and the
        # broadcast omits it (frontend treats missing as the legacy
        # contract).
        state.terminal_reason = data.get("terminal_reason")
        # ``done`` broadcast moved to producer.finally so the
        # ``auto_continue`` flag (decided by ``_should_auto_continue``,
        # which lives in the producer) can ride along on the event.
        # Without that flag, the frontend can't tell whether to keep
        # its SSE open across the spawn or tear it down — and the
        # pre-2026-05-20 behaviour of tearing down between auto-
        # continued turns left users unable to see the next stage
        # without refreshing.
        logger.info(
            "stream done session_id=%s run_id=%s workflow_done=%s terminal_reason=%s",
            session_id,
            run_id,
            state.workflow_done,
            state.terminal_reason,
        )
        # Mirror platform-produced resources into our own storage once
        # the workflow is final, so downstream reads stop depending on
        # the platform's availability + TTL. Fire-and-forget: capture
        # is locked per session_id and idempotent.
        if state.workflow_done:
            schedule_capture(session_id, run_id)
        return "done"
    # turn_start / session_id / outputs_retry are ignored on purpose —
    # the contract has no frontend event for them. ``session_id`` is
    # consumed by ``run_skill_streamer`` before frames reach this
    # translator.
    return None
