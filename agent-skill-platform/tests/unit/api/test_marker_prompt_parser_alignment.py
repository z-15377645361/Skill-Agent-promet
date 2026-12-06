"""Marker prompt ↔ parser alignment guard.

``csip._format_marker_quick_reference`` emits the ``[STATE: ...]`` template
lines that the system prompt shows the LLM at session start: per-gate
templates ("when you reach gate X emit this exact marker"), the completion
template ("after the last gate emit this"), and the per-turn full-output
example ("your prose + blank line + this marker"). Every concrete marker in
those templates is what we tell the model to literally copy.

``chat.marker.parse_state`` is what consumes the LLM's actual emission.

These two MUST agree. If the prompt's example marker is not parseable, the
model copies an unparseable shape and the workflow stalls in the ambiguous /
invalid_marker terminal_reason path — observed marker miss rate would spike
without anyone noticing until production stalls. The drift class this test
catches:

- ``GATE_KIND_TO_MARKER`` mapping changes on one side without the other
- New gate kind added to ``GATE_KINDS`` but not wired into the parser's
  ``ALLOWED_STATUSES`` / ``ALLOWED_USER_ACTIONS``
- Marker regex tightened in ``STATE_MARKER_RE`` without updating templates
- Whitespace / field ordering tweaked in ``_TURN_EXAMPLE_HEADER`` or
  ``_GATE_REFERENCE_HEADER`` such that the regex no longer matches

The placeholder shapes (``stage=<stage_id> ...``) at the top of the
reference header are descriptive syntax not meant to be parsed — the
``_concrete_markers`` helper filters them so the round-trip assertions
only run on copy-this markers.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from api import csip
from api.chat.marker import STATE_MARKER_RE, parse_state


def _build_stage(stage_id: str, gate_kind: str | None) -> dict:
    """Build one normalised stage dict matching ``parse_skill_stages`` output."""
    gate = (
        {"id": f"g_{stage_id}", "label": f"Gate {stage_id}", "kind": gate_kind}
        if gate_kind is not None
        else None
    )
    return {"id": stage_id, "label": f"Stage {stage_id}", "gate": gate}


def _concrete_markers(prompt_text: str) -> list[str]:
    """Return the marker strings that are meant to be copied verbatim
    (i.e. all literal placeholder-free occurrences in the prompt).

    The two ``stage=<stage_id> ...`` syntax-illustration lines at the top
    of the reference header are filtered out — they're meant to show the
    shape of the marker, not be parseable.
    """
    return [
        m.group(0)
        for m in STATE_MARKER_RE.finditer(prompt_text)
        if not m.group(1).startswith("<")
    ]


def _iter_parsed(
    prompt_text: str, catalog: csip.StageCatalog,
) -> Iterator[tuple[str, dict]]:
    """Yield ``(marker_str, parsed_state)`` for every concrete marker in
    the prompt. Fails the test if any concrete marker fails parsing."""
    for raw in _concrete_markers(prompt_text):
        state = parse_state(raw, catalog)
        assert state is not None, (
            f"concrete marker in prompt failed to parse: {raw!r} — this means "
            f"the prompt template ↔ parser regex/vocabulary alignment has "
            f"drifted; see test docstring for which side likely changed"
        )
        yield raw, state


# ---------------------------------------------------------------------------
# Per-gate-kind round trip — the core contract.
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("kind", sorted(csip.GATE_KINDS))
def test_per_gate_template_round_trips_to_expected_status(kind: str) -> None:
    """For each gate kind, the per-gate template line in the prompt must
    parse to the (status, user_action) pair declared in
    ``GATE_KIND_TO_MARKER`` — proves the model copying the template will
    produce a marker the parser accepts as that kind's expected shape."""
    stages = [_build_stage("s1", gate_kind=kind)]
    catalog = csip.build_catalog(stages)
    prompt = csip._format_marker_quick_reference(stages)

    expected_status, expected_user_action = csip.GATE_KIND_TO_MARKER[kind]
    gate_states = [
        state for _raw, state in _iter_parsed(prompt, catalog)
        if state["gate_id"] == "g_s1"
    ]
    assert gate_states, "no gate-bearing concrete marker found in prompt"
    for state in gate_states:
        assert state["status"] == expected_status
        assert state["user_action_required"] == expected_user_action
        assert state["stage_id"] == "s1"
        assert state["is_final"] is False


# ---------------------------------------------------------------------------
# Multi-gate mixed kinds — each gate's reference line must parse independently.
# ---------------------------------------------------------------------------

def test_each_declared_gate_emits_a_parseable_line() -> None:
    """A skill with one gate of each kind: each gate's reference line in
    ``_GATE_REFERENCE_HEADER`` must parse to that kind's expected shape.
    Catches drift that only manifests when multiple kinds are declared
    side by side (e.g. accidental shared template)."""
    stages = [
        _build_stage("collect",  gate_kind="confirm"),
        _build_stage("analyze",  gate_kind="choose"),
        _build_stage("finalize", gate_kind="provide_info"),
    ]
    catalog = csip.build_catalog(stages)
    prompt = csip._format_marker_quick_reference(stages)

    by_gate: dict[str, dict] = {}
    for _raw, state in _iter_parsed(prompt, catalog):
        if state["gate_id"] is not None:
            by_gate.setdefault(state["gate_id"], state)

    assert set(by_gate) == {"g_collect", "g_analyze", "g_finalize"}, (
        f"missing per-gate marker(s); got gate_ids={set(by_gate)}"
    )
    assert by_gate["g_collect"]["status"]  == "waiting_for_confirmation"
    assert by_gate["g_collect"]["user_action_required"] == "confirm"
    assert by_gate["g_analyze"]["status"]  == "waiting_for_choice"
    assert by_gate["g_analyze"]["user_action_required"] == "choose"
    assert by_gate["g_finalize"]["status"] == "waiting_for_input"
    assert by_gate["g_finalize"]["user_action_required"] == "provide_info"


# ---------------------------------------------------------------------------
# Completion marker — auto-generated when last gate is passed.
# ---------------------------------------------------------------------------

def test_completion_template_parses_as_final() -> None:
    """The ``_COMPLETION_REFERENCE`` line tells the LLM how to mark the
    workflow done. Parser must read it as terminal (``is_final=True``)."""
    stages = [
        _build_stage("s1", gate_kind="confirm"),
        _build_stage("s2", gate_kind="confirm"),
    ]
    catalog = csip.build_catalog(stages)
    prompt = csip._format_marker_quick_reference(stages)

    completion_states = [
        state for _raw, state in _iter_parsed(prompt, catalog)
        if state["status"] == "completed"
    ]
    assert len(completion_states) >= 1, (
        "no `status=completed` marker in prompt — the completion "
        "reference may have been dropped from _format_marker_quick_reference"
    )
    for state in completion_states:
        assert state["is_final"] is True
        assert state["user_action_required"] == "none"
        assert state["gate_id"] is None
        # Completion is anchored to the LAST stage with a gate — for this
        # input that's s2 (both stages have gates).
        assert state["stage_id"] == "s2"


# ---------------------------------------------------------------------------
# No-gate skill — single-shot workflows (e.g. pptx-generator).
# ---------------------------------------------------------------------------

def test_no_gate_example_marker_parses_as_in_progress() -> None:
    """A skill with no declared gates falls into the ``_NO_GATES_NOTE``
    branch and emits an ``in_progress`` example marker. The model copies
    that exact shape between turns until it emits ``completed``."""
    stages = [_build_stage("only_stage", gate_kind=None)]
    catalog = csip.build_catalog(stages)
    prompt = csip._format_marker_quick_reference(stages)

    parsed = list(_iter_parsed(prompt, catalog))
    assert parsed, "no concrete marker found in no-gate prompt"
    for _raw, state in parsed:
        assert state["status"] == "in_progress"
        assert state["user_action_required"] == "none"
        assert state["gate_id"] is None
        assert state["stage_id"] == "only_stage"


# ---------------------------------------------------------------------------
# Meta: prove our placeholder filter is doing real work.
# ---------------------------------------------------------------------------

def test_placeholder_templates_are_present_but_not_parseable() -> None:
    """The reference header's ``stage=<stage_id> ...`` syntax-illustration
    lines are intentionally not parseable — the test helper filters them
    out. If they ever became parseable (e.g. someone replaced ``<status>``
    with a real status literal), our per-kind tests would silently widen
    and stop catching genuine drift. Pin the dual behaviour explicitly."""
    stages = [_build_stage("s1", gate_kind="confirm")]
    catalog = csip.build_catalog(stages)
    prompt = csip._format_marker_quick_reference(stages)

    all_matches = [m.group(0) for m in STATE_MARKER_RE.finditer(prompt)]
    placeholders = [m for m in all_matches if "<stage_id>" in m]
    assert len(placeholders) == 2, (
        f"expected exactly 2 syntax-illustration markers (no-gate + "
        f"gate-bearing shape); got {len(placeholders)}: {placeholders}"
    )
    for raw in placeholders:
        assert parse_state(raw, catalog) is None, (
            f"placeholder template parsed unexpectedly: {raw!r} — see test "
            "docstring; the syntax-illustration block must use literal "
            "<stage_id>/<status>/<user_action> so the parser rejects it"
        )
