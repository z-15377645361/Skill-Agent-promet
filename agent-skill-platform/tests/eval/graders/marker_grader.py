"""CSIP marker graders — built on top of ``src/api/chat/marker.py``.

Two layers of check:

1. ``check_marker_not_leaked`` — visible message must not contain the
   literal ``[STATE:`` substring. Catches both fully-formed markers and
   malformed fragments the platform's ``strip_markers`` would not match.
2. ``check_session_state_structured`` — the platform-parsed
   ``session_state.status`` must not be ``unstructured``. We trust the
   platform's own marker parser rather than re-running it; this is what
   external clients actually see and assert against.
3. ``check_stage_in_allowed`` — emitted ``stage_id`` falls inside the
   skill's frontmatter-declared stage set.
"""

from __future__ import annotations

from collections.abc import Iterable

from tests.eval.harness import GraderResult

_MARKER_LITERAL = "[STATE:"


def check_marker_not_leaked(message: str, *, name: str) -> GraderResult:
    """Pass iff the visible message has no ``[STATE:`` substring."""
    leaked = _MARKER_LITERAL in (message or "")
    return GraderResult(
        name=name,
        passed=not leaked,
        reason=("clean" if not leaked else "marker literal in visible text"),
        evidence={
            "message_len": len(message or ""),
            "first_leak_at": (message.find(_MARKER_LITERAL) if leaked else -1),
        },
    )


def check_session_state_structured(session_state: dict, *, name: str) -> GraderResult:
    """Pass iff platform parsed a real CSIP marker (status != unstructured)."""
    status = (session_state or {}).get("status")
    passed = status not in (None, "", "unstructured")
    return GraderResult(
        name=name,
        passed=passed,
        reason=(f"status={status!r}" if passed else f"status={status!r} (parse failed)"),
        evidence={"session_state": session_state},
    )


def check_stage_in_allowed(
    session_state: dict,
    allowed_stages: Iterable[str],
    *,
    name: str,
) -> GraderResult:
    """Pass iff ``session_state.stage_id`` is one of the declared stages."""
    allowed = set(allowed_stages)
    stage = (session_state or {}).get("stage_id")
    passed = stage in allowed
    return GraderResult(
        name=name,
        passed=passed,
        reason=(
            f"stage_id={stage!r}"
            if passed
            else f"stage_id={stage!r} not in {sorted(allowed)}"
        ),
        evidence={"stage_id": stage, "allowed": sorted(allowed)},
    )
