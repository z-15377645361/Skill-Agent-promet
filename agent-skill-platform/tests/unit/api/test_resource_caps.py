"""Body size limit + global concurrency cap middleware."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from api import middleware as middleware_module
from api import runner

# ---------------------------------------------------------------------------
# Body size limit
# ---------------------------------------------------------------------------

def test_oversize_body_rejected_with_413(client):
    """A body larger than the 1 MiB default cap is refused at the middleware
    layer with HTTP 413, before the route handler ever runs."""
    big = "x" * (2 * 1024 * 1024)  # 2 MiB > 1 MiB default cap
    resp = client.post(
        "/api/v1/projects/datavibe/conversations/datavibe/start",
        json={"topic": big},
    )
    assert resp.status_code == 413
    assert "exceeds" in resp.text.lower()


def test_normal_body_passes(client, monkeypatch):
    """Sub-cap bodies are unaffected — sanity check that the middleware
    didn't break the happy path."""
    monkeypatch.setattr(
        runner, "run_skill",
        AsyncMock(return_value={
            "session_id": "s",
            "message": "ok",
            "skill_loaded": True,
            "done": True,
            "session_state": {"status": "completed", "is_final": True},
            "artifacts": [], "resources": [],
            "duration_ms": 10, "cost_usd": 0.0,
        }),
    )
    resp = client.post(
        "/api/v1/projects/datavibe/conversations/datavibe/start",
        json={"topic": "small topic"},
    )
    assert resp.status_code == 200


# ---------------------------------------------------------------------------
# Global concurrency cap
# ---------------------------------------------------------------------------

@pytest.fixture
def _at_capacity(monkeypatch):
    """Pin the in-flight counter at the cap so the next incoming request
    sees a 'queue full' state without us needing to actually hold real
    long-lived requests open."""
    monkeypatch.setattr(
        middleware_module, "_inflight", middleware_module.API_GLOBAL_CONCURRENCY,
    )
    yield
    # ``monkeypatch`` already restores the module attribute on teardown,
    # but be defensive in case someone refactors the fixture.
    middleware_module._inflight = 0


def test_concurrency_cap_returns_429(client, _at_capacity):
    resp = client.get("/api/v1/sessions")
    assert resp.status_code == 429
    assert resp.headers.get("Retry-After")


def test_health_bypasses_concurrency_cap(client, _at_capacity):
    """``/health`` must always answer — load balancers probe it even on a
    saturated worker."""
    resp = client.get("/health")
    assert resp.status_code == 200


def test_inflight_releases_after_request(client, monkeypatch):
    """Slot must be released regardless of handler success/failure."""
    monkeypatch.setattr(
        runner, "run_skill",
        AsyncMock(return_value={
            "session_id": "s",
            "message": "ok",
            "skill_loaded": True,
            "done": True,
            "session_state": {"status": "completed", "is_final": True},
            "artifacts": [], "resources": [],
            "duration_ms": 10, "cost_usd": 0.0,
        }),
    )
    before = middleware_module.inflight_count()
    resp = client.post(
        "/api/v1/projects/datavibe/conversations/datavibe/start",
        json={"topic": "ok"},
    )
    assert resp.status_code == 200
    assert middleware_module.inflight_count() == before
