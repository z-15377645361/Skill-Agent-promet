"""Idle-timeout wrapper + error broadcast helper for producer loops.

Internal to the streaming package — the underscore prefix on the
module name keeps it out of the public re-export surface in
``__init__.py``.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator

from src import pubsub

logger = logging.getLogger("datavibe.streaming")


# Per-FRAME gap timeout (silence detector), NOT turn duration. Each frame
# resets it. The platform now emits a heartbeat ~1Hz for the whole turn (see
# its ``_heartbeat_emitter``; the frontend's in-flight bubble rotates on it),
# so a healthy turn's frame gap stays ~1s no matter how long it runs — this
# only fires when the platform genuinely goes silent (death / hang / restart).
# 120s gives ~120x margin over the 1s heartbeat while detecting a platform
# restart in ~2 min instead of 10. On fire, the producer tries recovery
# (poll the auto-resumed turn) before failing — see ``run_streamer``.
# Was 600s, sized for the pre-heartbeat era (deep web research could go ~5 min
# silent); obsolete once heartbeats landed.
PRODUCER_IDLE_FRAME_TIMEOUT_S = 120


async def _frames_with_idle_timeout(stream: AsyncIterator[dict], label: str) -> AsyncIterator[dict]:
    """Wrap an async-iterator of platform frames with a per-frame timeout.

    No frame within ``PRODUCER_IDLE_FRAME_TIMEOUT_S`` → raise
    ``asyncio.TimeoutError`` so the surrounding producer can broadcast
    a clean error and exit. Without this, a hung upstream keeps the
    producer task alive indefinitely (memory + connection leak).

    ``session_id`` is intentionally NOT a parameter — the caller bound
    it to the contextvar via ``set_session``, so the log line below
    picks it up through the log filter.
    """
    it = stream.__aiter__()
    while True:
        try:
            frame = await asyncio.wait_for(
                it.__anext__(),
                timeout=PRODUCER_IDLE_FRAME_TIMEOUT_S,
            )
        except StopAsyncIteration:
            return
        except TimeoutError:
            logger.warning(
                "%s idle for %ds — aborting",
                label,
                PRODUCER_IDLE_FRAME_TIMEOUT_S,
            )
            raise
        yield frame


def _broadcast_error(session_id: str, message: str, code: str) -> None:
    pubsub.broadcast(
        session_id,
        pubsub.sse_event("error", {"error": message, "code": code}),
    )
