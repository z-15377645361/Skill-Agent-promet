"""Smoke: ``GET /health`` returns 200 with a minimal expected body.

Smoke tests = "the deployed service is still alive on the main path."
Different from integration tests (testing platform code contracts) and
eval tests (testing agent behavior) — these run AFTER deployment to
catch "the binary booted but nothing routes" / "config drift killed
the readiness probe" class of failures.

Opt-in via ``pytest -m smoke`` or ``RUN_SMOKE=1``. Local runs just hit
the in-process ``TestClient``; production runs would either point at a
deployed URL (via env override) or be invoked by deploy tooling after
the container is up.

This is the first smoke test — when adding more, keep each one short
and assertion-minimal (smoke is "did it boot," not "is the feature
correct"; correctness is integration / eval territory).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

pytestmark = pytest.mark.smoke


def test_health_endpoint_returns_200():
    from fastapi.testclient import TestClient

    from api.app import app

    token = os.environ.get("API_AUTH_TOKEN", "").strip()
    headers = {"Authorization": f"Bearer {token}"} if token else {}

    with TestClient(app) as client:
        # /health bypasses BearerTokenMiddleware (see app.py) so the call
        # works with or without the header. We still attach the header
        # if set so the test matches whatever production runs.
        resp = client.get("/health", headers=headers)

    assert resp.status_code == 200, (
        f"/health returned {resp.status_code}: {resp.text[:300]}"
    )
