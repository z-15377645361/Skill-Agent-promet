"""Security hook registry verification.

The runtime builds per-session hook closures, but the required shape of the
registry is invariant. Keep that invariant next to the security module so
option-building code can ask one narrow question: "does this registry still
contain every required security hook?"
"""

from __future__ import annotations

from claude_agent_sdk import HookMatcher
from claude_agent_sdk.types import HookEvent

EXPECTED_HOOK_REGISTRY: dict[HookEvent, dict[str | None, set[str]]] = {
    "PreToolUse": {
        "Read": {"protect_sensitive"},
        "Bash": {"bash_policy"},
        "Write": {"protect_writes", "protect_sensitive"},
        "Edit": {"protect_writes", "protect_sensitive"},
        None: {"block_ssrf", "audit_pre_tool"},
    },
    "PostToolUse": {
        None: {"scan_tool_response", "audit_post_tool", "track_execution"},
    },
    "PostToolUseFailure": {
        None: {"log_tool_failure"},
    },
    "UserPromptSubmit": {
        None: {"detect_injection"},
    },
    "Stop": {
        None: {"session_stop"},
    },
}

# The registry shape is invariant across sessions. Factory-built hooks keep
# stable names, so a successful verification can be cached process-wide.
hook_registry_state: dict[str, bool] = {"verified": False}


def registered_hook_names(
    matchers: list[HookMatcher],
    matcher_key: str | None,
) -> set[str]:
    """Collect ``__name__`` of every hook registered under ``matcher_key``."""

    names: set[str] = set()
    for matcher in matchers:
        if getattr(matcher, "matcher", None) != matcher_key:
            continue
        for fn in getattr(matcher, "hooks", None) or []:
            name = getattr(fn, "__name__", "")
            if name:
                names.add(name)
    return names


def verify_hook_registry(registry: dict[HookEvent, list[HookMatcher]]) -> None:
    """Raise if any required security hook is missing."""

    if hook_registry_state["verified"]:
        return

    missing = [
        f"event={event} matcher={matcher_key!r} required~={needle!r}"
        for event, expected in EXPECTED_HOOK_REGISTRY.items()
        for matcher_key, needles in expected.items()
        for needle in needles
        if not any(
            needle in name
            for name in registered_hook_names(registry.get(event) or [], matcher_key)
        )
    ]
    if missing:
        raise RuntimeError(
            "Hook registry verification failed - required security hooks missing:\n  "
            + "\n  ".join(missing)
        )
    hook_registry_state["verified"] = True
