"""Best-effort SDK client pool.

Cache the connected ``ClaudeSDKClient`` for ``_POOL_TTL_SECONDS`` after the
last successful turn. On the next turn for the same ``session_id``:

- cache hit → reuse the live subprocess (skips ``connect`` + jsonl replay)
- cache miss / cached client errors out → caller falls through to the cold
  path (build new client from ``options`` with ``resume=sdk_session_id``)

This is "best-effort": any failure on the cached client just evicts it and
the cold path runs. Concurrency on the same ``session_id`` is *not*
protected here — that's the inflight registry's job. Without protection,
two concurrent turns on the same session_id race the subprocess's
stdin/stdout (with cache) or the jsonl file (without cache); the cache
makes the failure mode noisier but not fundamentally different.

Eviction:

- Periodic (every minute, started by ``app.lifespan``) — drops idle
  entries past TTL.
- On lifespan shutdown — disconnects all clients cleanly.
"""

from __future__ import annotations

import os
import time

from claude_agent_sdk import ClaudeSDKClient

import _load_metrics
from _logging import get_logger
from security import unregister_skill_content

logger = get_logger(__name__)

_pool: dict[str, ClaudeSDKClient] = {}
_pool_last_use: dict[str, float] = {}
# session_ids whose client is mid-turn — eviction must skip these even if
# ``last_use`` looks stale, otherwise a turn longer than TTL (datavibe single
# turn can be 9–19 min) gets its subprocess killed mid-flight by the
# 60-second sweep. Discovered in the first PR-D integration run.
_in_use: set[str] = set()
_POOL_TTL_SECONDS = int(os.getenv("CLIENT_POOL_TTL_SECONDS", "300"))
# Hard cap on cached subprocess count. Each ``claude`` CLI child is ~50-100 MB
# RSS + a handful of FDs; at 100 that's 5-10 GB worst case, fits comfortably
# under a single-uvicorn deploy with typical 16-32 GB. The 60s sweep evicts
# idle clients on TTL, but a burst of new sessions arriving inside one sweep
# window can otherwise push the pool unboundedly — this cap is the inline
# backstop. Override via env when sizing for larger hosts.
_POOL_MAX_SIZE = int(os.getenv("CLIENT_POOL_MAX_SIZE", "100"))


def get_cached(session_id: str) -> ClaudeSDKClient | None:
    return _pool.get(session_id)


def _lru_idle_session() -> str | None:
    """Return the oldest cached session that is NOT mid-turn (``_in_use``).

    Returns ``None`` when every cached client is in_use — caller decides
    whether to skip caching (preferred: pool is best-effort) rather than
    kill someone else's live turn.
    """
    candidates = [(t, sid) for sid, t in _pool_last_use.items() if sid not in _in_use]
    if not candidates:
        return None
    candidates.sort()
    return candidates[0][1]


async def cache_client(session_id: str, client: ClaudeSDKClient) -> bool:
    """Insert ``client`` into the pool, evicting an LRU idle client when full.

    Returns ``True`` when the client was cached, ``False`` when the cap is
    reached and every existing entry is in_use (no eviction candidate). On
    a ``False`` return the caller keeps the client alive for the current
    turn only — pool semantics are best-effort, so missing a cache slot
    just forces the next continuation onto the cold path.
    """
    if session_id not in _pool and len(_pool) >= _POOL_MAX_SIZE:
        victim_sid = _lru_idle_session()
        if victim_sid is None:
            logger.info(
                "[pool-cap] full and all in_use — skip caching session=%s",
                session_id,
            )
            return False
        victim = _pool.pop(victim_sid, None)
        _pool_last_use.pop(victim_sid, None)
        # Skill fingerprints + load-metrics binding share pool lifetime
        # (same teardown as ``evict_idle_clients``). No further turns can
        # land on the victim session without rebinding, which would
        # re-register both, so dropping them here is safe.
        unregister_skill_content(victim_sid)
        _load_metrics.unbind_session(victim_sid)
        if victim is not None:
            try:
                await victim.disconnect()
            except Exception as exc:
                logger.warning(
                    "[pool-cap] disconnect failed for session=%s: %s",
                    victim_sid,
                    exc,
                )
        logger.info(
            "[pool-cap] LRU evict session=%s to admit session=%s",
            victim_sid,
            session_id,
        )
    _pool[session_id] = client
    _pool_last_use[session_id] = time.monotonic()
    # Feed the window peak: pool size == number of live ``claude`` subprocesses,
    # the dominant memory/FD pressure signal for capacity planning.
    _load_metrics.observe_cli(len(_pool))
    return True


def touch(session_id: str) -> None:
    """Update last-use timestamp for an already-cached client."""
    _pool_last_use[session_id] = time.monotonic()


def evict(session_id: str) -> ClaudeSDKClient | None:
    """Remove ``session_id`` from the pool and return the client (caller
    decides whether to disconnect)."""
    client = _pool.pop(session_id, None)
    _pool_last_use.pop(session_id, None)
    return client


def mark_in_use(session_id: str) -> None:
    _in_use.add(session_id)


def unmark_in_use(session_id: str) -> None:
    _in_use.discard(session_id)


def is_in_use(session_id: str) -> bool:
    return session_id in _in_use


async def evict_idle_clients() -> int:
    """Disconnect cached clients idle for more than ``_POOL_TTL_SECONDS``.

    Called on a 60s timer from ``app.lifespan._periodic_pool_evict``. Returns
    the number of clients evicted (for logging / metrics).

    Skips clients currently mid-turn (``_in_use``) — without this guard, a
    long datavibe turn (>5 min) would have its subprocess killed by the
    sweep while still actively running, forcing every continuation onto the
    cold path.
    """
    cutoff = time.monotonic() - _POOL_TTL_SECONDS
    stale = [
        sid for sid, t in _pool_last_use.items() if t < cutoff and sid not in _in_use
    ]
    for sid in stale:
        client = _pool.pop(sid, None)
        _pool_last_use.pop(sid, None)
        # Skill fingerprints share the pool's idle lifetime — once the
        # SDK client is gone, no further turns can run on this session
        # without rebinding (which re-registers), so the fingerprints
        # are safe to drop. The load-metrics session→skill binding shares
        # that lifetime for the same reason.
        unregister_skill_content(sid)
        _load_metrics.unbind_session(sid)
        if client is None:
            continue
        try:
            await client.disconnect()
        except Exception as exc:
            logger.warning("[pool] disconnect failed for session=%s: %s", sid, exc)
    if stale:
        logger.info("[pool] evicted %d idle client(s)", len(stale))
    return len(stale)


async def shutdown_pool() -> None:
    """Disconnect every cached client. Called from lifespan teardown.

    On shutdown we don't honour ``_in_use`` — the lifespan is already past
    yield, so any in-flight turn has been cancelled by FastAPI's request
    teardown. Disconnecting unconditionally avoids leaking subprocesses.
    """
    sessions_to_close = list(_pool.keys())
    for sid in sessions_to_close:
        client = _pool.pop(sid, None)
        _pool_last_use.pop(sid, None)
        _in_use.discard(sid)
        _load_metrics.unbind_session(sid)
        if client is None:
            continue
        try:
            await client.disconnect()
        except Exception as exc:
            logger.warning(
                "[pool] shutdown disconnect failed for session=%s: %s", sid, exc
            )
    if sessions_to_close:
        logger.info("[pool] shutdown: closed %d client(s)", len(sessions_to_close))


def pool_stats() -> dict:
    """Inspection helper for tests / future health endpoint."""
    return {
        "size": len(_pool),
        "in_use": len(_in_use),
        "ttl_seconds": _POOL_TTL_SECONDS,
        "session_ids": list(_pool.keys()),
    }
