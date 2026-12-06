"""Marker grammar — pure parser tests."""

import pytest

from api.chat.marker import (
    STATE_MARKER_RE,
    default_state,
    find_last_marker,
    parse_state,
    parse_state_with_reason,
    strip_markers,
)
from api.csip import StageCatalog

# ---------------------------------------------------------------------------
# find_last_marker
# ---------------------------------------------------------------------------

def test_find_last_marker_returns_last_match():
    text = (
        "[STATE: stage=a status=in_progress user_action=none] "
        "later "
        "[STATE: stage=b status=completed user_action=none]"
    )
    match = find_last_marker(text)
    assert match is not None
    assert match.group(1) == "b"
    assert match.group(2) == "completed"


def test_find_last_marker_returns_none_when_absent():
    assert find_last_marker("no marker here") is None


def test_marker_regex_matches_optional_gate():
    match = STATE_MARKER_RE.search(
        "[STATE: stage=s1 status=waiting_for_confirmation user_action=confirm gate=g1]"
    )
    assert match is not None
    assert match.group(4) == "g1"


def test_marker_regex_matches_empty_gate_value():
    """Regression: production leak showed the model emitting ``gate=``
    (empty value) for non-gate statuses. Without ``\\S*`` tolerance the
    marker doesn't match and ``strip_markers`` returns the marker
    verbatim into the user-visible text."""
    text = "[STATE: stage=social_deep_dive status=in_progress user_action=none gate=]"
    match = STATE_MARKER_RE.search(text)
    assert match is not None
    assert match.group(4) == ""
    assert strip_markers(text) == ""


def test_strip_markers_removes_empty_gate_shape():
    text = (
        "前置文本 "
        "[STATE: stage=s1 status=in_progress user_action=none gate=] "
        "后置文本"
    )
    out = strip_markers(text)
    assert "[STATE" not in out
    assert "前置文本" in out and "后置文本" in out


# ---------------------------------------------------------------------------
# strip_markers
# ---------------------------------------------------------------------------

def test_strip_markers_removes_all_occurrences():
    text = (
        "before [STATE: stage=a status=in_progress user_action=none] "
        "middle [STATE: stage=b status=completed user_action=none]"
    )
    assert strip_markers(text) == "before  middle"


def test_strip_markers_no_op_when_no_marker():
    assert strip_markers("plain text") == "plain text"


# ---------------------------------------------------------------------------
# parse_state — happy paths
# ---------------------------------------------------------------------------

def test_parse_state_fills_labels_from_catalog():
    catalog = StageCatalog(
        stage_labels={"s1": "Stage One"},
        gate_labels={"g1": "Confirm"},
    )
    state = parse_state(
        "[STATE: stage=s1 status=waiting_for_confirmation user_action=confirm gate=g1]",
        catalog,
    )
    assert state == {
        "stage_id": "s1",
        "stage_label": "Stage One",
        "gate_id": "g1",
        "gate_label": "Confirm",
        "status": "waiting_for_confirmation",
        "user_action_required": "confirm",
        "blocking_reason": None,
        "summary": None,
        "is_final": False,
    }


def test_parse_state_marks_is_final_on_completed():
    state = parse_state(
        "[STATE: stage=s status=completed user_action=none]",
        StageCatalog(),
    )
    assert state is not None
    assert state["is_final"] is True


def test_parse_state_returns_none_when_marker_missing():
    assert parse_state("plain text", StageCatalog()) is None


# ---------------------------------------------------------------------------
# parse_state — vocabulary / gate validation
# ---------------------------------------------------------------------------

def test_parse_state_rejects_invalid_status():
    state = parse_state(
        "[STATE: stage=s status=bogus user_action=none]",
        StageCatalog(),
    )
    assert state is None


def test_parse_state_rejects_invalid_user_action():
    state = parse_state(
        "[STATE: stage=s status=in_progress user_action=teleport]",
        StageCatalog(),
    )
    assert state is None


@pytest.mark.parametrize("status", ["waiting_for_confirmation", "waiting_for_choice"])
def test_parse_state_rejects_gate_status_without_id(status):
    state = parse_state(
        f"[STATE: stage=s status={status} user_action=confirm]",
        StageCatalog(),
    )
    assert state is None


def test_parse_state_accepts_non_gate_status_without_gate_id():
    state = parse_state(
        "[STATE: stage=s status=waiting_for_input user_action=provide_info]",
        StageCatalog(),
    )
    assert state is not None
    assert state["gate_id"] is None


def test_parse_state_normalises_empty_gate_to_none():
    """``gate=`` (empty value) and the omitted-gate form must produce the
    same dict — downstream code (UI / completion check) should never
    have to differentiate ``""`` from ``None``."""
    state = parse_state(
        "[STATE: stage=s status=in_progress user_action=none gate=]",
        StageCatalog(),
    )
    assert state is not None
    assert state["gate_id"] is None
    assert state["status"] == "in_progress"


def test_parse_state_rejects_gate_status_with_empty_gate_value():
    """``waiting_for_*`` still requires a gate identifier — empty value
    is no different from omitted, both fail validation."""
    state = parse_state(
        "[STATE: stage=s status=waiting_for_confirmation user_action=confirm gate=]",
        StageCatalog(),
    )
    assert state is None


# ---------------------------------------------------------------------------
# default_state
# ---------------------------------------------------------------------------

def test_default_state_is_unstructured_no_op():
    state = default_state()
    assert state["status"] == "unstructured"
    assert state["user_action_required"] == "none"
    assert state["is_final"] is False
    assert state["stage_id"] is None
    assert state["gate_id"] is None


# ---------------------------------------------------------------------------
# parse_state_with_reason — distinguishes "no marker" from "malformed"
#
# Streaming producer uses the reason to escalate malformed markers to a
# hard ``csip_invalid_marker`` error event; a thin wrapper preserves the
# old ``parse_state`` API for the batch path. These tests pin the reason
# vocabulary so a future refactor can't silently collapse the categories
# back together.
# ---------------------------------------------------------------------------


def test_parse_state_with_reason_returns_none_reason_on_success():
    state, reason = parse_state_with_reason(
        "[STATE: stage=s status=in_progress user_action=none]",
        StageCatalog(),
    )
    assert state is not None
    assert reason is None


def test_parse_state_with_reason_reports_no_marker():
    state, reason = parse_state_with_reason("plain text", StageCatalog())
    assert state is None
    assert reason == "no_marker"


def test_parse_state_with_reason_reports_invalid_status():
    state, reason = parse_state_with_reason(
        "[STATE: stage=s status=bogus_status user_action=none]",
        StageCatalog(),
    )
    assert state is None
    assert reason == "invalid_status"


def test_parse_state_with_reason_reports_invalid_user_action():
    state, reason = parse_state_with_reason(
        "[STATE: stage=s status=in_progress user_action=bogus_action]",
        StageCatalog(),
    )
    assert state is None
    assert reason == "invalid_user_action"


@pytest.mark.parametrize("status", ["waiting_for_confirmation", "waiting_for_choice"])
def test_parse_state_with_reason_reports_gate_status_without_id(status):
    """The malformed-gate pattern observed in 2026-05-23 final_report
    turn: ``status=waiting_for_*`` with no ``gate=`` field. Was silently
    falling into ``no_marker`` before — now distinguishable so the
    producer escalates to ``csip_invalid_marker``."""
    state, reason = parse_state_with_reason(
        f"[STATE: stage=s status={status} user_action=confirm]",
        StageCatalog(),
    )
    assert state is None
    assert reason == "gate_status_without_gate_id"


def test_parse_state_with_reason_reports_gate_status_with_empty_gate():
    state, reason = parse_state_with_reason(
        "[STATE: stage=s status=waiting_for_confirmation user_action=confirm gate=]",
        StageCatalog(),
    )
    assert state is None
    assert reason == "gate_status_without_gate_id"


def test_parse_state_remains_thin_wrapper():
    """The legacy ``parse_state`` API still returns just the state — the
    batch path depends on the None-or-dict contract."""
    assert parse_state("plain text", StageCatalog()) is None
    state = parse_state(
        "[STATE: stage=s status=in_progress user_action=none]",
        StageCatalog(),
    )
    assert state is not None
    assert state["status"] == "in_progress"


def test_parse_state_with_reason_accepts_undeclared_stage_with_warning(caplog):
    """An undeclared stage_id is a cosmetic mismatch, NOT a malformed marker:
    stage_id is a display label (resolves to None), no control field depends on
    it. Accept the turn + emit telemetry so a model that hallucinates a stage
    name never strands the user behind a hard csip_invalid_marker. Holds for
    any status — not just the terminal completion turn."""
    catalog = StageCatalog(stage_labels={"s1": "S1"})
    with caplog.at_level("WARNING"):
        state, reason = parse_state_with_reason(
            "[STATE: stage=ghost status=in_progress user_action=none]", catalog
        )
    assert reason is None
    assert state is not None
    assert state["stage_id"] == "ghost"
    assert state["stage_label"] is None  # unknown stage → label resolves to None
    assert any("unknown stage_id=ghost" in r.message for r in caplog.records)


def test_parse_state_with_reason_rejects_undeclared_gate():
    """A gate IS a control field — the client routes approve/reject against it,
    so an undeclared gate is genuinely broken and stays invalidating."""
    catalog = StageCatalog(stage_labels={"s1": "S1"}, gate_labels={"g1": "G1"})
    state, reason = parse_state_with_reason(
        "[STATE: stage=s1 status=waiting_for_confirmation user_action=confirm gate=phantom]",
        catalog,
    )
    assert state is None
    assert reason == "invalid_gate_id"


def test_parse_state_with_reason_accepts_completed_with_undeclared_stage():
    """The motivating production case: a finished workflow whose final turn
    hallucinates a semantic stage name must still complete (observed 2026-06-24:
    ``stage=deliver_report status=completed`` on single-site-positioning)."""
    catalog = StageCatalog(stage_labels={"step7_decks": "Step 7"})
    state, reason = parse_state_with_reason(
        "[STATE: stage=deliver_report status=completed user_action=none]", catalog
    )
    assert reason is None
    assert state is not None
    assert state["is_final"] is True
    assert state["stage_label"] is None
