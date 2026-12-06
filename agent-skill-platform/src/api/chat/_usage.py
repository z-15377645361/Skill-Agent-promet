"""Shared token-usage accounting for chat-side LLM calls.

Used by turn.py (SDK ResultMessage, batch path), stream_events.py (SDK
ResultMessage, SSE path), and summary.py (direct httpx POST to v1/messages).

Pricing comes from env vars — defaults track Anthropic Sonnet 4 public
pricing. Override per-environment when the upstream is a third-party gateway
with a different rate card (e.g. MiniMax) so ``est_cost_usd`` reflects real
billing rather than Anthropic retail.
"""

from __future__ import annotations

import json
import os
from typing import Any

_PRICE_INPUT_PER_MTOK = float(os.environ.get("TOKEN_PRICE_INPUT_USD_PER_MTOK", "3.0"))
_PRICE_OUTPUT_PER_MTOK = float(
    os.environ.get("TOKEN_PRICE_OUTPUT_USD_PER_MTOK", "15.0")
)
_PRICE_CACHE_WRITE_PER_MTOK = float(
    os.environ.get("TOKEN_PRICE_CACHE_WRITE_USD_PER_MTOK", "3.75")
)
_PRICE_CACHE_READ_PER_MTOK = float(
    os.environ.get("TOKEN_PRICE_CACHE_READ_USD_PER_MTOK", "0.30")
)


def total_tokens(usage: dict) -> int:
    """Sum of all 4 token buckets — model's actual processing volume per turn."""
    return (
        (usage.get("input_tokens") or 0)
        + (usage.get("cache_creation_input_tokens") or 0)
        + (usage.get("cache_read_input_tokens") or 0)
        + (usage.get("output_tokens") or 0)
    )


def estimate_cost_usd(usage: dict) -> float:
    """Per-bucket weighted cost using env-configured per-MTok prices.

    Buckets carry very different rates (cache_read ≈ 0.1× input, output ≈ 5×
    input), so a flat ``total × single_rate`` shortcut is wrong by 3-17× in
    typical long-session traffic. Always weight per bucket.
    """
    return (
        (usage.get("input_tokens") or 0) * _PRICE_INPUT_PER_MTOK
        + (usage.get("output_tokens") or 0) * _PRICE_OUTPUT_PER_MTOK
        + (usage.get("cache_creation_input_tokens") or 0) * _PRICE_CACHE_WRITE_PER_MTOK
        + (usage.get("cache_read_input_tokens") or 0) * _PRICE_CACHE_READ_PER_MTOK
    ) / 1_000_000


def log_turn_usage(
    log: Any,  # logging.Logger or _logging._ContextAdapter — both satisfy .info(...)
    usage: dict,
    cost_usd: Any,
    model_usage: dict | None,
) -> int:
    """Emit ``[turn-usage]`` for one SDK ResultMessage. Returns total_tokens.

    Both batch (``chat/turn.py``) and SSE (``chat/stream_events.py``) paths
    drain ``client.receive_response()`` and arrive at the same per-turn log
    shape; keep them rendering through one helper so log consumers can parse
    either path uniformly and the field set can't silently drift between them.
    """
    total = total_tokens(usage)
    log.info(
        "[turn-usage] models=%s total=%d input=%s output=%s cache_create=%s cache_read=%s cost_usd=%s est_cost_usd=%.6f raw=%s model_usage=%s",
        list(model_usage.keys()) if model_usage else [],
        total,
        usage.get("input_tokens"),
        usage.get("output_tokens"),
        usage.get("cache_creation_input_tokens"),
        usage.get("cache_read_input_tokens"),
        cost_usd,
        estimate_cost_usd(usage),
        json.dumps(usage, ensure_ascii=False, default=str),
        json.dumps(model_usage, ensure_ascii=False, default=str)
        if model_usage
        else "null",
    )
    return total
