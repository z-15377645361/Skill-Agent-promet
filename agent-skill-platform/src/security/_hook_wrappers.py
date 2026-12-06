"""Fail-closed / fail-soft decorators for SDK hooks.

Extracted from ``guard.py`` so observation hooks living in ``audit.py``
and ``execution_pattern.py`` can decorate themselves uniformly without
importing from ``guard.py`` (which imports from ``audit.py`` — would
cycle). This is a leaf module: it depends only on ``audit`` (for the
shared audit logger) and stdlib.

Why these wrappers exist:

A bug in a hook (KeyError on unexpected SDK input shape, regex
catastrophic backtracking, etc.) used to fail open — the SDK treated
the hook crash as 'no decision' and ran the tool anyway. These wrappers
turn every exception into a deterministic outcome:

- :func:`_safe_blocking` → deny (security-critical hooks must never
  accidentally allow a tool when their logic broke).
- :func:`_safe_observation` → return ``{}`` (audit failure shouldn't
  kill production tool calls).

The grandfathered audit hooks (``audit.hook_audit_pre_tool`` etc.) used
to wrap themselves with inline ``try / except → HOOK_OBS_FAILED`` audit
emission — behaviorally equivalent to ``_safe_observation`` but textually
different. Migrating them to the decorator form lets
``tests/unit/api/test_security_hook_decorators.py`` enforce the contract
without a grandfathered allow-list.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from functools import wraps
from typing import Any

from .audit import get_audit_logger

_audit = get_audit_logger()


HookFn = Callable[[dict, str, Any], Awaitable[dict]]


def _deny(input_data: dict, system_message: str | None, reason: str) -> dict:
    """Build a deny payload from a PreToolUse hook.

    Lives next to the wrappers because ``_safe_blocking`` is its only
    fail-closed call site; the per-hook deny dicts in ``guard.py``
    construct their own payloads inline for finer-grained system messages
    and audit details. Sharing this helper across modules avoids inlining
    the dict shape in every decorator instance.
    """
    out: dict = {
        "hookSpecificOutput": {
            "hookEventName": input_data.get("hook_event_name"),
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        },
    }
    if system_message:
        out["systemMessage"] = system_message
    if "tool_name" in input_data and input_data.get("tool_name") == "Bash":
        out["continue"] = False
    return out


def _safe_blocking(name: str) -> Callable[[HookFn], HookFn]:
    """Wrap a PreToolUse hook so any exception fails closed (deny + audit)."""

    def decorator(impl: HookFn) -> HookFn:
        @wraps(impl)
        async def wrapper(input_data, tool_use_id, context):
            try:
                return await impl(input_data, tool_use_id, context)
            except Exception as exc:
                _audit.error(
                    "HOOK_FAILED hook=%s tool=%s error=%s",
                    name,
                    input_data.get("tool_name", ""),
                    exc,
                )
                return _deny(
                    input_data,
                    "安全 hook 异常，按 fail-closed 拒绝。",
                    f"hook {name} 发生异常: {type(exc).__name__}",
                )

        return wrapper

    return decorator


def _safe_observation(name: str) -> Callable[[HookFn], HookFn]:
    """Wrap an observation hook so exceptions fail soft (log + return {})."""

    def decorator(impl: HookFn) -> HookFn:
        @wraps(impl)
        async def wrapper(input_data, tool_use_id, context):
            try:
                return await impl(input_data, tool_use_id, context)
            except Exception as exc:
                _audit.error("HOOK_OBS_FAILED hook=%s error=%s", name, exc)
                return {}

        return wrapper

    return decorator
