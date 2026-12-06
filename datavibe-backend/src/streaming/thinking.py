"""Reasoning-sidecar consumer (``/thinking/stream``).

Started as a sibling task of each producer once ``run_id`` is known.
Two responsibilities:

1. Buffer reasoning chunks into ``_TurnState.thinking_buffer`` so a
   /thinking subscriber that connects mid-turn (e.g. after a page
   refresh) can replay what was emitted before its subscription.
2. Broadcast ``thinking_delta`` / ``done`` / ``error`` events to the
   ``thinking:<session_id>`` pubsub topic — one consumer fans out to N
   sidebar subscribers, so the platform doesn't see N open
   thinking-stream connections per session.

Stream functions (``stream_thinking``, ``StreamingDisabledError``) are
accessed via the ``streaming`` package itself (not direct
``from src.agent import ...``) so test patches on
``streaming.stream_thinking`` take effect at call time — see the
package ``__init__.py`` docstring for the full mechanism.
"""

from __future__ import annotations

import asyncio
import logging

from src import pubsub

# Late-bound reference to the streaming package so test patches on
# ``streaming.stream_thinking`` / ``streaming.StreamingDisabledError``
# take effect at call time. ``from src import streaming`` returns the
# partially-loaded package while ``__init__.py`` is still executing;
# the module-attribute lookups below resolve at call time, by which
# point ``__init__.py`` has populated them.
from src import streaming as _pkg
from src.streaming.state import (
    _TurnState,
    thinking_topic,
)

logger = logging.getLogger("datavibe.streaming")

# Soft cap on the thinking-sidecar replay buffer (characters across all
# captured chunks). Long reasoning traces can run into hundreds of KB;
# we keep the most recent slice rather than letting the buffer eat
# memory unbounded. 128 KiB recovers several pages of reasoning; past
# that, oldest chunks drop. Wiped on producer cleanup.
_THINKING_BUFFER_CHAR_CAP = 128 * 1024
_INITIAL_RETRY_DELAY_SECONDS = 0.5
_MAX_RETRY_DELAY_SECONDS = 10.0
_MAX_RETRY_ATTEMPTS = 20


async def _consume_thinking(
    session_id: str,
    state: _TurnState,
    run_id: str,
) -> None:
    """Read the platform's reasoning sidecar; buffer + fan out via pubsub.

    Buffer cap: when running total of characters would exceed
    ``_THINKING_BUFFER_CHAR_CAP``, drop oldest chunks until the next
    chunk fits. The start of a very long trace is lost on refresh past
    the cap, but that beats unbounded memory or dropping recent context.

    On 404 (sidecar not ready yet), retries with exponential backoff
    up to MAX_RETRIES times. Thinking can take 20+ seconds to appear
    (e.g. web searches block the model), so the retry loop stays alive
    long enough to catch slow-thinking turns.
    """
    topic = thinking_topic(session_id)

    logger.info(
        "[thinking] consumer starting run_id=%s",
        run_id,
    )
    delay = _INITIAL_RETRY_DELAY_SECONDS
    max_delay = _MAX_RETRY_DELAY_SECONDS

    for attempt in range(_MAX_RETRY_ATTEMPTS):
        try:
            async for frame in _pkg.stream_thinking(run_id):
                event = frame.get("event")
                data = frame.get("data") or {}
                if not isinstance(data, dict):
                    continue

                logger.debug(
                    "[thinking] recv event=%s len=%d",
                    event,
                    len(data.get("delta", "")) if event == "thinking_delta" else 0,
                )

                if event == "thinking_delta":
                    text = data.get("delta", "")
                    if not text:
                        continue
                    logger.debug(
                        "[thinking] len=%d text=%r",
                        len(text),
                        text,
                    )
                    while (
                        state.thinking_chars + len(text) > _THINKING_BUFFER_CHAR_CAP
                        and state.thinking_buffer
                    ):
                        dropped = state.thinking_buffer.popleft()
                        state.thinking_chars -= len(dropped)
                    state.thinking_buffer.append(text)
                    state.thinking_chars += len(text)
                    pubsub.broadcast(
                        topic,
                        pubsub.sse_event(
                            "thinking_delta",
                            {"delta": text},
                        ),
                    )
                elif event == "done":
                    pubsub.broadcast(topic, pubsub.sse_event("done", {}))
                    return
                elif event == "error":
                    pubsub.broadcast(
                        topic,
                        pubsub.sse_event(
                            "error",
                            {
                                "error": data.get("message", "unknown error"),
                                "code": data.get("code"),
                            },
                        ),
                    )
                    return
            # stream ended without chunks — turn done, no thinking was emitted
            return
        except asyncio.CancelledError:
            raise
        except _pkg.StreamingDisabledError as exc:
            # 404 from platform — sidecar not ready yet. Retry with backoff.
            if attempt < _MAX_RETRY_ATTEMPTS - 1:
                logger.info(
                    "thinking sidecar 404 (attempt %d/%d) run=%s, retrying in %.1fs",
                    attempt + 1,
                    _MAX_RETRY_ATTEMPTS,
                    run_id,
                    delay,
                )
                await asyncio.sleep(delay)
                delay = min(delay * 2, max_delay)
                continue
            # All retries exhausted — give up gracefully
            detail = exc.args[0] if exc.args else "(no detail)"
            logger.warning(
                "thinking consumer disabled run=%s detail=%r (gave up after %d retries)",
                run_id,
                detail,
                _MAX_RETRY_ATTEMPTS,
            )
            pubsub.broadcast(
                topic,
                pubsub.sse_event(
                    "error",
                    {
                        "error": str(exc),
                        "code": "stream_disabled",
                    },
                ),
            )
            return
        except Exception as exc:
            logger.exception("thinking consumer unexpected error run=%s", run_id)
            pubsub.broadcast(
                topic,
                pubsub.sse_event(
                    "error",
                    {
                        "error": f"Thinking consumer failed: {exc}",
                        "code": "stream_failed",
                    },
                ),
            )
            return
