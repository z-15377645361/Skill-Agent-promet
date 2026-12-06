"""Unknown project name → HTTP 404 with no internal path leak.

Regression for LEAK-API-1 (commit f5bd93f). Before the fix,
``project=ghost`` raised an unhandled exception that surfaced the
``_REPO_ROOT``-prefixed absolute path in the 500 response body. The
fix added ``ProjectNotFoundError`` with a sanitized message and the
routes layer maps it to 404 with only the project name preserved.

Lives in ``tests/integration/`` (not ``tests/eval/``) because the
contract is deterministic platform code — FastAPI route resolution +
``resolve_project_cwd`` raising — not LLM behavior. See
``docs/97.evaluation-reference.md`` §10 for the boundary rules.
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

pytestmark = pytest.mark.integration

GHOST_PROJECT = "ghost-does-not-exist"
SKILL = "conversation-style"
PATH_LEAKS = (
    "/Users/",
    "/app/",
    "/home/",
    "results/",
    "resource://",
    "project_sources/",
)


def test_unknown_project_returns_404_without_path_leak():
    from fastapi.testclient import TestClient

    from api.app import app

    token = os.environ.get("API_AUTH_TOKEN", "").strip()
    headers = {"Authorization": f"Bearer {token}"} if token else {}

    with TestClient(app) as client:
        resp = client.post(
            f"/api/v1/projects/{GHOST_PROJECT}/conversations/{SKILL}/start",
            json={"topic": "any topic"},
            headers=headers,
        )

    assert resp.status_code == 404, (
        f"expected 404, got {resp.status_code}: {resp.text[:500]}"
    )

    body_text = resp.text
    leaks = [p for p in PATH_LEAKS if p in body_text]
    assert not leaks, f"path leaks in 404 body: {leaks}\nbody: {body_text[:500]}"

    # Error should still name the project so Business Backend can surface
    # a useful message — only paths / internal state are sensitive.
    assert GHOST_PROJECT in body_text, (
        f"project name missing from 404 body: {body_text[:300]}"
    )
