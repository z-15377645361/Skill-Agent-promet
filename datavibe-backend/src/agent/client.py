"""Shared httpx connection pool for short-call platform requests.

Streaming calls (``start_stream`` / ``stream_chat`` / ``stream_thinking``)
deliberately do NOT share this pool — they hold a connection open for
the whole turn (9-19 minutes) and would otherwise starve poll/cancel
calls for that duration.
"""

from __future__ import annotations

import logging

import httpx

from src.config import AGENT_PLATFORM_API_KEY

logger = logging.getLogger("datavibe.agent.client")

_HEADERS: dict[str, str] = {}
if AGENT_PLATFORM_API_KEY:
    _HEADERS["Authorization"] = f"Bearer {AGENT_PLATFORM_API_KEY}"


def outbound_headers() -> dict[str, str]:
    """Return ``_HEADERS`` + the current datavibe ``request_id`` as
    ``X-Request-ID``.

    Platform's ``RequestIDMiddleware`` (``src/api/middleware.py:80`` in
    agent-skill-platform) honours an inbound ``X-Request-ID`` header and
    reuses it as the platform-side request id. This propagation lets a
    single user click trace through datavibe → platform with one id,
    instead of needing the 1-to-N mapping documented in
    ``agent-skill-platform/docs/94.debug.md §ID 体系``.

    The contextvar is set per asyncio Task by ``RequestIDMiddleware``
    in ``observability.py``; ``"-"`` if the call escapes a request
    context (test setup, background sweeper, etc.) in which case we
    omit the header and let platform mint a fresh id.
    """
    # Local import: ``client.py`` is imported during module init;
    # ``observability`` imports from elsewhere and might not have its
    # contextvars wired by the time ``client.py`` first loads.
    from src.observability import current_request

    rid = current_request()
    if not rid or rid == "-":
        return _HEADERS
    return {**_HEADERS, "X-Request-ID": rid}


# Short-call timeout. Long-running work happens inside the platform;
# datavibe just dispatches and polls.
_CLIENT_TIMEOUT = 30.0

# Pool sizing bumped above httpx defaults (10/20) because SSO
# introspection, platform polling, and short session calls all share
# this pool under bursty fan-out.
_POOL_LIMITS = httpx.Limits(
    max_connections=100,
    max_keepalive_connections=20,
)

_pool: httpx.AsyncClient | None = None


def _get_pool() -> httpx.AsyncClient:
    """Return (lazily creating) the shared client. Tests that monkey-patch
    ``httpx.AsyncClient`` still get a fresh client because the patched
    factory runs on the first call after the patch enters."""
    global _pool
    if _pool is None or _pool.is_closed:
        _pool = httpx.AsyncClient(timeout=_CLIENT_TIMEOUT, limits=_POOL_LIMITS)
    return _pool


async def close_pool() -> None:
    """Close the shared client; called from the FastAPI lifespan shutdown."""
    global _pool
    if _pool is not None and not _pool.is_closed:
        await _pool.aclose()
    _pool = None
