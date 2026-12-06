"""Output-gate decisions for stream state events."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .output_contract import (
    demote_gate_state_if_stage_outputs_missing,
    demote_terminal_state_if_outputs_missing,
)


@dataclass(frozen=True)
class StateGateDecision:
    data: dict[str, Any]
    publish: bool
    outputs_gate_blocked: bool = False
    pending_terminal_issues: list[tuple[str, str]] | None = None
    pending_terminal_state: dict[str, Any] | None = None
    pending_demoted_state: dict[str, Any] | None = None
    stage_gate_issues: list[tuple[str, str]] | None = None


def gate_initial_state_event(
    data: dict[str, Any],
    workspace: str | Path | None,
    outputs: Iterable[Any] | None,
    *,
    terminal_stage: str | None = None,
) -> StateGateDecision:
    """Apply stream output gates to an initial drain's state event.

    Terminal missing-output states are deferred so the stream drive can try one
    corrective outputs retry before publishing a blocked state. Intermediate
    stage-gate misses are demoted immediately because the gate already hands
    control back to the user.
    """
    term_gated, term_issues = demote_terminal_state_if_outputs_missing(
        dict(data), workspace, outputs, terminal_stage=terminal_stage
    )
    if term_issues and term_gated is not None:
        return StateGateDecision(
            data=term_gated,
            publish=False,
            pending_terminal_issues=term_issues,
            pending_terminal_state=dict(data),
            pending_demoted_state=term_gated,
        )

    gated, gate_issues = demote_gate_state_if_stage_outputs_missing(
        dict(data), workspace, outputs
    )
    if gate_issues and gated is not None:
        return StateGateDecision(
            data=gated,
            publish=True,
            outputs_gate_blocked=True,
            stage_gate_issues=gate_issues,
        )

    return StateGateDecision(data=data, publish=True)


def gate_retry_terminal_state_event(
    data: dict[str, Any],
    workspace: str | Path | None,
    outputs: Iterable[Any] | None,
    *,
    terminal_stage: str | None = None,
) -> StateGateDecision:
    """Apply terminal output gate to an internal CSIP-marker retry state event."""
    gated, issues = demote_terminal_state_if_outputs_missing(
        dict(data), workspace, outputs, terminal_stage=terminal_stage
    )
    if issues and gated is not None:
        return StateGateDecision(
            data=gated,
            publish=True,
            outputs_gate_blocked=True,
            pending_terminal_issues=issues,
            pending_terminal_state=dict(data),
            pending_demoted_state=gated,
        )
    return StateGateDecision(data=data, publish=True)
