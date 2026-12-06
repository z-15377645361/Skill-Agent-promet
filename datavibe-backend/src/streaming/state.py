"""Per-turn state + in-flight registry.

``_TurnState`` is the mutable accumulator threaded through frame
translation: accumulated text deltas, latest progress chips, the
thinking-sidecar buffer, and a cached snapshot of the session row used
to detect the ``is_final`` false→true edge.

``_inflight`` is a process-local ``session_id → _TurnState`` dict used
by ``api/stream`` on SSE subscribe to decide whether to emit a
``turn_resume`` event for refresh-recovery.
"""

from __future__ import annotations

import time
from collections import deque

from src.models import SessionState


class _TurnState:
    """Mutable accumulator threaded through ``translate_platform_frame``.

    Holding per-turn state here (rather than as closures) keeps the
    translator a plain function — easier to unit-test against single
    frames without spinning up the full streamer task.

    ``started_at_ms`` is the producer's wall-clock start time (UTC ms);
    used by the SSE ``turn_resume`` event so a mid-turn refresh restores
    the "已思考 Ns" timer from the original epoch.

    Progress observables (``phase`` / ``heartbeat_label`` /
    ``active_tool_rows`` / ``thinking_buffer``) mirror events the
    frontend renders during a turn but that aren't persisted to the DB.
    ``api/stream``'s replay path emits these on subscribe so a mid-turn
    refresh doesn't lose visible context.
    """

    __slots__ = (
        "_db_row_cache",
        "accumulated_text",
        "active_tool_rows",
        "final_message_id",
        "final_state",
        "heartbeat_label",
        "phase",
        "started_at_ms",
        "summary_text",
        "terminal_reason",
        "thinking_buffer",
        "thinking_chars",
        "workflow_done",
    )

    def __init__(self, started_at_ms: int | None = None) -> None:
        self.accumulated_text: list[str] = []
        self.summary_text: str | None = None
        self.final_state: SessionState | None = None
        # id of the assistant ``message`` this turn persisted+broadcast (set in
        # the translator / recovery ``done`` path), or None when the turn
        # produced no message (empty-prose terminal). Rides the ``done`` frame
        # via ``_broadcast_turn_end`` so the client can detect a dropped
        # ``message`` (frame lost to a full subscriber queue — pubsub is
        # fire-and-forget) by id and silently re-fetch instead of stranding the
        # user on a blank turn until a manual refresh.
        self.final_message_id: str | None = None
        self.workflow_done: bool = False
        # Inherit the chain origin when auto-continuing; stamp fresh otherwise.
        # Without inheritance every auto-stage boundary re-stamps the epoch,
        # so ``turn_resume``'s elapsed_ms only reflects the current auto-stage
        # and the「已思考」timer snaps back to ~0s on a mid-chain refresh
        # (geo 2026-06-09 fix, same lineage).
        self.started_at_ms: int = (
            started_at_ms if started_at_ms is not None else int(time.time() * 1000)
        )
        self.phase: dict | None = None
        self.heartbeat_label: dict | None = None
        # Captured from platform's ``done`` frame ``data.terminal_reason``.
        # Forwarded onto the frontend ``done`` broadcast in
        # ``producers._broadcast_turn_end`` so the SPA can branch UI
        # without reconstructing the decision from earlier ``state``
        # events. ``None`` if the platform version doesn't emit the
        # field — keep that path quiet for backward-compat.
        self.terminal_reason: str | None = None
        # tool_use_id → {kind, label}. Rows pop on matching
        # ``tool_progress_done``. Replay emits one ``tool_progress``
        # per row in insertion order.
        self.active_tool_rows: dict[str, dict] = {}
        # Reasoning sidecar buffer — appended by ``_consume_thinking``.
        # ``deque`` for O(1) head-eviction under the char cap (long
        # traces easily generate 10k+ chunks; ``list.pop(0)`` is O(n)
        # which compounds to O(n²) over the producer's lifetime).
        self.thinking_buffer: deque[str] = deque()
        self.thinking_chars: int = 0
        # ``None`` until the first state event hydrates it.
        # Tuple shape: ``(user_id, prior_is_final)``.
        self._db_row_cache: tuple[int, bool] | None = None


# Process-local. Backend restart wipes it — but by then producers are
# dead too, so the in-flight turn is genuinely lost regardless.
_inflight: dict[str, _TurnState] = {}


def get_inflight(session_id: str) -> _TurnState | None:
    """Return the active ``_TurnState`` for ``session_id`` or ``None``.

    Used by ``api/stream`` on SSE subscribe to decide whether to emit a
    ``turn_resume`` event. Read-only — callers must not mutate.
    """
    return _inflight.get(session_id)


def _register_inflight(session_id: str, state: _TurnState) -> None:
    _inflight[session_id] = state


def _unregister_inflight(session_id: str, state: _TurnState) -> None:
    # Defensive — only drop if it's still the one we registered. A
    # racing newer producer might have replaced us; that newer state
    # should keep its slot.
    if _inflight.get(session_id) is state:
        _inflight.pop(session_id, None)


def thinking_topic(session_id: str) -> str:
    """Pubsub topic name for reasoning-sidecar events.

    Separate from the main session topic so chat SSE subscribers don't
    have to filter out the thinking_delta firehose — the /thinking
    endpoint is opt-in (only the user-expanded sidebar opens it), while
    /stream is always on.
    """
    return f"thinking:{session_id}"
