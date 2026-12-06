"""Per-stage execution counters: STAGE_EXECUTION_PATTERN emission.

The module's job is observation: count Agent / WebFetch / KB tool calls per
stage and emit one audit row on stage transition or session stop. Tests pin
the contract that matters for behavior-drift dashboards.
"""

import logging

import pytest

from _logging import session_context
from security import execution_pattern


@pytest.fixture
def audit_caplog(caplog):
    """``caplog`` for the isolated audit logger (mirrors test_security_audit)."""
    audit_logger = logging.getLogger("audit")
    audit_logger.addHandler(caplog.handler)
    audit_logger.setLevel(logging.DEBUG)
    yield caplog
    audit_logger.removeHandler(caplog.handler)


@pytest.fixture(autouse=True)
def _reset_counters():
    """Module-global counter dict; reset between tests."""
    execution_pattern._session_counters.clear()
    execution_pattern._current_stage_id.set(None)
    yield
    execution_pattern._session_counters.clear()
    execution_pattern._current_stage_id.set(None)


@pytest.mark.asyncio
async def test_hook_skips_untracked_tools(audit_caplog):
    with session_context("sid-1"):
        execution_pattern.observe_stage("sid-1", "stage_x")
        result = await execution_pattern.hook_track_execution(
            {"tool_name": "Read"}, "id-1", None,
        )
    assert result == {"async_": True}
    assert "sid-1" not in execution_pattern._session_counters
    assert not any("STAGE_EXECUTION_PATTERN" in r.message for r in audit_caplog.records)


@pytest.mark.asyncio
async def test_hook_increments_agent_spawn(audit_caplog):
    with session_context("sid-2"):
        execution_pattern.observe_stage("sid-2", "web_hypothesis_research")
        await execution_pattern.hook_track_execution({"tool_name": "Agent"}, "id-1", None)
        await execution_pattern.hook_track_execution({"tool_name": "Agent"}, "id-2", None)
        await execution_pattern.hook_track_execution({"tool_name": "WebFetch"}, "id-3", None)
    counters = execution_pattern._session_counters["sid-2"]["web_hypothesis_research"]
    assert counters == {"agent_spawn": 2, "web_fetch": 1}
    # No emit yet — same stage.
    assert not any("STAGE_EXECUTION_PATTERN" in r.message for r in audit_caplog.records)


@pytest.mark.asyncio
async def test_hook_classifies_kb_tool_by_prefix(audit_caplog):
    with session_context("sid-3"):
        execution_pattern.observe_stage("sid-3", "knowledge_query")
        await execution_pattern.hook_track_execution(
            {"tool_name": "mcp__knowledge_qa__ask"}, "id-1", None,
        )
        await execution_pattern.hook_track_execution(
            {"tool_name": "mcp__knowledge_qa__list_databases"}, "id-2", None,
        )
    assert execution_pattern._session_counters["sid-3"]["knowledge_query"] == {"kb_ask": 2}


@pytest.mark.asyncio
async def test_observe_stage_transition_emits_pattern(audit_caplog):
    with session_context("sid-4"):
        execution_pattern.observe_stage("sid-4", "web_hypothesis_research")
        await execution_pattern.hook_track_execution({"tool_name": "WebFetch"}, "id-1", None)
        await execution_pattern.hook_track_execution({"tool_name": "Agent"}, "id-2", None)
        # Transition to next stage — should emit row for prior stage.
        execution_pattern.observe_stage("sid-4", "knowledge_query")
    rows = [r.message for r in audit_caplog.records if "STAGE_EXECUTION_PATTERN" in r.message]
    assert len(rows) == 1
    assert "session=sid-4" in rows[0]
    assert "stage=web_hypothesis_research" in rows[0]
    assert "agent_spawn=1" in rows[0]
    assert "web_fetch=1" in rows[0]
    # Counter bucket for the prior stage is freed.
    assert "web_hypothesis_research" not in execution_pattern._session_counters.get("sid-4", {})


def test_observe_stage_same_stage_no_emit(audit_caplog):
    with session_context("sid-5"):
        execution_pattern.observe_stage("sid-5", "stage_a")
        execution_pattern.observe_stage("sid-5", "stage_a")
    assert not any("STAGE_EXECUTION_PATTERN" in r.message for r in audit_caplog.records)


def test_observe_stage_anonymous_session_noop(audit_caplog):
    # Empty / placeholder session_id must not emit (matches "-" default).
    execution_pattern.observe_stage("-", "stage_x")
    execution_pattern.observe_stage("", "stage_x")
    assert not any("STAGE_EXECUTION_PATTERN" in r.message for r in audit_caplog.records)


def test_observe_stage_no_stage_id_noop(audit_caplog):
    with session_context("sid-6"):
        execution_pattern.observe_stage("sid-6", None)
    assert not any("STAGE_EXECUTION_PATTERN" in r.message for r in audit_caplog.records)


@pytest.mark.asyncio
async def test_finalize_session_flushes_pending(audit_caplog):
    with session_context("sid-7"):
        execution_pattern.observe_stage("sid-7", "social_deep_dive")
        await execution_pattern.hook_track_execution({"tool_name": "Agent"}, "id-1", None)
        await execution_pattern.hook_track_execution({"tool_name": "Agent"}, "id-2", None)
        await execution_pattern.hook_track_execution({"tool_name": "Agent"}, "id-3", None)
    # Session ends without transitioning to a new stage — finalize must emit.
    execution_pattern.finalize_session_execution("sid-7")
    rows = [r.message for r in audit_caplog.records if "STAGE_EXECUTION_PATTERN" in r.message]
    assert len(rows) == 1
    assert "stage=social_deep_dive" in rows[0]
    assert "agent_spawn=3" in rows[0]
    # Counter map cleared.
    assert "sid-7" not in execution_pattern._session_counters


def test_finalize_session_empty_no_emit(audit_caplog):
    execution_pattern.finalize_session_execution("sid-unused")
    assert not any("STAGE_EXECUTION_PATTERN" in r.message for r in audit_caplog.records)


@pytest.mark.asyncio
async def test_hook_with_no_observed_stage_noop(audit_caplog):
    """Tool call before any [STATE:...] marker has been parsed — shouldn't crash."""
    with session_context("sid-8"):
        result = await execution_pattern.hook_track_execution(
            {"tool_name": "Agent"}, "id-1", None,
        )
    assert result == {"async_": True}
    assert "sid-8" not in execution_pattern._session_counters
