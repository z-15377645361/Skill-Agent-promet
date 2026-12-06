"""RequestIDMiddleware + SecurityHeadersMiddleware contract tests.

These middlewares are pure ASGI (no BaseHTTPMiddleware), so they don't
go through Starlette's response-buffering path. The tests exercise the
header propagation; SSE streaming bodies are covered indirectly by the
streaming tests, which would break if the middleware buffered.
"""

from __future__ import annotations

import httpx
import pytest
from httpx import ASGITransport

from src import main
from tests.conftest import TMP_DB_PATH  # noqa: F401  -- ensures import order


@pytest.fixture
async def client():
    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://test",
    ) as client:
        yield client


# ---------------------------------------------------------------------------
# RequestIDMiddleware
# ---------------------------------------------------------------------------


async def test_request_id_generated_when_absent(client):
    """A request without ``X-Request-ID`` gets one stamped on the
    response — operators can't correlate logs without one."""
    resp = await client.get("/health")
    rid = resp.headers.get("x-request-id")
    assert rid, "X-Request-ID must be present on every response"
    # uuid4().hex form: 32 hex chars.
    assert len(rid) == 32
    assert all(c in "0123456789abcdef" for c in rid)


async def test_request_id_propagated_when_supplied(client):
    """A caller-supplied id is preserved end-to-end so external traces
    line up. Length / charset are not validated against a regex — we
    accept whatever the upstream system uses."""
    custom = "custom-trace-id-1234"
    resp = await client.get("/health", headers={"X-Request-ID": custom})
    assert resp.headers.get("x-request-id") == custom


async def test_request_id_oversized_caller_value_is_dropped(client):
    """A caller can't blow up downstream log lines with a megabyte id —
    anything over 128 chars gets replaced with a fresh uuid."""
    huge = "x" * 1024
    resp = await client.get("/health", headers={"X-Request-ID": huge})
    rid = resp.headers.get("x-request-id")
    assert rid != huge
    assert len(rid) == 32  # fell back to uuid4().hex


# ---------------------------------------------------------------------------
# SecurityHeadersMiddleware
# ---------------------------------------------------------------------------


async def test_baseline_security_headers_on_every_response(client):
    """Headers that should appear on EVERY response — including ones
    handled before the route (CORS rejections, errors)."""
    resp = await client.get("/health")
    assert resp.headers.get("x-content-type-options") == "nosniff"
    assert resp.headers.get("referrer-policy") == "strict-origin-when-cross-origin"
    assert resp.headers.get("x-frame-options") == "DENY"


async def test_security_headers_on_404(client):
    """A 404 still gets headers — Starlette's default 404 handler must
    not bypass our wrapping middleware."""
    resp = await client.get("/no-such-route")
    assert resp.status_code == 404
    assert resp.headers.get("x-content-type-options") == "nosniff"


async def test_hsts_only_when_cookie_secure(monkeypatch):
    """Strict-Transport-Security must NOT appear on plain-HTTP dev
    deploys (SSO_COOKIE_SECURE=false in the test env). Setting HSTS
    with cookie_secure=false would be a footgun on localhost."""
    resp = await httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://test",
    ).get("/health")
    assert resp.headers.get("strict-transport-security") is None
