"""Per-user in-memory rate limiter.

Single deployment, single worker (per ``docs/ARCHITECTURE.md`` §2.2) —
so an in-process counter is sufficient. If the deployment ever
externalizes pubsub to Redis, replace this module's storage with the
same Redis instance to keep the per-user budget consistent across
workers.

Sliding-window counter, not a true token bucket: cheaper to implement
without a background timer, and the failure mode (request denied with
``Retry-After``) is identical to the user.

Usage:

    @router.post("/api/sessions/{sid}/messages")
    async def send(
        ...,
        _rl: None = Depends(rate_limit_send_message),
    ): ...

Bypass: ``DATAVIBE_RATE_LIMIT_PER_MIN=0`` disables the dependency
entirely (handy for local load testing). Default is 10/minute, picked
because every send triggers a 9-19 minute platform turn — even a single
human user couldn't sustain more than a handful per minute, so 10
covers UX-driven retries without enabling abuse from a stolen cookie.
"""

from __future__ import annotations

import logging
import os
import time
from collections import deque

from colab_sso import OAuth2AccessToken
from fastapi import Depends, HTTPException, Request

from src.auth import current_user

logger = logging.getLogger("datavibe.ratelimit")


_LIMIT = int(os.getenv("DATAVIBE_RATE_LIMIT_PER_MIN", "10"))
_WINDOW_S = 60.0


# user_id -> deque of recent submission timestamps (monotonic seconds).
# We use a per-user deque rather than a single global table so the
# memory bound is (active users) × (limit), which stays tiny.
_buckets: dict[int, deque[float]] = {}

# Monotonic timestamp of the last idle-bucket sweep. ``_prune`` only
# touches the *calling* user's bucket, so a user who fires a few requests
# then never returns leaves an empty deque wired into ``_buckets``
# forever. In a single long-running process that's an unbounded (if slow)
# leak keyed by lifetime-distinct user_ids. ``_maybe_sweep`` reclaims
# those at most once per window — amortised O(active users), not per call.
_last_sweep: list[float] = [0.0]


def _prune(bucket: deque[float], now: float) -> None:
    """Drop timestamps older than the window so the bucket size only
    reflects the current minute. ``deque.popleft`` is O(1)."""
    cutoff = now - _WINDOW_S
    while bucket and bucket[0] < cutoff:
        bucket.popleft()


def _maybe_sweep(now: float) -> None:
    """Evict buckets with no submission inside the current window.

    Runs at most once per ``_WINDOW_S`` to keep the common path cheap. A
    swept user who returns just re-creates their bucket via
    ``setdefault`` — eviction is purely a memory reclaim, never affects
    the budget (anyone with a live timestamp in-window is kept)."""
    if now - _last_sweep[0] < _WINDOW_S:
        return
    _last_sweep[0] = now
    cutoff = now - _WINDOW_S
    stale = [uid for uid, b in _buckets.items() if not b or b[-1] < cutoff]
    for uid in stale:
        _buckets.pop(uid, None)


async def rate_limit_send_message(
    request: Request,
    user: OAuth2AccessToken = Depends(current_user),
) -> None:
    """FastAPI dependency: 429 if the caller is over budget for this turn.

    Sets ``Retry-After`` and the standard ``RateLimit-*`` headers so
    well-behaved clients back off. Logs at INFO when triggered (it's a
    business-relevant event, not a noisy DEBUG signal).
    """
    if _LIMIT <= 0:
        return

    now = time.monotonic()
    _maybe_sweep(now)
    bucket = _buckets.setdefault(user.user_id, deque())
    _prune(bucket, now)

    if len(bucket) >= _LIMIT:
        # Retry-after is "seconds until the oldest entry rolls off".
        retry_after = max(1, int(_WINDOW_S - (now - bucket[0])))
        logger.info(
            "rate-limited user_id=%d (count=%d limit=%d window=%ds)",
            user.user_id,
            len(bucket),
            _LIMIT,
            int(_WINDOW_S),
        )
        raise HTTPException(
            status_code=429,
            detail=f"Rate limit exceeded — retry in {retry_after}s",
            headers={
                "Retry-After": str(retry_after),
                "RateLimit-Limit": str(_LIMIT),
                "RateLimit-Remaining": "0",
                "RateLimit-Reset": str(retry_after),
            },
        )

    bucket.append(now)
