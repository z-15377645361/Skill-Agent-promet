"""CSIP marker grammar — prose marker is the PRIMARY channel (locked).

❗ Channel priority is a platform invariant, not a tuning knob. See
``docs/91.design-rationale.md`` §15: the Phase 1 experiment that made
``mcp__platform__report_state`` the *preferred* channel was reverted after
it produced boundary violations + spam loops. Do NOT re-invert callers to
"try tool_use first" — that reintroduces the exact failure §15 documents.

- :func:`parse_state_with_reason` / :func:`parse_state` — extract state from
  the prose ``[STATE: ...]`` tail. **PRIMARY channel**: callers scan this
  first; a trailing marker is the model's natural ``stop_reason=end_turn``
  signal (§15.2).
- :func:`parse_state_from_tool_use` — extract state from the turn's tool_use
  blocks. **AUXILIARY / audit-only fallback**: consulted only when prose
  yields ``None``, so a model that committed state via the tool isn't lost.
  The manifest does NOT promote this channel.

Both helpers are pure and side-effect-free for unit testing.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any, Literal

from _logging import get_logger

from ..csip import ALLOWED_STATUSES, ALLOWED_USER_ACTIONS, GATE_STATUSES, StageCatalog

logger = get_logger(__name__)


# Full MCP tool name — must match ``mcp_servers.csip_state._TOOL_NAME`` +
# ``_SERVER_NAME``. Kept as a local constant so the parser doesn't pull in
# the mcp_servers module just for the string.
_REPORT_STATE_TOOL_NAME = "mcp__platform__report_state"

# Distinguishable parse outcomes. ``None`` (success) and ``"no_marker"``
# (model emitted no marker at all) are the two states callers previously
# could not tell apart from ``parse_state``'s ``None`` return — collapsing
# them caused malformed markers to be reported to clients as identical to
# "completely missing", which hides the distinct "model is confused about
# the protocol shape" failure mode behind the generic ambiguous path.
ParseReason = Literal[
    "no_marker",
    "invalid_status",
    "invalid_user_action",
    "gate_status_without_gate_id",
    "invalid_gate_id",
]

# ``gate`` capture uses ``\S*`` (not ``\S+``) so the regex also matches the
# malformed-but-common shape ``gate=`` (empty value) that some models emit
# when the manifest template is read as "always fill the slot". Without
# this tolerance ``strip_markers`` would leave the entire marker string in
# the user-visible text. ``parse_state`` normalises the empty capture to
# ``None`` so downstream code sees one shape for "no gate".
STATE_MARKER_RE = re.compile(
    r"\[STATE:\s*stage=(\S+)\s+status=(\S+)\s+user_action=(\S+)(?:\s+gate=(\S*))?\]"
)


def find_last_marker(text: str) -> re.Match[str] | None:
    """Return the LAST match in ``text`` (markers are appended per turn)."""
    last: re.Match[str] | None = None
    for match in STATE_MARKER_RE.finditer(text):
        last = match
    return last


def count_tools_after_last_report_state(tool_use_blocks: Iterable[Any]) -> int:
    """Count tool_use blocks that fire AFTER the last ``report_state`` call.

    Phase 1 turn-boundary diagnostic. ``report_state`` is contracted to be
    the model's final action of a turn — any subsequent tool call means
    the SDK turn didn't honor the contract (model treated the call as a
    soft checkpoint and continued working). Returns 0 when ``report_state``
    wasn't called at all, or when it was the genuinely last tool.
    """
    blocks_list = list(tool_use_blocks)
    last_idx = -1
    for i, block in enumerate(blocks_list):
        if getattr(block, "name", None) == _REPORT_STATE_TOOL_NAME:
            last_idx = i
    if last_idx == -1:
        return 0
    return len(blocks_list) - last_idx - 1


def _validate_against_catalog(
    stage_id: str, gate_id: str | None, catalog: StageCatalog, *, source: str
) -> ParseReason | None:
    """Catalog conformance for the two non-vocabulary fields — asymmetric on
    purpose, because ``stage_id`` and ``gate_id`` play different roles.

    Both checks fire only when the catalog actually declares stages/gates;
    conversation-mode skills declare neither (empty label maps), so every
    free-form id stays valid for them.

    **stage_id → accept + telemetry, NEVER invalidating.** ``stage_id`` is a
    display label, not a control field: ``stage_label`` returns ``None`` for an
    unknown id (never crashes), and nothing downstream advances on it (gate UI
    keys off ``gate_id``, completion off ``status``, per-gate output enforcement
    off a declared ``stage`` tag). So an undeclared stage is a cosmetic
    mismatch, not a protocol failure — rejecting it as a malformed marker is
    strictly worse than accepting it, because it converts an otherwise-valid
    turn into a hard ``csip_invalid_marker`` error that strands the user.
    Models reliably hallucinate a semantic stage name at the final delivery turn
    (observed 2026-06-24 on single-site-positioning-workflow:
    ``stage=deliver_report status=completed`` rejected 4× and the retry repeated
    the same hallucination, so the finished workflow surfaced an error instead
    of completing). We accept and emit a warning so skill authors still see the
    drift, but the user never pays for it.

    **gate_id → invalidating.** A gate IS a control field: the client routes the
    user's approve/reject against ``gate_id``, so a gate the manifest doesn't
    declare is genuinely broken — the action would target a nonexistent gate and
    silently stall. Failing loud (→ retry → ``csip_invalid_marker`` only if the
    retry also can't name a real gate) is the reliable failure mode here.
    """
    if catalog.stage_labels and stage_id not in catalog.stage_labels:
        logger.warning(
            "[%s] unknown stage_id=%s (accepted; label resolves to None)",
            source,
            stage_id,
        )
    if gate_id and catalog.gate_labels and gate_id not in catalog.gate_labels:
        return "invalid_gate_id"
    return None


def parse_state_from_tool_use(
    tool_use_blocks: Iterable[Any],
    catalog: StageCatalog,
) -> tuple[dict | None, ParseReason | None]:
    """Extract CSIP state from ``mcp__platform__report_state`` tool_use calls.

    AUXILIARY / audit-only fallback — consulted ONLY after prose yields
    ``None`` (see module docstring + §15). Walks the turn's tool_use blocks
    (typed ``ToolUseBlock`` from ``claude_agent_sdk``) and returns the LAST
    ``report_state`` call's args shaped into the same session_state dict
    ``parse_state`` produces. "Last wins" matches the prose-marker rule
    (last [STATE: ...] in the text wins) so semantics align across channels.

    Same return shape as :func:`parse_state_with_reason`:

    - ``(state, None)`` — success.
    - ``(None, "no_marker")`` — no ``report_state`` call found at all
      (caller should fall through to prose).
    - ``(None, "invalid_status")`` / ``"invalid_user_action"`` /
      ``"gate_status_without_gate_id"`` — call present but args don't
      validate. Treated as malformed (caller emits a degraded state event
      rather than silently falling through, so a broken tool call doesn't
      hide behind prose).

    Accepts any iterable of blocks with ``.name`` and ``.input`` attrs;
    blocks without those (text / thinking) are skipped silently.
    """
    last_args: dict | None = None
    for block in tool_use_blocks:
        name = getattr(block, "name", None)
        if name != _REPORT_STATE_TOOL_NAME:
            continue
        args = getattr(block, "input", None)
        if isinstance(args, dict):
            last_args = args

    if last_args is None:
        return None, "no_marker"

    stage_id = str(last_args.get("stage_id", "") or "")
    status = str(last_args.get("status", "") or "")
    user_action = str(last_args.get("user_action", "") or "")
    gate_raw = last_args.get("gate_id")
    gate_id: str | None = str(gate_raw) if gate_raw not in (None, "") else None

    # Same entry-clarification backfill as prose path — preserves the
    # narrow safety net for datavibe Stage 1 mid-clarification turns.
    if gate_id is None and stage_id == "requirement_clarification":
        gate_id = catalog.declared_gate_for_stage(stage_id)

    if status not in ALLOWED_STATUSES:
        logger.warning("[csip-tool] invalid status=%s", status)
        return None, "invalid_status"
    if user_action not in ALLOWED_USER_ACTIONS:
        logger.warning("[csip-tool] invalid user_action=%s", user_action)
        return None, "invalid_user_action"
    if status in GATE_STATUSES and not gate_id:
        logger.warning("[csip-tool] gate status=%s without gate_id", status)
        return None, "gate_status_without_gate_id"
    catalog_issue = _validate_against_catalog(
        stage_id, gate_id, catalog, source="csip-tool"
    )
    if catalog_issue is not None:
        logger.warning(
            "[csip-tool] reason=%s stage=%s gate=%s", catalog_issue, stage_id, gate_id
        )
        return None, catalog_issue

    return {
        "stage_id": stage_id,
        "stage_label": catalog.stage_label(stage_id),
        "gate_id": gate_id,
        "gate_label": catalog.gate_label(gate_id),
        "status": status,
        "user_action_required": user_action,
        "blocking_reason": None,
        "summary": None,
        "is_final": status == "completed",
    }, None


def strip_markers(text: str) -> str:
    """Remove all marker substrings; collapse whitespace at the boundaries."""
    return STATE_MARKER_RE.sub("", text).strip()


def parse_state_with_reason(
    text: str,
    catalog: StageCatalog,
) -> tuple[dict | None, ParseReason | None]:
    """Like :func:`parse_state` but also returns the failure reason.

    Reason vocabulary:

    - ``None`` — success, ``state`` is populated.
    - ``"no_marker"`` — regex found nothing. The model wrote no marker.
    - ``"invalid_status"`` — marker present but ``status=`` value outside
      ``ALLOWED_STATUSES``.
    - ``"invalid_user_action"`` — marker present but ``user_action=`` value
      outside ``ALLOWED_USER_ACTIONS``.
    - ``"gate_status_without_gate_id"`` — marker present with a gate-shaped
      ``status`` (``waiting_for_*``) but no ``gate=<id>`` (or empty value),
      and the entry-clarification backfill didn't apply.

    Callers that only need the state can use :func:`parse_state`; the
    streaming producer uses this richer form to classify a turn's
    terminal state — a malformed-but-recognisable marker becomes a hard
    ``csip_invalid_marker`` error event rather than collapsing into the
    ambiguous ``no marker`` path, so clients can distinguish "model
    refused to emit a marker" from "model tried but got the shape wrong".
    """
    match = find_last_marker(text)
    if match is None:
        return None, "no_marker"

    stage_id, status, user_action, gate_id = match.groups()
    # Normalise empty ``gate=`` capture (see regex comment) to ``None`` so
    # the dict contract is a single shape regardless of whether the model
    # wrote ``... user_action=none`` or ``... user_action=none gate=``.
    gate_id = gate_id or None
    # Backfill ``gate_id`` only on the entry-clarification stage. A wider
    # backfill (all stages with a declared gate) stalls legitimate
    # gateless segments mid-turn in stages 3.5/6 (``in_progress + gate``
    # limbo) since datavibe-backend's ``_should_auto_continue`` then
    # refuses to advance. The narrow form still catches the runaway
    # ``继续`` loop on stage 1 mid-clarification turns that motivated the
    # safety net originally. ``requirement_clarification`` is currently
    # datavibe-specific; lift into SKILL.md frontmatter when a second
    # skill needs it.
    if gate_id is None and stage_id == "requirement_clarification":
        gate_id = catalog.declared_gate_for_stage(stage_id)
    if status not in ALLOWED_STATUSES:
        logger.warning("[csip-marker] invalid status=%s", status)
        return None, "invalid_status"
    if user_action not in ALLOWED_USER_ACTIONS:
        logger.warning("[csip-marker] invalid user_action=%s", user_action)
        return None, "invalid_user_action"
    if status in GATE_STATUSES and not gate_id:
        logger.warning("[csip-marker] gate status=%s without gate_id", status)
        return None, "gate_status_without_gate_id"
    catalog_issue = _validate_against_catalog(
        stage_id, gate_id, catalog, source="csip-marker"
    )
    if catalog_issue is not None:
        logger.warning(
            "[csip-marker] reason=%s stage=%s gate=%s", catalog_issue, stage_id, gate_id
        )
        return None, catalog_issue

    return {
        "stage_id": stage_id,
        "stage_label": catalog.stage_label(stage_id),
        "gate_id": gate_id,
        "gate_label": catalog.gate_label(gate_id),
        "status": status,
        "user_action_required": user_action,
        "blocking_reason": None,
        "summary": None,
        "is_final": status == "completed",
    }, None


def parse_state(text: str, catalog: StageCatalog) -> dict | None:
    """Extract the trailing marker and shape it into a session_state dict.

    Returns None when the marker is absent OR fails vocabulary / gate validation
    (caller treats both as ``unstructured``). Thin wrapper kept for the batch
    path; streaming uses :func:`parse_state_with_reason` to distinguish
    "no marker" from "malformed marker".
    """
    state, _reason = parse_state_with_reason(text, catalog)
    return state


def default_state() -> dict:
    """Fallback state used when no valid marker is observed."""
    return {
        "stage_id": None,
        "stage_label": None,
        "gate_id": None,
        "gate_label": None,
        "status": "unstructured",
        "user_action_required": "none",
        "blocking_reason": None,
        "summary": None,
        "is_final": False,
    }
