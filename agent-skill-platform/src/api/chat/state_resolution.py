"""Resolve CSIP state from the prose-primary and tool_use channels."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Literal

from ..csip import StageCatalog
from .marker import parse_state_from_tool_use, parse_state_with_reason

StateSource = Literal["prose", "tool_use", "none"]

_REPORT_STATE_TOOL_NAME = "mcp__platform__report_state"


@dataclass(frozen=True)
class StateResolution:
    """Final state-channel decision plus audit facts for one drained turn."""

    state: dict | None
    source: StateSource
    parse_reason: str | None
    tool_reason: str | None
    prose_also: bool
    tool_call_count: int


def _count_report_state_calls(tool_use_blocks: Iterable[Any]) -> int:
    return sum(
        1
        for block in tool_use_blocks
        if getattr(block, "name", None) == _REPORT_STATE_TOOL_NAME
    )


def resolve_state_channels(
    text: str | None,
    tool_use_blocks: Iterable[Any],
    catalog: StageCatalog,
) -> StateResolution:
    """Resolve one turn's CSIP state without owning SDK drain or retry.

    The locked architecture is prose-primary: a valid ``[STATE: ...]``
    marker wins over any ``mcp__platform__report_state`` call. The tool
    channel remains useful for fallback and audit, so its parse reason is
    always preserved even when prose wins.
    """
    blocks = list(tool_use_blocks)
    parsed_prose: dict | None = None
    prose_reason: str | None = "no_marker"
    if text is not None:
        parsed_prose, prose_reason = parse_state_with_reason(text, catalog)

    parsed_tool, tool_reason = parse_state_from_tool_use(blocks, catalog)

    if parsed_prose is not None:
        return StateResolution(
            state=parsed_prose,
            source="prose",
            parse_reason=None,
            tool_reason=tool_reason,
            prose_also=True,
            tool_call_count=_count_report_state_calls(blocks),
        )

    if parsed_tool is not None:
        return StateResolution(
            state=parsed_tool,
            source="tool_use",
            parse_reason=None,
            tool_reason=tool_reason,
            prose_also=False,
            tool_call_count=_count_report_state_calls(blocks),
        )

    parse_reason = prose_reason or "no_marker"
    if tool_reason is not None and tool_reason != "no_marker":
        parse_reason = tool_reason

    return StateResolution(
        state=None,
        source="none",
        parse_reason=parse_reason,
        tool_reason=tool_reason,
        prose_also=False,
        tool_call_count=_count_report_state_calls(blocks),
    )
