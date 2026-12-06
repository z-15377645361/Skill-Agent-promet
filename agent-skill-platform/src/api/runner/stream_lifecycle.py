"""Lifecycle for SSE producers: heartbeat + no-subscriber watchdog background
loops, plus the shared setup/teardown wrappers used by both producer entry
points.

Extracted from ``stream.py`` as part of the P2.1 split. The two background
loops (heartbeat + watchdog) are pure — channel + state dict in, no SDK
side effects. The setup / finalize wrappers package the per-stream
bookkeeping (background-task spawn, inflight registration, request
usage/timing accumulators, [stream-close] log line) so each producer
only needs the call-site instead of ~30+ lines of duplicated boilerplate.
"""

from __future__ import annotations

import asyncio
import os
import time
from dataclasses import dataclass, field

import _load_metrics
from _logging import get_logger
from _request_timing import (
    finalize as finalize_request_timing,
)
from _request_timing import (
    set_extras as set_timing_extras,
)
from _request_timing import (
    start as start_request_timing,
)
from _request_usage import (
    RequestUsage,
    accumulate_to_session,
    finalize_request_usage,
    finalize_session_usage,
    start_request_usage,
)

from .. import inflight, sessions
from .. import sse_protocol as proto

logger = get_logger("api.runner")


@dataclass
class _StreamingLifecycle:
    """Per-stream bookkeeping handed back by :func:`_setup_streaming_lifecycle`.

    Producers thread this through to the drive loop (``phase_state``,
    ``raw_text_sink``) and back to :func:`_finalize_streaming_lifecycle`
    in the outer ``finally``. ``request_usage`` is the per-request token
    accumulator started here so all start/finalize symmetry sits in
    this module.
    """

    heartbeat_task: asyncio.Task
    watchdog_task: asyncio.Task
    phase_state: dict
    request_usage: RequestUsage
    raw_text_sink: list[str] = field(default_factory=list)
    t_started: float = field(default_factory=time.monotonic)


def _setup_streaming_lifecycle(
    *,
    session_id: str,
    main_channel,
    thinking_channel,
    lang: str,
    request_timing_label: str,
) -> _StreamingLifecycle:
    """Register thinking channel + spawn watchdog + heartbeat tasks + start
    the request usage / timing accumulators.

    Shared by ``_stream_producer`` and ``_run_skill_stream_producer``.
    Watchdog grace window is read from ``STREAM_NO_SUBSCRIBER_GRACE_MS``
    (default 30 s). Returns a :class:`_StreamingLifecycle` that callers
    pass back to :func:`_finalize_streaming_lifecycle` for symmetric
    teardown.
    """
    inflight.register_thinking_channel(session_id, thinking_channel)
    grace_ms = int(os.environ.get("STREAM_NO_SUBSCRIBER_GRACE_MS", "30000"))
    watchdog_task = asyncio.create_task(
        _no_subscriber_watchdog(main_channel, session_id, grace_ms),
    )
    phase_state: dict = {"current": "thinking", "last_event_at": 0.0}
    heartbeat_task = asyncio.create_task(
        _heartbeat_emitter(main_channel, phase_state, lang),
    )
    request_usage = start_request_usage()
    start_request_timing(request_timing_label)
    return _StreamingLifecycle(
        heartbeat_task=heartbeat_task,
        watchdog_task=watchdog_task,
        phase_state=phase_state,
        request_usage=request_usage,
    )


async def _finalize_streaming_lifecycle(
    *,
    session_id: str,
    main_channel,
    thinking_channel,
    lifecycle: _StreamingLifecycle,
    close_reason: str,
    done_flag: bool,
    upstream_label: str,
    model_label: str,
    entry_tag: str | None = None,
) -> None:
    """Symmetric teardown for both SSE producers.

    Sequenced operations:

    1. Cancel + await the heartbeat / watchdog background tasks.
    2. Emit ``[stream-close]`` **before** channel close so the
       ``subs_at_close`` snapshot reflects whether the frontend was
       still attached. ``entry_tag`` adds the ``entry=<name>`` suffix
       used by the run-skill producer.
    3. Unregister the thinking channel + close both channels +
       release the inflight stream slot.
    4. Finalise the request-usage / request-timing summaries; roll
       totals into the session accumulator. Order matters: ops grep
       cookbooks rely on ``request-usage → request-summary →
       session-usage``.
    5. ``log_close`` only fires when ``done_flag`` is true (workflow
       completed); active turns keep the session row warm.

    Must run in the producer's outer ``finally`` so partial / errored
    streams still produce the per-request summary lines documented in
    ``docs/93.logging.md``.
    """
    lifecycle.watchdog_task.cancel()
    lifecycle.heartbeat_task.cancel()
    for t in (lifecycle.watchdog_task, lifecycle.heartbeat_task):
        try:
            await t
        except (asyncio.CancelledError, Exception):
            # Sibling task drain is best-effort during stream shutdown.
            pass

    sub_count = getattr(main_channel, "subscriber_count", None)
    if entry_tag:
        logger.info(
            "[stream-close] session=%s reason=%s total_ms=%d subs_at_close=%s "
            "done=%s entry=%s",
            session_id,
            close_reason,
            int((time.monotonic() - lifecycle.t_started) * 1000),
            sub_count,
            done_flag,
            entry_tag,
        )
    else:
        logger.info(
            "[stream-close] session=%s reason=%s total_ms=%d subs_at_close=%s done=%s",
            session_id,
            close_reason,
            int((time.monotonic() - lifecycle.t_started) * 1000),
            sub_count,
            done_flag,
        )
    inflight.unregister_thinking_channel(session_id)
    await main_channel.close()
    await thinking_channel.close()
    await inflight.release_stream(session_id)

    # Axis-2 turn lifecycle: write the terminal state so a poll (and the
    # restart reconciler) sees a definitive status instead of a stale
    # ``running``. A hard restart never reaches finalize → the row stays
    # ``running`` and ``reconcile_orphaned_turns`` resumes it; this path only
    # runs when the turn ended inside the live process, so leaving it
    # ``running`` here would falsely look orphaned on the NEXT restart.
    # ``unknown`` shouldn't reach finalize (producers always set close_reason),
    # but map it to ``error`` defensively rather than leave it resumable.
    _terminal = {
        "completed": sessions.TurnStatus.DONE,
        "interrupted": sessions.TurnStatus.CANCELLED,
        "errored": sessions.TurnStatus.ERROR,
    }.get(close_reason, sessions.TurnStatus.ERROR)
    await sessions.set_turn_status(
        session_id,
        _terminal,
        error=None if _terminal is sessions.TurnStatus.DONE else close_reason,
    )

    request_usage = lifecycle.request_usage
    set_timing_extras(
        done=done_flag,
        status="completed" if done_flag else "active",
        # Terminal outcome for RED (skill_requests_total{outcome}). Only a
        # genuinely errored stream counts as error; client-cancel
        # ("interrupted") and normal/active closes are ok. ``status`` above
        # stays the *workflow* state (completed/active) for the log line.
        outcome="error" if close_reason == "errored" else "ok",
        llm_turns=request_usage.llm_turns,
        search_calls=request_usage.online_search_calls,
        kb_calls=request_usage.knowledge_qa_calls,
        model=model_label,
        upstream=upstream_label,
    )
    finalize_request_usage(logger)
    finalize_request_timing(logger)
    # Roll into session totals after request-usage / request-summary so log
    # order stays request-usage → request-summary → session-usage.
    _load_metrics.record_request_done(_load_metrics.skill_for(session_id))
    accumulate_to_session(session_id, request_usage)
    if done_flag:
        finalize_session_usage(session_id, logger)
        sessions.log_close(logger)


async def _heartbeat_emitter(
    main_channel,
    phase_state: dict,
    lang: str,
    *,
    interval_ms: int | None = None,
    quiet_after_ms: int = 500,
) -> None:
    """Emit ``heartbeat`` events on ``main_channel`` during quiet stretches.

    Frontends use the heartbeat ``label`` to rotate placeholder text in
    the in-flight bubble — without this, long thinking / tool-execution
    phases look frozen to the user.

    Behavior:

    - Every ``interval_ms`` (env ``STREAM_HEARTBEAT_INTERVAL_MS``,
      default 1000) publish ``{"event": "heartbeat", "data": {...}}``.
    - Skip the beat when a real event landed within the last
      ``quiet_after_ms`` — avoids piling a heartbeat on top of a fresh
      ``text_chunk`` / ``tool_use`` frame and keeps the rotation tied to
      *idle* time rather than wall-clock time.
    - Read the current phase from ``phase_state["current"]``; the
      producer mutates this when a ``phase`` event flows through.
    - ``phase_state["last_event_at"]`` is the monotonic timestamp of the
      most recent non-heartbeat publish; producer must update it.
    - Cancellation by the producer's ``finally`` is the normal exit;
      ``CancelledError`` propagates so ``asyncio.gather`` can clean up.
    """
    if interval_ms is None:
        interval_ms = int(os.environ.get("STREAM_HEARTBEAT_INTERVAL_MS", "1000"))
    interval = max(interval_ms / 1000, 0.1)
    started_at = time.monotonic()

    from ..chat import heartbeat_labels

    while True:
        await asyncio.sleep(interval)
        now = time.monotonic()
        last_evt = phase_state.get("last_event_at") or 0.0
        # If a real event published within the quiet window, skip this beat
        # so the heartbeat doesn't stomp on freshly-arrived content.
        if (now - last_evt) * 1000 < quiet_after_ms:
            continue
        phase = phase_state.get("current") or "thinking"
        label = heartbeat_labels.pick_label(phase=phase, lang=lang)
        elapsed_ms = int((now - started_at) * 1000)
        try:
            await main_channel.publish(
                {
                    "event": proto.EVENT_HEARTBEAT,
                    "data": {
                        "elapsed_ms": elapsed_ms,
                        "phase": phase,
                        "label": label,
                    },
                }
            )
        except Exception:  # nosec — channel may have closed mid-publish
            return


async def _no_subscriber_watchdog(
    main_channel,
    session_id: str,
    grace_ms: int,
) -> None:
    """Periodically check whether ``main_channel`` still has subscribers.

    If the count drops to zero AND stays there past ``grace_ms``, call
    ``interrupt_turn(session_id)`` so the orphaned turn doesn't keep
    burning SDK time. Sidecar subscribers are intentionally NOT counted —
    sidecar is a passive observer (see streaming spec §9.3).
    """
    # Lazy import: ``interrupt_turn`` lives in the package ``__init__`` and
    # transitively imports the stream module — importing it eagerly would
    # cycle. Per-call import is cheap (one dict lookup after first call).
    from . import interrupt_turn

    poll_ms = max(min(grace_ms // 4, 5000), 250)
    empty_since: float | None = None
    while True:
        await asyncio.sleep(poll_ms / 1000)
        count = getattr(main_channel, "subscriber_count", 0)
        if count > 0:
            empty_since = None
            continue
        now = time.monotonic()
        if empty_since is None:
            empty_since = now
            continue
        if (now - empty_since) * 1000 >= grace_ms:
            logger.warning(
                "[stream] no subscribers for %s after %dms; interrupting",
                session_id,
                grace_ms,
            )
            try:
                await interrupt_turn(session_id)
            except Exception as exc:
                logger.warning(
                    "[stream] watchdog interrupt failed for %s: %r",
                    session_id,
                    exc,
                )
            return
