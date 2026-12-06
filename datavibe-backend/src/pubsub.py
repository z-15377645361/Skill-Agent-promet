"""In-process SSE pubsub registry.

A single producer task per session writes the DB and broadcasts SSE events
to every active subscriber. The SSE endpoint is a passive subscriber — it
registers a queue, replays the last known ``session_state`` on connect,
and forwards live events.

Producer kinds (see ``streaming.py``):

  - ``run_skill_streamer`` drives the platform's first-turn /start/stream
    endpoint, captures the platform-allocated session id from the first
    SSE frame, persists it as ``platform_session_id``, then runs the
    same translator as ``run_streamer``.
  - ``run_streamer`` drives /chat/stream for every subsequent turn.

Concurrency notes:

- asyncio is single-threaded; mutating ``_subscribers`` between awaits
  is safe without a lock as long as register/unregister and broadcast
  don't ``await`` mid-mutation. ``put_nowait`` is non-blocking so
  broadcasts never yield. We still snapshot the list before iterating
  so a concurrent unsubscribe can't mutate the list during the loop.
- Subscriber queues are bounded (``SUBSCRIBER_QUEUE_MAX``). A stalled
  SSE consumer that fails to drain falls behind, ``put_nowait`` raises
  ``QueueFull``, and we drop the event for THAT subscriber only — every
  other subscriber keeps receiving normally. Unbounded queues would let
  a stuck consumer grow memory until OOM; with a bound the worst case
  is a few missed heartbeats on one client (the next state event still
  re-syncs the UI).
- Single-process model. Multi-worker deploys would need a Redis-backed
  pubsub since these dicts are per-process.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import Callable, Coroutine

logger = logging.getLogger("datavibe.pubsub")


# Queue depth chosen so a heartbeat-every-second turn lasting ~4 minutes
# (~250 events) fits even on a sluggish client; anything past this is a
# real problem (consumer fully stuck), and dropping events is safer than
# unbounded growth.
SUBSCRIBER_QUEUE_MAX = 256


# Per-session subscriber queues.
_subscribers: dict[str, list[asyncio.Queue]] = {}

# Active producer task per session_id — when /messages spawns a new producer
# (because the user sent a new turn), we cancel the previous one. Without
# this two producers race on the same run_id, double-broadcast every event,
# and the old one keeps consuming long after the new turn is done.
_active_producers: dict[str, asyncio.Task] = {}


# ---------------------------------------------------------------------------
# SSE event helper
# ---------------------------------------------------------------------------


def sse_event(event: str, data: object) -> dict:
    """Build a sse_starlette event dict whose ``data`` is a real JSON string.

    Without this helper sse_starlette would call ``str(data)`` on a Python
    dict and emit a Python repr (single quotes, None/True/False), which is
    not valid JSON and breaks browser parsing whenever message content
    contains an unescaped double quote.
    """
    if isinstance(data, str):
        return {"event": event, "data": data}
    return {"event": event, "data": json.dumps(data, ensure_ascii=False)}


# ---------------------------------------------------------------------------
# Subscriber lifecycle
# ---------------------------------------------------------------------------


def subscribe(session_id: str) -> asyncio.Queue:
    queue: asyncio.Queue = asyncio.Queue(maxsize=SUBSCRIBER_QUEUE_MAX)
    _subscribers.setdefault(session_id, []).append(queue)
    return queue


def unsubscribe(session_id: str, queue: asyncio.Queue) -> None:
    subs = _subscribers.get(session_id)
    if not subs:
        return
    with contextlib.suppress(ValueError):
        subs.remove(queue)
    if not subs:
        _subscribers.pop(session_id, None)


def broadcast(session_id: str, event: dict) -> None:
    """Push ``event`` to every active subscriber. Never blocks the producer.

    A subscriber whose queue is full (consumer stalled or disconnected
    without us noticing yet) loses this event — but the producer keeps
    going for everyone else."""
    for q in list(_subscribers.get(session_id, ())):
        try:
            q.put_nowait(event)
        except asyncio.QueueFull:
            logger.warning(
                "[broadcast %s] subscriber queue full (size=%d) — dropping event",
                session_id,
                q.qsize(),
            )


# ---------------------------------------------------------------------------
# Producer lifecycle
# ---------------------------------------------------------------------------


def register_producer(session_id: str, task: asyncio.Task) -> None:
    """Cancel any prior producer for this session and install ``task``."""
    prev = _active_producers.pop(session_id, None)
    if prev and not prev.done():
        prev.cancel()
    _active_producers[session_id] = task
    task.add_done_callback(
        lambda t: (
            _active_producers.pop(session_id, None)
            if _active_producers.get(session_id) is t
            else None
        )
    )


def cancel_producer(session_id: str) -> None:
    """Cancel any in-flight producer for this session (used by DELETE)."""
    prev = _active_producers.pop(session_id, None)
    if prev and not prev.done():
        prev.cancel()


async def cancel_all_producers(grace_seconds: float = 3.0) -> None:
    """Cancel every active producer and wait briefly for them to exit.

    Called from ``main.py``'s lifespan shutdown so a SIGTERM doesn't
    leave producer tasks dangling — without this they get torn at the
    asyncio event loop layer and the SSE connection drops mid-frame.
    Producers honour ``CancelledError`` cleanly (the streamer's
    ``except asyncio.CancelledError`` branch logs and re-raises) so a
    short grace window is enough to let them finalise the platform
    HTTP stream.

    Best-effort: any task that doesn't exit within ``grace_seconds`` is
    abandoned. We don't want to block container shutdown indefinitely
    on a stuck upstream.
    """
    tasks = [t for t in _active_producers.values() if not t.done()]
    _active_producers.clear()
    if not tasks:
        return
    for task in tasks:
        task.cancel()
    try:
        await asyncio.wait_for(
            asyncio.gather(*tasks, return_exceptions=True),
            timeout=grace_seconds,
        )
    except TimeoutError:
        logger.warning(
            "[shutdown] %d producer task(s) did not exit within %.1fs",
            sum(1 for t in tasks if not t.done()),
            grace_seconds,
        )


def spawn_producer(
    session_id: str,
    coro_factory: Callable[[], Coroutine[None, None, None]],
) -> asyncio.Task:
    """Start a producer task and register it; cancels any prior producer
    for this session_id. Caller passes a 0-arg coroutine factory so we
    don't need to know which producer flavour is starting."""
    task = asyncio.create_task(coro_factory())
    register_producer(session_id, task)
    return task
