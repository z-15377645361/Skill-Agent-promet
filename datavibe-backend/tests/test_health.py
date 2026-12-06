"""Health / readiness endpoint tests.

The contract:
- ``/health`` is liveness — never depends on downstream services. Always
  200 if the process is up.
- ``/ready`` is readiness — 200 only when the SQLite check passes; 503
  when it fails. Probes use this to take the pod out of rotation.

Both endpoints are unauthenticated by design. We verify that and verify
that ``/health`` does not leak operational info that the previous
implementation did (the platform URL).
"""

from __future__ import annotations

import os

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


async def test_health_returns_minimal_ok(client):
    resp = await client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    # Exactly the public contract — nothing more, nothing less.
    assert body == {"status": "ok"}


async def test_health_does_not_leak_platform_url(client):
    """Regression: the prior /health echoed AGENT_PLATFORM_URL, exposing
    an internal hostname to anyone who could reach the liveness probe.
    Make sure that never comes back."""
    resp = await client.get("/health")
    body_text = resp.text
    assert "platform_url" not in body_text
    assert os.environ.get("AGENT_PLATFORM_URL", "") not in body_text


async def test_ready_ok_when_sqlite_responds(client):
    resp = await client.get("/ready")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["checks"]["sqlite"] == "ok"


async def test_ready_503_when_sqlite_unreachable(monkeypatch, client):
    """Point DATAVIBE_DB at an unwritable path so SELECT 1 fails.

    The endpoint reads the path at request time via the imported
    ``DATAVIBE_DB`` constant, so we patch that import binding rather
    than the env var (which is captured at module import time)."""
    from src.api import health as health_mod

    monkeypatch.setattr(
        health_mod,
        "DATAVIBE_DB",
        "/nonexistent/path/that/cannot/be/created.db",
    )
    resp = await client.get("/ready")
    assert resp.status_code == 503
    body = resp.json()
    assert body["status"] == "degraded"
    assert body["checks"]["sqlite"].startswith("fail:")


async def test_ready_503_when_results_dir_unwritable(monkeypatch, client, tmp_path):
    """Split-volume failure mode (CLAUDE.md §3): DB answers fine but the
    results mount is gone / not a writable dir. Readiness must go 503 so
    the pod leaves rotation instead of serving 502 on resource download.

    Point the results root at a path *under a regular file* so
    ``mkdir(parents=True)`` raises NotADirectoryError regardless of which
    user runs the test (more reliable than relying on perms)."""
    blocker = tmp_path / "blocker"
    blocker.write_text("not a dir")
    from src.api import health as health_mod

    monkeypatch.setattr(health_mod, "_results_root", lambda: blocker / "sub")

    resp = await client.get("/ready")
    assert resp.status_code == 503
    body = resp.json()
    assert body["status"] == "degraded"
    assert body["checks"]["results_dir"].startswith("fail:")
    # SQLite still healthy — only the results dir tripped readiness.
    assert body["checks"]["sqlite"] == "ok"
