"""Per-session in-flight turn registry — concurrency control for /chat and /continue.

The platform's runner accepts one turn at a time per session. Without this
registry, two near-simultaneous requests for the same ``session_id`` would:

- both build / reuse a ``ClaudeSDKClient`` for the same SDK session, racing
  the subprocess's stdin/stdout (cache hit) or the jsonl resume file
  (cache miss). Both failure modes produce silent state divergence.
- /chat blocks for minutes; a client retry / network reconnect would spawn
  a *second* turn rather than attaching to the first.

This module gives endpoints atomic check-or-register semantics:

- ``acquire("attach"|"new"|"conflict")`` — caller decides what to do.
- Same-prompt retry → ``attach`` to the existing ``asyncio.Task`` and await
  its result. Multi-await on a Task is safe; every awaiter gets the same
  resolved value (or the same exception).
- Different-prompt while busy → ``conflict`` (HTTP 409) so the client can
  decide whether to wait, poll status, or back off.
- No in-flight → ``new``; caller's task factory runs inside the global lock,
  so two ``new`` verdicts can't race-register two tasks for the same session.

The registry self-cleans via ``add_done_callback`` — the entry is popped when
the task resolves (success, exception, or cancellation).

Prompt fingerprint is plain SHA-1 of the UTF-8-encoded feedback. Only used
for retry-vs-conflict identity — not security-sensitive, so SHA-1 is fine.
"""

from __future__ import annotations

import asyncio
import hashlib
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

import _load_metrics

if TYPE_CHECKING:
    # Type-only import: annotating ``InFlightStreamTurn.channel`` as the real
    # EventChannel lets callers use ``.subscribe()``/``.publish()`` without
    # pyright seeing ``object``. ``from __future__ import annotations`` keeps
    # this lazy, so there's no runtime import cycle (channel imports inflight).
    from api.chat.channel import EventChannel


@dataclass
class InFlightTurn:
    """One running turn for a session, shared across attached awaiters."""

    task: asyncio.Task
    prompt_fingerprint: str
    started_at: float
    client: Any | None = None


_inflight: dict[str, InFlightTurn] = {}
_lock = asyncio.Lock()


Verdict = Literal["new", "attach", "conflict"]


def fingerprint(prompt: str) -> str:
    """Stable SHA-1 of the prompt text — used to dedupe retries (not security)."""
    return hashlib.sha1(prompt.encode("utf-8"), usedforsecurity=False).hexdigest()


async def acquire(
    session_id: str,
    prompt_fingerprint: str,
    task_factory: Callable[[], asyncio.Task],
) -> tuple[Verdict, InFlightTurn | None]:
    """Atomic check-or-register for a session's in-flight turn.

    - ``new``: no entry existed; ``task_factory()`` was called inside the
      lock to create the task and the new ``InFlightTurn`` is registered.
    - ``attach``: an entry exists with the same fingerprint; caller should
      await ``entry.task``. ``task_factory`` is **not** called.
    - ``conflict``: a turn is already in flight for this session — either a
      different-prompt batch turn (entry returned) or ANY streaming turn
      (entry is ``None``, since a batch awaiter can't attach to a stream
      channel). Caller should reject (e.g. HTTP 409) without awaiting;
      ``task_factory`` is **not** called.

    Batch and streaming turns share ``_lock`` (one mutex over both
    registries) so the cross-type check below is race-free — two requests
    of different kinds for the same session can't both see an empty registry
    and both register. The registry pops the batch entry automatically when
    the task finishes.
    """
    async with _lock:
        # Cross-type guard: a streaming turn already owns this session. A
        # batch turn would cold-connect a SECOND SDK client racing the same
        # resume jsonl, so reject. ``None`` entry — there's no batch entry to
        # hand back, and the caller only reads ``entry`` on new/attach.
        if session_id in _inflight_streams:
            _load_metrics.note_rej409()
            return ("conflict", None)
        existing = _inflight.get(session_id)
        if existing is None:
            task = task_factory()
            entry = InFlightTurn(
                task=task,
                prompt_fingerprint=prompt_fingerprint,
                # monotonic (not time.time) so task_age_ms in [interrupt-state]
                # stays accurate across NTP-style clock jumps. Only consumer is
                # runner/__init__._interrupt_session, which subtracts using the
                # same clock.
                started_at=time.monotonic(),
            )
            _inflight[session_id] = entry
            task.add_done_callback(_make_cleanup(session_id))
            return ("new", entry)
        if existing.prompt_fingerprint == prompt_fingerprint:
            return ("attach", existing)
        _load_metrics.note_rej409()
        return ("conflict", existing)


def _make_cleanup(session_id: str) -> Callable[[asyncio.Task], None]:
    def _cleanup(task: asyncio.Task) -> None:
        # ``add_done_callback`` runs on the loop synchronously; no lock
        # available without a thread-safe primitive. The dict.pop is
        # itself atomic at the GIL level, and the only writer outside
        # this callback is ``acquire`` (which holds ``_lock``), so the
        # worst case is a benign 'already gone' on a double-fire.
        _inflight.pop(session_id, None)

    return _cleanup


def get(session_id: str) -> InFlightTurn | None:
    """Inspection helper for tests and future status endpoints."""
    return _inflight.get(session_id)


def stats() -> dict:
    """Lightweight snapshot for health endpoints."""
    return {
        "size": len(_inflight),
        "session_ids": list(_inflight.keys()),
    }


def reset_for_tests() -> None:
    """Test-only: drop all entries without awaiting tasks. Production code
    must never call this."""
    _inflight.clear()
    _inflight_streams.clear()
    _thinking_channels.clear()
    _thinking_channel_ready.clear()


# ---------------------------------------------------------------------------
# Streaming variants
#
# Streaming turns don't expose an asyncio.Task to awaiters — instead each
# subscriber attaches to an EventChannel that the producer writes to. The
# verdict semantics (new / attach / conflict) match the batch path so the
# route handler can share a single fingerprint check.
# ---------------------------------------------------------------------------


@dataclass
class InFlightStreamTurn:
    """Streaming counterpart of :class:`InFlightTurn`.

    Holds the EventChannel that the producer publishes to plus, once the
    route has spawned it, the producer task. Caller is responsible for
    ``release_stream`` once the producer has closed the channel.
    """

    channel: (
        EventChannel  # type-only import (see TYPE_CHECKING above) — no runtime cycle
    )
    prompt_fingerprint: str
    started_at: float
    task: asyncio.Task | None = None
    client: Any | None = None


# Guarded by the SAME ``_lock`` as ``_inflight`` (not a separate mutex) so the
# cross-type checks in ``acquire`` / ``acquire_stream`` are race-free.
_inflight_streams: dict[str, InFlightStreamTurn] = {}


async def acquire_stream(
    session_id: str,
    prompt_fingerprint: str,
    channel_factory: Callable[[], EventChannel],
) -> tuple[Verdict, InFlightStreamTurn | None]:
    """Atomic check-or-register for a streaming turn.

    Same verdicts as :func:`acquire`, including the cross-type guard: if a
    batch turn already owns this session, returns ``("conflict", None)`` (a
    stream subscriber can't attach to a batch ``Task``). The factory only
    runs on ``new``; cleanup is the caller's job (``release_stream`` after
    channel close). Shares ``_lock`` with :func:`acquire`.
    """
    async with _lock:
        # Cross-type guard: a batch turn (incl. a restart auto-resume, which
        # registers here too) already owns this session. Reject rather than
        # start a second turn racing the same resume jsonl.
        if session_id in _inflight:
            _load_metrics.note_rej409()
            return ("conflict", None)
        existing = _inflight_streams.get(session_id)
        if existing is None:
            ch = channel_factory()
            entry = InFlightStreamTurn(
                channel=ch,
                prompt_fingerprint=prompt_fingerprint,
                # monotonic — see InFlightTurn for rationale.
                started_at=time.monotonic(),
            )
            _inflight_streams[session_id] = entry
            return ("new", entry)
        if existing.prompt_fingerprint == prompt_fingerprint:
            return ("attach", existing)
        _load_metrics.note_rej409()
        return ("conflict", existing)


async def release_stream(session_id: str) -> None:
    """Drop the stream entry once the channel has been closed."""
    async with _lock:
        _inflight_streams.pop(session_id, None)


def get_stream(session_id: str) -> InFlightStreamTurn | None:
    """Lookup helper — used by HTTP layer to detect attach vs new."""
    return _inflight_streams.get(session_id)


def set_stream_task(session_id: str, task: asyncio.Task) -> None:
    """Attach the spawned producer task to an existing streaming turn."""
    entry = _inflight_streams.get(session_id)
    if entry is not None:
        entry.task = task


def set_client(session_id: str, client: Any) -> None:
    """Attach the active SDK client so interrupt can terminate its subprocess."""
    entry = _inflight.get(session_id)
    if entry is not None:
        entry.client = client
        return
    stream_entry = _inflight_streams.get(session_id)
    if stream_entry is not None:
        stream_entry.client = client


def stream_stats() -> dict:
    """Streaming counterpart of :func:`stats` — used by the load sampler."""
    return {
        "size": len(_inflight_streams),
        "session_ids": list(_inflight_streams.keys()),
    }


# ---------------------------------------------------------------------------
# Sidecar (thinking) channel registry
#
# Sidecar subscribers don't go through ``acquire_stream`` — they read from
# whatever channel the producer registers here for the lifetime of one
# main turn. Empty when no turn is in-flight (sidecar 404).
# ---------------------------------------------------------------------------

_thinking_channels: dict[str, EventChannel] = {}

# Per-session ``asyncio.Event`` set by ``register_thinking_channel``. Lets
# ``await_thinking_channel`` block until the registration races complete
# without spin-polling. Cleared in ``unregister_thinking_channel`` so a
# subsequent turn starts with a fresh signal.
_thinking_channel_ready: dict[str, asyncio.Event] = {}


def register_thinking_channel(session_id: str, channel: EventChannel) -> None:
    _thinking_channels[session_id] = channel
    evt = _thinking_channel_ready.get(session_id)
    if evt is None:
        evt = asyncio.Event()
        _thinking_channel_ready[session_id] = evt
    evt.set()


def unregister_thinking_channel(session_id: str) -> None:
    _thinking_channels.pop(session_id, None)
    _thinking_channel_ready.pop(session_id, None)


def get_thinking_channel(session_id: str) -> EventChannel | None:
    return _thinking_channels.get(session_id)


async def await_thinking_channel(
    session_id: str,
    *,
    timeout: float,
) -> EventChannel | None:
    """Return the registered channel, blocking up to ``timeout`` seconds.

    Closes the unavoidable race between two concurrent client requests:
    ``POST /chat/stream`` registers the channel inside its handler before
    returning, but ``GET /thinking/stream`` from the same caller can hit
    the platform first (the caller spawns both tasks on the same event-
    loop tick). Without this, the GET sees ``None`` and 404s; the caller
    then retries up to 20 times at 0.5s each — noisy log + measurable
    first-thinking latency.

    Fast path: channel already registered → return immediately. Otherwise
    wait on the ``asyncio.Event`` set by ``register_thinking_channel`` up
    to ``timeout``. Returns ``None`` on timeout so the caller still emits
    a clean 404 for genuinely-absent turns (the legitimate "no in-flight"
    case).
    """
    ch = _thinking_channels.get(session_id)
    if ch is not None:
        return ch
    evt = _thinking_channel_ready.get(session_id)
    if evt is None:
        evt = asyncio.Event()
        _thinking_channel_ready[session_id] = evt
    try:
        await asyncio.wait_for(evt.wait(), timeout=timeout)
    except TimeoutError:
        return None
    return _thinking_channels.get(session_id)
