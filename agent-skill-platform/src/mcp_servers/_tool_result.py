"""Shared MCP tool-result envelope for platform MCP tools.

Platform MCP tools return the same text-content envelope. Building it in one
place keeps the result shape from drifting between tools (a missing
``is_error`` or a malformed ``content`` list would silently break the contract).
"""

from __future__ import annotations

import json
from typing import Any


def text_result(text: str, *, is_error: bool = False) -> dict[str, Any]:
    """MCP tool result with one text content block."""
    out: dict[str, Any] = {"content": [{"type": "text", "text": text}]}
    if is_error:
        out["is_error"] = True
    return out


def error_result(text: str) -> dict[str, Any]:
    """MCP tool error result with one text content block."""
    return text_result(text, is_error=True)


def json_result(payload: Any, *, is_error: bool = False) -> dict[str, Any]:
    """MCP tool result containing pretty UTF-8 JSON as text."""
    return text_result(
        json.dumps(payload, ensure_ascii=False, indent=2),
        is_error=is_error,
    )


def token_result(token: str, detail: str, *, is_error: bool = False) -> dict[str, Any]:
    """MCP tool result: ``"{token} {detail}"`` text, optionally flagged is_error."""
    return text_result(f"{token} {detail}", is_error=is_error)
