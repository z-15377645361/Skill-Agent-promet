"""SSE event line encoding.

One source of truth for the event/id/data wire format so route handlers
don't accidentally produce malformed SSE (which is silent — browsers drop
malformed events without errors).
"""

from __future__ import annotations

import json
from typing import Any


def encode_event(*, event: str, id: str, data: dict[str, Any]) -> str:
    """Encode one SSE event. Always ends with the required blank line."""
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event}\nid: {id}\ndata: {payload}\n\n"
