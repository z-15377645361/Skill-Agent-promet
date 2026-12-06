from __future__ import annotations

from types import SimpleNamespace

from api import csip
from api.chat.state_resolution import resolve_state_channels


def _block(name: str, input: dict | None = None):
    return SimpleNamespace(name=name, input=input)


def _catalog() -> csip.StageCatalog:
    return csip.build_catalog(
        [
            {
                "id": "s1",
                "label": "Stage 1",
                "gate": {"id": "g1", "label": "Gate 1", "kind": "confirm"},
            }
        ],
        outputs=[],
    )


def _report_state(**kwargs):
    return _block("mcp__platform__report_state", kwargs)


def test_prose_marker_wins_over_valid_tool_use():
    result = resolve_state_channels(
        "done\n[STATE: stage=s1 status=completed user_action=none]",
        [_report_state(stage_id="s1", status="in_progress", user_action="none")],
        _catalog(),
    )

    assert result.source == "prose"
    assert result.state is not None
    assert result.state["status"] == "completed"
    assert result.tool_reason is None
    assert result.parse_reason is None
    assert result.prose_also is True
    assert result.tool_call_count == 1


def test_valid_tool_use_recovers_when_prose_missing():
    result = resolve_state_channels(
        "done without marker",
        [_report_state(stage_id="s1", status="in_progress", user_action="none")],
        _catalog(),
    )

    assert result.source == "tool_use"
    assert result.state is not None
    assert result.state["status"] == "in_progress"
    assert result.tool_reason is None
    assert result.parse_reason is None
    assert result.prose_also is False
    assert result.tool_call_count == 1


def test_malformed_tool_reason_is_preserved_when_prose_wins():
    result = resolve_state_channels(
        "ok\n[STATE: stage=s1 status=in_progress user_action=none]",
        [_report_state(stage_id="s1", status="made_up", user_action="none")],
        _catalog(),
    )

    assert result.source == "prose"
    assert result.state is not None
    assert result.state["status"] == "in_progress"
    assert result.tool_reason == "invalid_status"
    assert result.parse_reason is None


def test_invalid_prose_reason_surfaces_when_tool_cannot_rescue():
    result = resolve_state_channels(
        "bad\n[STATE: stage=s1 status=waiting_for_confirmation user_action=confirm]",
        [],
        _catalog(),
    )

    assert result.source == "none"
    assert result.state is None
    assert result.tool_reason == "no_marker"
    assert result.parse_reason == "gate_status_without_gate_id"
    assert result.prose_also is False


def test_tool_parse_reason_surfaces_when_prose_missing():
    result = resolve_state_channels(
        None,
        [_report_state(stage_id="s1", status="made_up", user_action="none")],
        _catalog(),
    )

    assert result.source == "none"
    assert result.state is None
    assert result.tool_reason == "invalid_status"
    assert result.parse_reason == "invalid_status"
    assert result.tool_call_count == 1
