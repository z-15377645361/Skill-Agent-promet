"""Tests for the CSRF Origin/Referer middleware.

The middleware exists as defence-in-depth on top of SameSite=Lax cookies.
Coverage:

- GET / HEAD / OPTIONS bypass the check (idempotent / preflight)
- POST / DELETE with no Origin AND no Referer → allowed (curl, server-to-server)
- POST / DELETE with allowed Origin → allowed
- POST / DELETE with hostile Origin → 403
- POST / DELETE falling back to Referer → checked against allowlist
"""

from __future__ import annotations

import os

import httpx
import pytest
from colab_sso.core.oauth2 import OAuth2AccessToken
from colab_sso.fastapi.csrf import CSRFOriginMiddleware
from httpx import ASGITransport

from src import (
    auth,
    main,
    sessions,
)
from tests.conftest import TMP_DB_PATH

_USER = 1


def _user_token() -> OAuth2AccessToken:
    return OAuth2AccessToken(
        tenant_id=1,
        user_id=_USER,
        exp=2_000_000_000,
        scopes=[],
        expires_in=3600,
    )


@pytest.fixture(autouse=True)
async def _init_db():
    if os.path.exists(TMP_DB_PATH):
        os.unlink(TMP_DB_PATH)
    await sessions.init_db()
    main.app.dependency_overrides[auth.current_user] = _user_token
    yield
    main.app.dependency_overrides.pop(auth.current_user, None)


# Force a known allowlist for the test instead of inheriting whatever the
# developer's .env has set. CSRF now lives in the SDK's CSRFOriginMiddleware
# (mounted in main.py via install_csrf_protection); the allowlist is an
# instance kwarg captured at app construction. Repoint that kwarg on the
# live app and rebuild the middleware stack so the test drives a known set.
_TEST_ORIGINS = {"http://allowed.example", "http://localhost:3000"}


@pytest.fixture(autouse=True)
def _force_allowlist():
    saved = []
    for mw in main.app.user_middleware:
        if mw.cls is CSRFOriginMiddleware:
            saved.append((mw, mw.kwargs.get("allowed_origins")))
            mw.kwargs["allowed_origins"] = _TEST_ORIGINS
    main.app.middleware_stack = main.app.build_middleware_stack()
    yield
    for mw, original in saved:
        mw.kwargs["allowed_origins"] = original
    main.app.middleware_stack = main.app.build_middleware_stack()


async def test_get_bypasses_origin_check_even_from_evil_origin():
    """GET is read-only; cross-origin browsers can't read the response anyway,
    so the middleware doesn't reject it."""
    s = await sessions.create_session(
        user_id=_USER,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )

    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://test",
    ) as client:
        resp = await client.get(
            f"/api/sessions/{s.id}",
            headers={"origin": "http://evil.example"},
        )
    assert resp.status_code == 200


async def test_post_blocked_from_disallowed_origin():
    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://test",
    ) as client:
        resp = await client.post(
            "/api/sessions",
            json={"topic": "x"},
            headers={"origin": "http://evil.example"},
        )
    assert resp.status_code == 403
    assert "Origin not allowed" in resp.text


async def test_post_allowed_from_listed_origin():
    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://test",
    ) as client:
        resp = await client.post(
            "/api/sessions",
            json={"topic": "x"},
            headers={"origin": "http://allowed.example"},
        )
    assert resp.status_code == 201


async def test_delete_blocked_from_disallowed_origin():
    s = await sessions.create_session(
        user_id=_USER,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )

    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://test",
    ) as client:
        resp = await client.delete(
            f"/api/sessions/{s.id}",
            headers={"origin": "http://evil.example"},
        )
    assert resp.status_code == 403
    # Row must NOT have been deleted.
    assert await sessions.get_session(s.id) is not None


async def test_post_with_no_origin_and_no_referer_allowed():
    """curl / server-to-server: neither header present → allow.
    These are not browser-driven so the cookie attack model doesn't apply."""
    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://test",
    ) as client:
        resp = await client.post("/api/sessions", json={"topic": "y"})
    assert resp.status_code == 201


async def test_post_referer_fallback_blocked():
    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://test",
    ) as client:
        resp = await client.post(
            "/api/sessions",
            json={"topic": "z"},
            headers={"referer": "http://evil.example/some/page"},
        )
    assert resp.status_code == 403


async def test_post_referer_fallback_allowed():
    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://test",
    ) as client:
        resp = await client.post(
            "/api/sessions",
            json={"topic": "z"},
            headers={"referer": "http://allowed.example/some/page"},
        )
    assert resp.status_code == 201
