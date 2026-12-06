"""Blank / whitespace-only topic / feedback → HTTP 422.

Regression for LEAK-API-2 (commit f5bd93f). The fix added
``min_length=1`` + ``_reject_blank`` field_validator on the four
request models so empty / whitespace-only inputs get a 422 from
Pydantic instead of advancing into LLM territory and burning tokens
on an empty request.

Lives in ``tests/integration/`` because the contract is Pydantic
validation — deterministic, no LLM variance, no transcript value.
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

PROJECT = "agent-skill-demo"
SKILL = "conversation-style"
BLANK_VARIANTS = ("", "   ", "\n\t")
PATH_LEAKS = ("/Users/", "/app/", "results/", "resource://")
SYNTHETIC_SID = "00000000-0000-0000-0000-000000000000"


@pytest.fixture(scope="module")
def client_headers():
    from fastapi.testclient import TestClient

    from api.app import app

    token = os.environ.get("API_AUTH_TOKEN", "").strip()
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    with TestClient(app) as client:
        yield client, headers


@pytest.mark.parametrize("topic", BLANK_VARIANTS)
def test_blank_topic_rejected_with_422(client_headers, topic):
    client, headers = client_headers
    resp = client.post(
        f"/api/v1/projects/{PROJECT}/conversations/{SKILL}/start",
        json={"topic": topic},
        headers=headers,
    )
    assert resp.status_code == 422, (
        f"topic={topic!r}: expected 422, got {resp.status_code}: {resp.text[:300]}"
    )
    leaks = [p for p in PATH_LEAKS if p in resp.text]
    assert not leaks, f"topic={topic!r}: path leaks {leaks} in 422 body"


@pytest.mark.parametrize("feedback", BLANK_VARIANTS)
def test_blank_feedback_rejected_with_422(client_headers, feedback):
    """Use a synthetic session_id — the endpoint must reject the blank
    feedback BEFORE looking up the session (Pydantic runs first)."""
    client, headers = client_headers
    resp = client.post(
        f"/api/v1/sessions/{SYNTHETIC_SID}/chat",
        json={"feedback": feedback},
        headers=headers,
    )
    assert resp.status_code == 422, (
        f"feedback={feedback!r}: expected 422, got {resp.status_code}: "
        f"{resp.text[:300]}"
    )
    leaks = [p for p in PATH_LEAKS if p in resp.text]
    assert not leaks, f"feedback={feedback!r}: path leaks {leaks} in 422 body"
