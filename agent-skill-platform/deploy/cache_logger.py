"""Cache-audit callback for the LiteLLM proxy.

Emits one structured `[cache-audit]` line per completion so prompt-caching
behaviour can be reviewed after the fact (does qwen/DashScope report cache
hits, did our injected cache_control take effect, etc.).

Wired in config.yaml via:
    litellm_settings:
      callbacks: cache_logger.handler

Logs go to the proxy's stdout/stderr (captured into litellm.log by run.sh).
Nothing here changes request/response behaviour — observe only.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from litellm.integrations.custom_logger import CustomLogger

_log = logging.getLogger("cache_audit")
# Independent of LiteLLM's global level (default WARNING would swallow these);
# own handler + no propagation so audit lines always land exactly once.
if not _log.handlers:
    _h = logging.StreamHandler()
    _h.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%H:%M:%S"))
    _log.addHandler(_h)
    _log.setLevel(logging.INFO)
    _log.propagate = False


def _cache_control_count(messages: Any) -> int:
    """How many content blocks in the OUTGOING request carried cache_control.

    >0 means explicit cache was requested (either passed through from the
    client or injected by cache_control_injection_points). 0 means the request
    fell back to qwen's automatic implicit cache.
    """
    n = 0
    if not isinstance(messages, list):
        return n
    for m in messages:
        if not isinstance(m, dict):
            continue
        if "cache_control" in m:  # message-level marker
            n += 1
        content = m.get("content")
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("cache_control"):
                    n += 1
    return n


def _usage_dict(response_obj: Any) -> dict:
    """Full usage as a plain dict — dump everything so no cache field is lost."""
    usage = getattr(response_obj, "usage", None)
    if usage is None and isinstance(response_obj, dict):
        usage = response_obj.get("usage")
    if usage is None:
        return {}
    if hasattr(usage, "model_dump"):
        try:
            return usage.model_dump(exclude_none=True)
        except Exception:
            pass
    if isinstance(usage, dict):
        return usage
    return {k: getattr(usage, k) for k in dir(usage) if not k.startswith("_")}


class CacheAuditLogger(CustomLogger):
    def _emit(self, kwargs: dict, response_obj: Any) -> None:
        usage = _usage_dict(response_obj)
        details = usage.get("prompt_tokens_details") or {}
        cached = details.get("cached_tokens") if isinstance(details, dict) else None

        summary = {
            "model": kwargs.get("model"),
            "prompt_tokens": usage.get("prompt_tokens"),
            "cached_tokens": cached,
            # Anthropic-shaped fields, present only if the upstream/translation
            # surfaced them — keep them so we can see which shape we got.
            "cache_creation_input_tokens": usage.get("cache_creation_input_tokens"),
            "cache_read_input_tokens": usage.get("cache_read_input_tokens"),
            "completion_tokens": usage.get("completion_tokens"),
            "cc_blocks": _cache_control_count(kwargs.get("messages")),
        }
        # One greppable summary line + the full usage object verbatim.
        _log.info("[cache-audit] %s", json.dumps(summary, ensure_ascii=False))
        _log.info("[cache-audit-usage] %s", json.dumps(usage, ensure_ascii=False, default=str))

    def log_success_event(self, kwargs, response_obj, start_time, end_time):
        try:
            self._emit(kwargs, response_obj)
        except Exception as e:  # never let auditing break a request
            _log.warning("[cache-audit] emit failed: %r", e)

    async def async_log_success_event(self, kwargs, response_obj, start_time, end_time):
        try:
            self._emit(kwargs, response_obj)
        except Exception as e:
            _log.warning("[cache-audit] emit failed: %r", e)


handler = CacheAuditLogger()
