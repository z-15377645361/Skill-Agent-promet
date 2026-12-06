"""HTTP middleware: request ID, body size cap, global concurrency cap.

Extracted from ``api.app`` for clarity — the app factory now just wires
these in. Each middleware is independent; the only shared module-level
state is ``_inflight`` (used by ``GlobalConcurrencyMiddleware``).

Middleware ordering on the request is the inverse of the ``add_middleware``
call order in ``api.app::create_app``. See that file's comment for the
canonical run-order.
"""

from __future__ import annotations

import os
import uuid

from fastapi import Request, Response
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import PlainTextResponse

import _load_metrics
from _logging import get_logger

log = get_logger("api.middleware")


# ---------------------------------------------------------------------------
# Resource caps (env-tunable)
#
# ``API_MAX_BODY_BYTES`` — hard upper bound on a single request's body. The
# Pydantic ``max_length=4000`` on ``topic``/``feedback`` already caps the
# happy-path payload, but a malicious client could send other fields, a
# gigantic URL, a gzip bomb, etc. The middleware below stops them at the
# ASGI border before any handler runs. Default 1 MiB matches the reference.
#
# ``API_GLOBAL_CONCURRENCY`` — hard cap on simultaneously-running requests
# *across all sessions*. Skill turns can be 5–20 minutes each (datavibe);
# without a cap, slow turns pile up and exhaust the connection pool. Excess
# traffic is refused immediately with 429 + ``Retry-After`` so clients can
# back off cleanly instead of hanging on a queued request.
# ---------------------------------------------------------------------------

_DEFAULT_MAX_BODY_BYTES = 1 * 1024 * 1024  # 1 MiB
API_MAX_BODY_BYTES = int(os.getenv("API_MAX_BODY_BYTES", str(_DEFAULT_MAX_BODY_BYTES)))
API_GLOBAL_CONCURRENCY = int(os.getenv("API_GLOBAL_CONCURRENCY", "64"))
API_QUEUE_RETRY_AFTER = int(os.getenv("API_QUEUE_RETRY_AFTER", "30"))

# Process-wide in-flight counter for ``GlobalConcurrencyMiddleware``. We use
# a plain int (not ``asyncio.Semaphore``) because single-threaded asyncio
# makes ``check → increment`` atomic without an explicit lock — there is no
# ``await`` between the two statements, so no other task can interleave.
# An asyncio.Semaphore plus ``wait_for(..., timeout=0)`` looked tempting
# but ``wait_for`` raises ``TimeoutError`` *without* running the coroutine
# when timeout is 0, so the slot would never be acquired. Health endpoints
# bypass the cap entirely.
_inflight: int = 0

_BYPASS_CONCURRENCY_PATHS: frozenset[str] = frozenset(
    {
        "/health",
        "/healthz",
        "/api/v1/health",
    }
)


def inflight_count() -> int:
    """Inspection helper — used by tests, never by production code."""
    return _inflight


# ---------------------------------------------------------------------------
# Middleware
# ---------------------------------------------------------------------------


class RequestIDMiddleware(BaseHTTPMiddleware):
    """Stamp every response with an X-Request-ID and bind it as a logging context.

    The contextvar set here propagates to every ``await`` downstream, so any
    ``get_logger`` adapter call automatically picks up the right ``req=`` tag.
    """

    async def dispatch(self, request: Request, call_next):
        from _logging import (  # local import: avoid module-load cycle
            _client_ip,
            _request_id,
        )

        request_id = request.headers.get("x-request-id") or str(uuid.uuid4())
        request.state.request_id = request_id
        token = _request_id.set(request_id)
        # uvicorn --proxy-headers rewrites scope["client"] from a trusted XFF
        # before we get here, so request.client.host already reflects the real
        # client IP when configured. Falls back to "-" so downstream audit
        # emissions have a consistent placeholder.
        client_ip = request.client.host if request.client else "-"
        ip_token = _client_ip.set(client_ip)
        try:
            response: Response = await call_next(request)
            response.headers["X-Request-ID"] = request_id
            return response
        finally:
            _request_id.reset(token)
            _client_ip.reset(ip_token)


class BodySizeLimitMiddleware(BaseHTTPMiddleware):
    """Reject requests whose body exceeds ``max_bytes``.

    Two-layer check, since ``Content-Length`` is advisory and a malicious
    client can omit or lie about it:

    1. If the header is present and parses as an int, refuse immediately
       at 413.
    2. If the header is missing/garbled, wrap the receive callable so we
       count bytes as the body streams in; the first message that pushes
       the running total past the cap aborts with 413 too.

    Either way the handler never sees a body bigger than ``max_bytes``.
    """

    def __init__(self, app, max_bytes: int):
        super().__init__(app)
        self.max_bytes = max_bytes

    async def dispatch(self, request: Request, call_next):
        cl = request.headers.get("content-length")
        if cl is not None:
            try:
                if int(cl) > self.max_bytes:
                    # Body-size rejections are otherwise invisible — log them
                    # so abuse spikes (or a misbehaving client) surface in ops
                    # dashboards. WARNING level: it's client-driven, not a
                    # server bug, but worth tracking.
                    log.warning(
                        "[body-too-large] %s %s content_length=%s cap=%d",
                        request.method,
                        request.url.path,
                        cl,
                        self.max_bytes,
                    )
                    return PlainTextResponse(
                        f"Request body exceeds {self.max_bytes} bytes.",
                        status_code=413,
                    )
            except ValueError:
                # Malformed header — fall through to streaming check.
                pass

        # Streaming guard for missing / lying Content-Length. We replace
        # ``request._receive`` with a wrapper that aborts once the running
        # total exceeds the cap. Starlette caches the body on first read,
        # so wrapping receive once is enough.
        original_receive = request.receive
        seen = 0
        too_big = False

        async def limited_receive():
            nonlocal seen, too_big
            message = await original_receive()
            if message["type"] == "http.request":
                seen += len(message.get("body") or b"")
                if seen > self.max_bytes:
                    too_big = True
            return message

        request._receive = limited_receive  # type: ignore[attr-defined]
        response = await call_next(request)
        if too_big:
            # If the handler already ran with partial body it may have
            # produced a 422; prefer 413 so the client knows the real cause.
            log.warning(
                "[body-too-large] %s %s observed=%d cap=%d (header missing/lied)",
                request.method,
                request.url.path,
                seen,
                self.max_bytes,
            )
            return PlainTextResponse(
                f"Request body exceeds {self.max_bytes} bytes.",
                status_code=413,
            )
        return response


class GlobalConcurrencyMiddleware(BaseHTTPMiddleware):
    """Cap simultaneous in-flight requests; overflow → 429 + ``Retry-After``.

    Health-check paths bypass the cap so an overloaded worker can still
    answer the load balancer.

    Decision is non-blocking: if the current in-flight count is at the cap
    *right now* we refuse immediately. We never queue inside the API
    process — the client is in a better position to back off and retry
    than to wait blocking on this connection.
    """

    async def dispatch(self, request: Request, call_next):
        global _inflight
        path = request.url.path
        # /mcp is the gateway mount: its streamable-http connections can be
        # long-lived, and they must NOT consume the API's global concurrency
        # budget — otherwise an authenticated author opening N MCP connections
        # could 429 the whole /api/v1 surface. The gateway tools have their own
        # per-tool concurrency limits (KB_MAX_PARALLEL, search agent threshold).
        if (
            path in _BYPASS_CONCURRENCY_PATHS
            or path == "/mcp"
            or path.startswith("/mcp/")
        ):
            return await call_next(request)
        # No await between the check and the increment → atomic in
        # single-threaded asyncio. No race possible without a thread.
        if _inflight >= API_GLOBAL_CONCURRENCY:
            log.warning(
                "[concurrency] queue full (cap=%d) — refusing %s %s",
                API_GLOBAL_CONCURRENCY,
                request.method,
                request.url.path,
            )
            _load_metrics.note_rej429()
            return PlainTextResponse(
                "Server at capacity. Retry later.",
                status_code=429,
                headers={"Retry-After": str(API_QUEUE_RETRY_AFTER)},
            )
        _inflight += 1
        # Feed the window peak right after the increment so a spike between
        # two 60s load snapshots is still captured in ``http_peak``.
        _load_metrics.observe_http(_inflight)
        try:
            return await call_next(request)
        finally:
            _inflight -= 1
