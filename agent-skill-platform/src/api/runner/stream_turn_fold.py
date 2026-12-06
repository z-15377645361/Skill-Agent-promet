"""State folding helpers for stream turn-end events."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass
class StreamTurnEndState:
    """Accumulated summary from one stream drive and its internal retries."""

    done_flag: bool = False
    duration_ms: int | None = None
    cost_usd: float | None = None
    sdk_returned: str | None = None
    saw_invalid_marker: bool = False

    def apply_primary_turn_end(self, data: dict[str, Any]) -> None:
        """Capture the user-visible turn_end emitted by the initial drain."""
        self.done_flag = bool(data.get("done"))
        self.duration_ms = data.get("duration_ms")
        self.cost_usd = data.get("cost_usd")
        self.sdk_returned = data.get("sdk_session_id")
        self._observe_parse_reason(data)

    def merge_retry_turn_end(
        self, data: dict[str, Any], *, promote_done: bool = False
    ) -> None:
        """Merge a hidden retry's turn_end into the drive summary."""
        if promote_done and data.get("done"):
            self.done_flag = True
        if data.get("duration_ms"):
            self.duration_ms = (self.duration_ms or 0) + int(data["duration_ms"])
        if data.get("cost_usd"):
            self.cost_usd = (self.cost_usd or 0.0) + float(data["cost_usd"])
        self._observe_parse_reason(data)

    def _observe_parse_reason(self, data: dict[str, Any]) -> None:
        parse_reason = data.get("parse_reason")
        if parse_reason not in (None, "no_marker"):
            self.saw_invalid_marker = True
