"""Best-effort SDK context usage probe for batch turns."""

from __future__ import annotations

import asyncio
import os
from typing import Any

from claude_agent_sdk import ClaudeSDKClient

_CONTEXT_USAGE_PROBE_ENABLED = os.environ.get(
    "CONTEXT_USAGE_PROBE", "1"
).strip().lower() not in ("0", "false", "no", "")
_CONTEXT_USAGE_PROBE_TIMEOUT = float(
    os.environ.get("CONTEXT_USAGE_PROBE_TIMEOUT_SECONDS", "1.5")
)


async def log_context_usage(client: ClaudeSDKClient, logger: Any) -> None:
    """Probe ``client.get_context_usage()`` and emit one log line; never raises."""
    if not _CONTEXT_USAGE_PROBE_ENABLED:
        return
    try:
        usage = await asyncio.wait_for(
            client.get_context_usage(),
            timeout=_CONTEXT_USAGE_PROBE_TIMEOUT,
        )
    except (TimeoutError, AttributeError, asyncio.CancelledError):
        return
    except Exception as exc:
        logger.debug("[context-usage] probe failed: %r", exc)
        return

    pct = usage.get("percentage")
    total = usage.get("totalTokens")
    max_tokens = usage.get("maxTokens")
    auto_compact = usage.get("isAutoCompactEnabled")
    model = usage.get("model")
    logger.info(
        "[context-usage] model=%s total=%s/%s pct=%.2f%% auto_compact=%s",
        model,
        total,
        max_tokens,
        (pct * 100.0) if isinstance(pct, float) and pct <= 1.0 else (pct or 0.0),
        auto_compact,
    )


__all__ = [
    "_CONTEXT_USAGE_PROBE_ENABLED",
    "_CONTEXT_USAGE_PROBE_TIMEOUT",
    "log_context_usage",
]
