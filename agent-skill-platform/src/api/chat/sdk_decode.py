"""Small SDK message/block decoding helpers.

The SDK's concrete classes are still matched in the consumers so tests can
monkeypatch them, but attribute extraction lives here. That keeps fallback
logic for optional/new SDK fields in one place instead of scattered through the
batch and SSE turn drains.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


def thinking_text(block: Any) -> str:
    """Return thinking text from either old or new SDK block field names."""
    return str(getattr(block, "thinking", None) or getattr(block, "text", "") or "")


def tool_result_text(block: Any) -> str:
    """Return a loggable text representation of a ToolResult-like block."""
    content = getattr(block, "content", None)
    if isinstance(content, list):
        return " ".join((getattr(item, "text", None) or "") for item in content)
    return str(content or "")


def block_input_preview(block: Any, *, limit: int = 240) -> str:
    """Return a bounded ``repr(input)`` for ToolUse-like blocks."""
    raw_input = getattr(block, "input", None)
    return repr(raw_input)[:limit] if raw_input is not None else ""


def result_api_error_status(message: Any) -> Any:
    """Return optional SDK ``api_error_status`` without depending on stubs."""
    return getattr(message, "api_error_status", None)


@dataclass(frozen=True)
class ResultSummary:
    """Stable view of SDK ResultMessage fields used by turn drains."""

    result_text: str
    api_error_status: Any
    is_error: bool
    subtype: Any
    session_id: Any
    duration_ms: Any
    cost_usd: Any
    usage: dict[str, Any] | None
    model_usage: Any
    model_name: str | None
    stop_reason: Any
    num_turns: Any


def result_summary(message: Any) -> ResultSummary:
    """Return a stable summary without exposing callers to SDK field drift."""
    usage = getattr(message, "usage", None)
    usage_dict = usage if isinstance(usage, dict) else None
    model_name = None
    if usage_dict is not None:
        got = usage_dict.get("model")
        if got:
            model_name = str(got)
    return ResultSummary(
        result_text=str(getattr(message, "result", None) or ""),
        api_error_status=result_api_error_status(message),
        is_error=bool(getattr(message, "is_error", False)),
        subtype=getattr(message, "subtype", None),
        session_id=getattr(message, "session_id", None),
        duration_ms=getattr(message, "duration_ms", None),
        cost_usd=getattr(message, "total_cost_usd", None),
        usage=usage_dict,
        model_usage=getattr(message, "model_usage", None),
        model_name=model_name,
        stop_reason=getattr(message, "stop_reason", None),
        num_turns=getattr(message, "num_turns", None),
    )
