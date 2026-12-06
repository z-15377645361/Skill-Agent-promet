"""Stage-execution pattern observability.

Counts Agent subagent dispatches / serial web tool calls / KB tool calls per
CSIP stage and emits one ``STAGE_EXECUTION_PATTERN`` audit row per stage
transition (and on session stop for the final stage).

Motivation: without this, "did the model actually fan out to Agent subagents
when the SKILL.md said it should?" is unanswerable from logs. The existing
audit log records individual tool calls but doesn't correlate them with the
CSIP stage they happened in. This module is pure observation — it never
blocks, mutates SDK behavior, or shapes responses.

Threading model:
- ``_current_stage_id`` is a ContextVar so concurrent sessions in the same
  process don't collide on the "what stage am I in" signal that the
  PostToolUse hook reads.
- ``_session_counters`` is a process-global dict keyed by
  ``platform_session_id`` because counters must survive the per-request
  ContextVar reset (a session spans multiple ``/chat`` calls).
- ``_lock`` guards mutation only; the PostToolUse hook still returns
  ``async_=True`` so a stuck lock can never delay the SDK loop measurably.
"""

from __future__ import annotations

from contextvars import ContextVar
from threading import Lock

from ._hook_wrappers import _safe_observation
from .audit import get_audit_logger

# Tool name classification. ``Agent`` is Claude Code's subagent dispatch tool
# (renamed from ``Task`` in 2025); both are matched so a future tool-name flip
# doesn't silently drop observability. Web + KB tools are tracked as the
# typical *alternative* to fan-out — when the model does serial WebFetch
# instead of dispatching Agents, this is the counter that reveals the drift.
_AGENT_TOOLS = frozenset({"Agent", "Task"})
_WEB_TOOLS = frozenset({"WebFetch", "WebSearch"})
_KB_TOOLS_PREFIX = "mcp__knowledge_qa__"

_current_stage_id: ContextVar[str | None] = ContextVar(
    "csip_current_stage_id",
    default=None,
)

_lock = Lock()
_session_counters: dict[str, dict[str, dict[str, int]]] = {}


def _classify(tool_name: str) -> str | None:
    """Map raw tool_name to a tracking category, or None to skip."""
    if tool_name in _AGENT_TOOLS:
        return "agent_spawn"
    if tool_name in _WEB_TOOLS:
        return "web_fetch"
    if tool_name.startswith(_KB_TOOLS_PREFIX):
        return "kb_ask"
    return None


def _emit_pattern(session_id: str, stage_id: str, stats: dict[str, int]) -> None:
    parts = " ".join(f"{k}={v}" for k, v in sorted(stats.items()))
    get_audit_logger().info(
        "STAGE_EXECUTION_PATTERN session=%s stage=%s %s",
        session_id,
        stage_id,
        parts,
    )


@_safe_observation("hook_track_execution")
async def hook_track_execution(input_data, tool_use_id, context):
    """PostToolUse: increment per-(session, stage, category) counters.

    ``async_=True`` so audit accounting can never delay the SDK loop. The
    ``_safe_observation`` wrapper translates any unhandled exception into a
    ``HOOK_OBS_FAILED hook=hook_track_execution`` audit line — losing some
    counts is strictly better than blocking a tool call.
    """
    tool_name = input_data.get("tool_name", "")
    category = _classify(tool_name)
    if category is None:
        return {"async_": True}
    # Lazy import: this module is imported by ``security/__init__.py``
    # which is imported by ``config.py`` which is imported very early;
    # ``_logging`` is independent but the lazy form mirrors the pattern
    # already used in ``audit.py`` so the import graph stays uniform.
    from _logging import current_session

    session_id = current_session()
    stage_id = _current_stage_id.get()
    if session_id in ("", "-") or not stage_id:
        return {"async_": True}
    with _lock:
        stage_bucket = _session_counters.setdefault(session_id, {}).setdefault(
            stage_id, {}
        )
        stage_bucket[category] = stage_bucket.get(category, 0) + 1
    return {"async_": True}


def observe_stage(session_id: str, stage_id: str | None) -> None:
    """Called by the chat turn after ``parse_state`` resolved a stage_id.

    Updates the ContextVar so the next turn's tool calls get tagged with the
    right stage. On *transition* (stage_id differs from the previously-set
    value), emits one ``STAGE_EXECUTION_PATTERN`` row for the prior stage
    and frees its counter bucket.

    No-op on unstructured turns (stage_id=None) or anonymous sessions —
    counters need both anchors to be meaningful.
    """
    if not stage_id or session_id in ("", "-"):
        return
    previous = _current_stage_id.get()
    _current_stage_id.set(stage_id)
    if previous and previous != stage_id:
        with _lock:
            stats = _session_counters.get(session_id, {}).pop(previous, None)
        if stats:
            _emit_pattern(session_id, previous, stats)


def finalize_session_execution(session_id: str) -> None:
    """Called on session stop: flush any pending per-stage stats.

    Without this, a session that ends mid-stage drops its final-stage
    counters silently — the worst observation pattern, since the tool calls
    *did* happen but no audit row records the breakdown.
    """
    if not session_id or session_id in ("", "-"):
        return
    with _lock:
        per_stage = _session_counters.pop(session_id, {})
    for stage_id, stats in per_stage.items():
        if stats:
            _emit_pattern(session_id, stage_id, stats)
