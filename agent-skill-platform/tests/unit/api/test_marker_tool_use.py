"""Phase 1 tool_use channel — ``parse_state_from_tool_use``.

Covers the new parser path that extracts CSIP state from the model's
``mcp__platform__report_state`` tool_use calls. Mirrors the validation
matrix the prose-marker parser (``parse_state_with_reason``) carries:

- Missing call (no_marker)
- Valid call → state dict
- Multiple calls → last wins (matches "last prose marker wins")
- Malformed status / user_action / missing gate_id
- Mixed with other tool calls → only report_state contributes
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from api import csip
from api.chat.marker import parse_state_from_tool_use

_REPORT_STATE = "mcp__platform__report_state"


def _stage(stage_id: str, gate_kind: str | None = None) -> dict:
    gate = (
        {"id": f"g_{stage_id}", "label": f"Gate {stage_id}", "kind": gate_kind}
        if gate_kind is not None
        else None
    )
    return {"id": stage_id, "label": f"Stage {stage_id}", "gate": gate}


def _block(name: str, input: dict | None = None):
    """Duck-typed ToolUseBlock: parser reads ``.name`` and ``.input`` only."""
    return SimpleNamespace(name=name, input=input)


@pytest.fixture
def catalog_gated() -> csip.StageCatalog:
    stages = [_stage("s1", "confirm"), _stage("s2", "choose")]
    return csip.build_catalog(stages, outputs=[])


@pytest.fixture
def catalog_no_gate() -> csip.StageCatalog:
    stages = [_stage("only_stage", None)]
    return csip.build_catalog(stages, outputs=[])


# ---------------------------------------------------------------------------
# Absence
# ---------------------------------------------------------------------------


def test_empty_block_list_is_no_marker(catalog_no_gate):
    state, reason = parse_state_from_tool_use([], catalog_no_gate)
    assert state is None
    assert reason == "no_marker"


def test_only_other_tool_calls_is_no_marker(catalog_no_gate):
    blocks = [
        _block("Bash", {"command": "ls"}),
        _block("mcp__online__search", {"query": "x"}),
    ]
    state, reason = parse_state_from_tool_use(blocks, catalog_no_gate)
    assert state is None
    assert reason == "no_marker"


def test_blocks_without_name_attr_skipped(catalog_no_gate):
    """Defensive: non-tool blocks (text/thinking) come in same iteration in
    some callers — make sure they're ignored without raising."""
    blocks = [
        SimpleNamespace(text="prose"),  # no .name attribute
        SimpleNamespace(thinking="reasoning"),
    ]
    state, reason = parse_state_from_tool_use(blocks, catalog_no_gate)
    assert state is None
    assert reason == "no_marker"


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


def test_valid_in_progress_call(catalog_no_gate):
    blocks = [
        _block(_REPORT_STATE, {
            "stage_id": "only_stage",
            "status": "in_progress",
            "user_action": "none",
        }),
    ]
    state, reason = parse_state_from_tool_use(blocks, catalog_no_gate)
    assert reason is None
    assert state is not None
    assert state["stage_id"] == "only_stage"
    assert state["status"] == "in_progress"
    assert state["user_action_required"] == "none"
    assert state["gate_id"] is None
    assert state["is_final"] is False


def test_valid_completed_call_sets_is_final(catalog_no_gate):
    blocks = [
        _block(_REPORT_STATE, {
            "stage_id": "only_stage",
            "status": "completed",
            "user_action": "none",
        }),
    ]
    state, _ = parse_state_from_tool_use(blocks, catalog_no_gate)
    assert state is not None
    assert state["is_final"] is True


def test_valid_gate_call_with_id(catalog_gated):
    blocks = [
        _block(_REPORT_STATE, {
            "stage_id": "s1",
            "status": "waiting_for_confirmation",
            "user_action": "confirm",
            "gate_id": "g_s1",
        }),
    ]
    state, reason = parse_state_from_tool_use(blocks, catalog_gated)
    assert reason is None
    assert state is not None
    assert state["gate_id"] == "g_s1"
    assert state["status"] == "waiting_for_confirmation"


def test_explicit_null_gate_id_treated_as_missing(catalog_no_gate):
    """Tool args may send ``gate_id: null`` (JSON null) — same as omitting
    the field. The parser normalises both to ``None``."""
    blocks = [
        _block(_REPORT_STATE, {
            "stage_id": "only_stage",
            "status": "in_progress",
            "user_action": "none",
            "gate_id": None,
        }),
    ]
    state, _ = parse_state_from_tool_use(blocks, catalog_no_gate)
    assert state is not None
    assert state["gate_id"] is None


# ---------------------------------------------------------------------------
# Last-wins semantics
# ---------------------------------------------------------------------------


def test_multiple_report_state_calls_last_wins(catalog_no_gate):
    """Same rule as the prose path: when the model emits more than one,
    the last call is authoritative."""
    blocks = [
        _block(_REPORT_STATE, {
            "stage_id": "only_stage",
            "status": "in_progress",
            "user_action": "none",
        }),
        _block(_REPORT_STATE, {
            "stage_id": "only_stage",
            "status": "completed",
            "user_action": "none",
        }),
    ]
    state, _ = parse_state_from_tool_use(blocks, catalog_no_gate)
    assert state is not None
    assert state["status"] == "completed"
    assert state["is_final"] is True


def test_other_tools_interleaved_dont_disrupt_pick(catalog_no_gate):
    """A KB query / Bash call between two report_state calls doesn't change
    which one is "last"."""
    blocks = [
        _block(_REPORT_STATE, {
            "stage_id": "only_stage",
            "status": "in_progress",
            "user_action": "none",
        }),
        _block("Bash", {"command": "echo hi"}),
        _block(_REPORT_STATE, {
            "stage_id": "only_stage",
            "status": "completed",
            "user_action": "none",
        }),
        _block("mcp__online__search", {"query": "x"}),
    ]
    state, _ = parse_state_from_tool_use(blocks, catalog_no_gate)
    assert state is not None
    assert state["status"] == "completed"


# ---------------------------------------------------------------------------
# Validation failures — surface reason, don't silently fall through
# ---------------------------------------------------------------------------


def test_invalid_status_returns_reason(catalog_no_gate):
    blocks = [
        _block(_REPORT_STATE, {
            "stage_id": "only_stage",
            "status": "made_up_status",
            "user_action": "none",
        }),
    ]
    state, reason = parse_state_from_tool_use(blocks, catalog_no_gate)
    assert state is None
    assert reason == "invalid_status"


def test_invalid_user_action_returns_reason(catalog_no_gate):
    blocks = [
        _block(_REPORT_STATE, {
            "stage_id": "only_stage",
            "status": "in_progress",
            "user_action": "not_a_real_action",
        }),
    ]
    state, reason = parse_state_from_tool_use(blocks, catalog_no_gate)
    assert state is None
    assert reason == "invalid_user_action"


def test_gate_status_without_gate_id_returns_reason(catalog_gated):
    blocks = [
        _block(_REPORT_STATE, {
            "stage_id": "s1",
            "status": "waiting_for_confirmation",
            "user_action": "confirm",
            # gate_id omitted
        }),
    ]
    state, reason = parse_state_from_tool_use(blocks, catalog_gated)
    assert state is None
    assert reason == "gate_status_without_gate_id"


def test_non_dict_input_skipped(catalog_no_gate):
    """Defensive: a malformed block with non-dict input shouldn't crash
    the parser — treat as no_marker so the prose fallback can run."""
    blocks = [
        _block(_REPORT_STATE, input="not a dict"),  # type: ignore[arg-type]
    ]
    state, reason = parse_state_from_tool_use(blocks, catalog_no_gate)
    assert state is None
    assert reason == "no_marker"


# ---------------------------------------------------------------------------
# Catalog validation: stage_id / gate_id must be declared in the manifest
# (guarded — skipped for stageless conversation skills).
# ---------------------------------------------------------------------------


def test_stage_id_not_in_manifest_accepted(catalog_gated):
    """An undeclared stage_id is cosmetic (display label only) — accept the
    turn rather than invalidate it, mirroring the prose path. Holds for any
    status; the terminal-completion subcase is covered separately below."""
    blocks = [
        _block(_REPORT_STATE, {
            "stage_id": "ghost_stage",  # not declared
            "status": "in_progress",
            "user_action": "none",
        }),
    ]
    state, reason = parse_state_from_tool_use(blocks, catalog_gated)
    assert reason is None
    assert state is not None
    assert state["stage_id"] == "ghost_stage"
    assert state["stage_label"] is None


def test_completed_with_undeclared_stage_accepted(catalog_gated):
    """Terminal ``status=completed`` is exempt from stage validation — an
    unknown stage_id on a finished workflow is a cosmetic label, not a control
    defect, so completion must not be downgraded to a hard error."""
    blocks = [
        _block(_REPORT_STATE, {
            "stage_id": "deliver_report",  # hallucinated, not declared
            "status": "completed",
            "user_action": "none",
        }),
    ]
    state, reason = parse_state_from_tool_use(blocks, catalog_gated)
    assert reason is None
    assert state is not None
    assert state["is_final"] is True


def test_gate_id_not_in_manifest_rejected(catalog_gated):
    blocks = [
        _block(_REPORT_STATE, {
            "stage_id": "s1",  # valid stage
            "status": "waiting_for_confirmation",
            "user_action": "confirm",
            "gate_id": "phantom_gate",  # not declared
        }),
    ]
    state, reason = parse_state_from_tool_use(blocks, catalog_gated)
    assert state is None
    assert reason == "invalid_gate_id"


def test_stageless_catalog_skips_stage_validation():
    """Conversation-mode skills declare no stages — any stage_id is accepted
    (the guard only fires when the catalog actually declares stages)."""
    catalog = csip.build_catalog([], outputs=[])
    blocks = [
        _block(_REPORT_STATE, {
            "stage_id": "free_form_stage",
            "status": "in_progress",
            "user_action": "none",
        }),
    ]
    state, reason = parse_state_from_tool_use(blocks, catalog)
    assert reason is None
    assert state is not None
    assert state["stage_id"] == "free_form_stage"
