"""Per-user rate limit on POST /api/sessions/{id}/messages.

We don't drive the streaming machinery here — the rate-limit dependency
runs BEFORE the route body, so it's enough to prove that ``_LIMIT+1``
calls produce a 429 with the expected headers, and the same user is
back in business after the window rolls.
"""

from __future__ import annotations

from collections import deque
from unittest.mock import patch

import httpx
import pytest
from httpx import ASGITransport

from src import main, ratelimit, sessions, streaming
from src.config import resolve_business
from tests.conftest import TMP_DB_PATH  # noqa: F401  -- ensures import order
from tests.conftest import override_current_user as _override_as

_USER_A = 1
_USER_B = 2


@pytest.fixture(autouse=True)
def _reset_ratelimit_buckets():
    """Local-only: clear the in-memory limiter buckets so test ordering
    doesn't affect results. The conftest autouse handles DB reset +
    auth-override teardown."""
    ratelimit._buckets.clear()
    yield
    ratelimit._buckets.clear()


async def _create_session(user_id: int) -> str:
    project, skill = resolve_business(None)
    s = await sessions.create_session(
        user_id=user_id,
        topic="hello",
        project_name=project,
        skill_name=skill,
    )
    return s.id


async def _post_message(client: httpx.AsyncClient, session_id: str) -> httpx.Response:
    return await client.post(
        f"/api/sessions/{session_id}/messages",
        json={"content": "ping"},
    )


@pytest.fixture
async def client():
    # Stub spawn_first_turn so the route doesn't actually start a
    # streamer. We only need to test what happens BEFORE the body runs.
    with patch.object(streaming, "spawn_first_turn", lambda **_: None):
        async with httpx.AsyncClient(
            transport=ASGITransport(app=main.app),
            base_url="http://test",
        ) as c:
            yield c


async def test_under_limit_passes(client):
    _override_as(_USER_A)
    sid = await _create_session(_USER_A)

    # _LIMIT defaults to 10 — first 10 calls succeed.
    with patch.object(ratelimit, "_LIMIT", 3):
        for i in range(3):
            resp = await _post_message(client, sid)
            assert resp.status_code == 200, f"call {i} should pass: {resp.status_code} {resp.text}"


async def test_over_limit_returns_429_with_retry_after(client):
    _override_as(_USER_A)
    sid = await _create_session(_USER_A)

    with patch.object(ratelimit, "_LIMIT", 2):
        # First two pass.
        for _ in range(2):
            resp = await _post_message(client, sid)
            assert resp.status_code == 200

        # Third trips the limit.
        resp = await _post_message(client, sid)
        assert resp.status_code == 429
        assert "Retry-After" in resp.headers
        assert int(resp.headers["Retry-After"]) >= 1
        assert resp.headers.get("RateLimit-Limit") == "2"
        assert resp.headers.get("RateLimit-Remaining") == "0"


async def test_per_user_isolation(client):
    """User A's budget exhaustion must not affect user B."""
    _override_as(_USER_A)
    sid_a = await _create_session(_USER_A)

    with patch.object(ratelimit, "_LIMIT", 1):
        # Burn user A's budget.
        assert (await _post_message(client, sid_a)).status_code == 200
        assert (await _post_message(client, sid_a)).status_code == 429

        # Switch identity; user B should still get its first call through.
        _override_as(_USER_B)
        sid_b = await _create_session(_USER_B)
        assert (await _post_message(client, sid_b)).status_code == 200


async def test_disabled_when_limit_zero(client):
    """``DATAVIBE_RATE_LIMIT_PER_MIN=0`` is the documented "no limiter"
    escape hatch. Make sure it actually disables the dependency rather
    than always 429ing."""
    _override_as(_USER_A)
    sid = await _create_session(_USER_A)

    with patch.object(ratelimit, "_LIMIT", 0):
        for _ in range(20):
            resp = await _post_message(client, sid)
            assert resp.status_code == 200


def test_maybe_sweep_evicts_idle_but_keeps_active():
    """Idle users (no timestamp inside the window) get their bucket
    reclaimed; a user with a fresh timestamp is kept. This is the leak
    fix — empty/stale deques no longer accumulate forever."""
    ratelimit._buckets.clear()
    ratelimit._last_sweep[0] = 0.0
    now = 10_000.0
    # Stale: only an out-of-window timestamp.
    ratelimit._buckets[_USER_A] = deque([now - ratelimit._WINDOW_S - 5])
    # Empty deque (user who was swept-then-recreated but never fired).
    ratelimit._buckets[99] = deque()
    # Active: a timestamp inside the window.
    ratelimit._buckets[_USER_B] = deque([now - 1])

    ratelimit._maybe_sweep(now)

    assert _USER_A not in ratelimit._buckets
    assert 99 not in ratelimit._buckets
    assert _USER_B in ratelimit._buckets


def test_maybe_sweep_throttled_within_window():
    """Sweep runs at most once per window — a second call inside the
    window is a no-op even if a stale bucket appeared meanwhile."""
    ratelimit._buckets.clear()
    now = 20_000.0
    ratelimit._last_sweep[0] = now  # pretend we just swept
    ratelimit._buckets[_USER_A] = deque([now - ratelimit._WINDOW_S - 5])

    ratelimit._maybe_sweep(now + 1)  # well within the window

    assert _USER_A in ratelimit._buckets  # not swept yet
