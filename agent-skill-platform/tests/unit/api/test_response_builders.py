"""Tests for the dict→Pydantic response builders + the boundary helper that
strips ``cost_usd`` and injects ``total_tokens`` into the response dict.

These two together implement the public-API contract change:
  - ``cost_usd`` MUST NOT leak to integrators (misleading vs real billing
    when upstream is a third-party gateway)
  - ``total_tokens`` MUST appear with the full breakdown (sync + async paths)
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from _request_usage import RequestUsage
from api.routes._responses import to_chat_response, to_skill_response
from api.runner.batch import _attach_request_usage

# ---------------------------------------------------------------------------
# _attach_request_usage — the critical mutation
# ---------------------------------------------------------------------------

def test_attach_pops_cost_usd_and_injects_total_tokens():
    finalized = {
        "session_id": "abc",
        "message": "...",
        "done": False,
        "cost_usd": 0.123,  # internal — must not survive to client
        "duration_ms": 1000,
    }
    acc = RequestUsage(llm_tokens=500, online_search_tokens=200, llm_turns=1)

    _attach_request_usage(finalized, acc, "abc")

    assert "cost_usd" not in finalized, (
        "cost_usd must be stripped before returning to integrators"
    )
    assert finalized["total_tokens"] == {
        "total": 700,
        "llm_tokens": 500,
        "llm_turns": 1,
        "online_search_tokens": 200,
        "online_search_calls": 0,
        "knowledge_qa_tokens": 0,
        "knowledge_qa_calls": 0,
        "summary_tokens": 0,
    }


def test_attach_is_noop_for_cost_usd_when_already_absent():
    """No KeyError when cost_usd was never set (e.g. SDK error path)."""
    finalized = {"session_id": "abc"}
    acc = RequestUsage()
    _attach_request_usage(finalized, acc, "abc")
    assert "cost_usd" not in finalized
    assert finalized["total_tokens"]["total"] == 0


# ---------------------------------------------------------------------------
# Response model builders — schema contract for sync /chat & /start
# ---------------------------------------------------------------------------

_USAGE_DICT = {
    "total": 12345,
    "llm_tokens": 12000,
    "llm_turns": 2,
    "online_search_tokens": 300,
    "online_search_calls": 1,
    "knowledge_qa_tokens": 0,
    "knowledge_qa_calls": 0,
    "summary_tokens": 45,
}


def test_to_skill_response_includes_total_tokens_drops_cost_usd():
    resp = to_skill_response({
        "session_id": "sid-1",
        "message": "ok",
        "skill_loaded": True,
        "done": False,
        "session_state": None,
        "duration_ms": 50,
        # cost_usd may still appear in upstream dict at this layer
        # (callers may pass it accidentally); the builder must IGNORE it.
        "cost_usd": 0.5,
        "total_tokens": _USAGE_DICT,
    })
    dumped = resp.model_dump()
    assert "cost_usd" not in dumped
    assert dumped["total_tokens"]["total"] == 12345
    assert dumped["total_tokens"]["llm_turns"] == 2
    assert dumped["session_id"] == "sid-1"
    assert dumped["skill_loaded"] is True


def test_to_chat_response_includes_total_tokens_drops_cost_usd():
    resp = to_chat_response({
        "session_id": "sid-2",
        "message": "answer",
        "done": True,
        "session_state": None,
        "duration_ms": 80,
        "cost_usd": 0.7,
        "total_tokens": _USAGE_DICT,
    })
    dumped = resp.model_dump()
    assert "cost_usd" not in dumped
    assert dumped["total_tokens"]["total"] == 12345


def test_response_when_total_tokens_missing_emits_null():
    """Cache-only path / error path: no usage recorded. Field must be None
    (FastAPI emits ``"total_tokens": null``), not a default-zero object."""
    resp = to_chat_response({"session_id": "sid-3"})
    dumped = resp.model_dump()
    assert dumped["total_tokens"] is None
