"""Pydantic model contracts."""

import pytest
from pydantic import ValidationError

from api.models import (
    _TOPIC_MAX_CHARS_ABS,
    AsyncContinueRequest,
    AsyncStartRequest,
    ChatRequest,
    SessionState,
    SkillRunRequest,
    SkillRunResponse,
)


def test_skill_run_request_rejects_oversize_topic():
    # The model cap is the ABSOLUTE backstop (per-project effective limits are
    # enforced at the route layer); only > this raises at the model.
    with pytest.raises(ValidationError):
        SkillRunRequest(topic="x" * (_TOPIC_MAX_CHARS_ABS + 1))


def test_skill_run_request_accepts_up_to_absolute_cap():
    # Below the model cap is accepted here; the 4000-default per-project limit
    # is a route-layer concern (see test_main + test_per_project_overrides).
    req = SkillRunRequest(topic="x" * (_TOPIC_MAX_CHARS_ABS - 1))
    assert len(req.topic) == _TOPIC_MAX_CHARS_ABS - 1


def test_chat_request_rejects_oversize_feedback():
    with pytest.raises(ValidationError):
        ChatRequest(feedback="x" * 4001)


def test_async_start_request_minimal():
    req = AsyncStartRequest(topic="hello")
    assert req.topic == "hello"


# ---------------------------------------------------------------------------
# Empty / whitespace topic & feedback rejection (LEAK-API-2, 2026-05-17 §5)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("model_cls,field", [
    (SkillRunRequest, "topic"),
    (AsyncStartRequest, "topic"),
    (ChatRequest, "feedback"),
    (AsyncContinueRequest, "feedback"),
])
@pytest.mark.parametrize("bad_value", ["", "   ", "\t\n", " \r\n "])
def test_request_rejects_empty_or_whitespace(model_cls, field, bad_value):
    """Empty / whitespace-only inputs would otherwise burn an LLM call on
    a meaningless prompt. min_length=1 + strip-validator guard against
    both ``""`` (length 0) and ``"   "`` (length > 0 but blank)."""
    with pytest.raises(ValidationError):
        model_cls(**{field: bad_value})


@pytest.mark.parametrize("model_cls,field", [
    (SkillRunRequest, "topic"),
    (ChatRequest, "feedback"),
])
def test_request_preserves_leading_trailing_whitespace_when_nonblank(model_cls, field):
    """Strip is only for the blank check; the stored value keeps the user's
    original (un-stripped) text so downstream rendering sees what they typed."""
    req = model_cls(**{field: "  research X  "})
    assert getattr(req, field) == "  research X  "


def test_session_state_defaults_to_unstructured():
    state = SessionState()
    assert state.status == "unstructured"
    assert state.user_action_required == "none"
    assert state.is_final is False


def test_skill_run_response_excludes_protocol_compliance():
    """TD-002: protocol_compliance must NOT be part of the API contract."""
    schema = SkillRunResponse.model_json_schema()
    assert "protocol_compliance" not in schema["properties"]
    assert "response" not in schema["properties"]  # TD-010


def test_skill_run_response_minimal():
    resp = SkillRunResponse(session_id="abcd1234")
    assert resp.message == ""
    assert resp.done is False
    assert resp.session_state.status == "unstructured"
    assert resp.resources == []
