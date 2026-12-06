"""Terminal-reason classifier for stream turns.

Extracted from ``stream.py`` as part of the P2.1 split: the classification
is a pure function over ``(session_state, saw_invalid_marker)`` with no
SDK / channel coupling, so it lives alone here to keep ``stream.py``
focused on orchestration.

After ``_drive_stream_turn`` resolves a turn (incl. one CSIP retry), it
tags the turn with one of these reasons. Clients use this to decide what
UI to render at the end of the SSE stream:

- ``workflow_complete``  marker said ``status=completed`` + ``is_final=True``
- ``awaiting_gate``      marker carries ``gate_id`` → user must approve the gate
- ``awaiting_user``      marker says ``user_action_required != "none"`` → ask user
- ``auto_continuing``    marker ``status=in_progress`` + no gate + no user_action
                         → backend will spawn the next turn automatically
- ``invalid_marker``     model emitted a recognisable-but-malformed marker AND
                         the retry also failed. The producer additionally
                         publishes ``event:error code=csip_invalid_marker``
                         so clients can short-circuit instead of waiting on
                         a ``done`` they cannot interpret.
- ``ambiguous``          no marker after retry — model never tried. Distinct
                         from ``invalid_marker``: the model wasn't confused
                         about the shape, it just didn't emit one (e.g.
                         mid-thinking timeout / refusal).

Distinction matters because ``invalid_marker`` typically indicates a
protocol-fidelity regression (model forgot ``gate=`` field on
``waiting_for_*`` states — observed pattern in 2026-05-23 final_report
turn), whereas ``ambiguous`` is a transient model-state issue that
usually self-corrects on the next user turn.
"""

from __future__ import annotations

from . import output_contract

demote_gate_state_if_stage_outputs_missing = (
    output_contract.demote_gate_state_if_stage_outputs_missing
)
demote_terminal_state_if_outputs_missing = (
    output_contract.demote_terminal_state_if_outputs_missing
)


def classify_terminal_reason(
    state: dict | None,
    saw_invalid_marker: bool,
) -> str:
    if state is None or state.get("status") == "unstructured":
        return "invalid_marker" if saw_invalid_marker else "ambiguous"
    if state.get("is_final"):
        return "workflow_complete"
    if state.get("gate_id"):
        return "awaiting_gate"
    user_action = state.get("user_action_required")
    if user_action not in (None, "none"):
        return "awaiting_user"
    if state.get("status") == "in_progress":
        return "auto_continuing"
    return "ambiguous"
