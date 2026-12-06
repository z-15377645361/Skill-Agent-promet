"""In-process MCP server: ``mcp__platform__report_state`` — CSIP state channel.

Phase 1 of the marker → tool_use migration (see analysis in conversation
log). The tool is *always* mounted regardless of metadata.toml mcp_servers
list because every CSIP skill needs the channel — gating it per-project
would mean each new project must remember to opt in, and the platform
would silently degrade to prose-only marker parsing for any project that
forgot.

Handler contract: returns ``{ok: true}`` without persisting anything.
State extraction happens in ``chat.marker.parse_state_from_tool_use``,
which walks the turn's ``ToolUseBlock``s and picks the last
``report_state`` call (matching the "last marker wins" rule for prose
markers).

Audit ``STATE_TOOL_INVOKED`` fires here every time the model calls the
tool — pairs with ``STATE_SOURCE source=<tool_use|prose|none>`` (emitted
once per turn by the parser) so an operator can grep for "model called
tool but parser failed to use it" (= mid-turn call without final commit)
vs "model never called the tool".
"""

from __future__ import annotations

from typing import Any

from claude_agent_sdk import create_sdk_mcp_server, tool

from _logging import current_session, get_logger
from security import get_audit_logger

from ._tool_result import token_result as _check_result

logger = get_logger(__name__)
_audit = get_audit_logger()

_SERVER_NAME = "platform"
_TOOL_NAME = "report_state"
_CHECK_TOOL_NAME = "check_outputs"

# Full tool name(s) the model sees — single source of truth consumed by
# ``config.allowed_tools`` (always-included for this server) and the global
# output-redaction denylist (``security.register_mcp_tool_names``).
TOOL_NAMES: tuple[str, ...] = (
    f"mcp__{_SERVER_NAME}__{_TOOL_NAME}",
    f"mcp__{_SERVER_NAME}__{_CHECK_TOOL_NAME}",
)

_TOOL_DESCRIPTION = (
    "Auxiliary CSIP state audit tool. The primary state channel is the "
    "prose [STATE: ...] marker at the end of the assistant reply. Only "
    "call this tool if you are already using it for audit telemetry; it "
    "does not replace the required prose marker.\n"
    "\n"
    "RULES:\n"
    "1. The prose [STATE: ...] marker is required every turn and is "
    "parsed first by the platform.\n"
    "2. This tool is auxiliary: when prose is missing, the platform may "
    "fall back to the last valid call for recovery and audit.\n"
    "3. If you call it, call at most once per turn. If you call multiple "
    "times, the LAST call wins — but calling once is the contract.\n"
    "4. status=completed only when the skill's terminal condition is met "
    "(usually the last declared gate satisfied). Mid-workflow turns use "
    "status=in_progress / waiting_for_*.\n"
    "5. gate_id is REQUIRED when status is waiting_for_confirmation / "
    "waiting_for_choice (gate statuses). Omit for in_progress / completed / "
    "error / blocked.\n"
    "6. Do not call any other tool after reporting final state for the turn.\n"
    "\n"
    "Always append the [STATE: ...] prose marker as the LAST line of your "
    "reply; the platform reads prose first and uses this tool only as "
    "auxiliary fallback/audit."
)


@tool(
    _TOOL_NAME,
    _TOOL_DESCRIPTION,
    {
        "type": "object",
        "properties": {
            "stage_id": {
                "type": "string",
                "description": "Current stage id, from the skill's declared stages frontmatter.",
            },
            "status": {
                "type": "string",
                "enum": [
                    "in_progress",
                    "waiting_for_confirmation",
                    "waiting_for_input",
                    "waiting_for_choice",
                    "blocked",
                    "completed",
                    "error",
                ],
                "description": "Runtime status of the turn just finished.",
            },
            "user_action": {
                "type": "string",
                "enum": [
                    "none",
                    "confirm",
                    "revise",
                    "provide_info",
                    "choose",
                    "retry",
                ],
                "description": "What the user is expected to do next. 'none' for in_progress / completed turns.",
            },
            "gate_id": {
                "type": ["string", "null"],
                "description": "Gate id when status is waiting_for_confirmation / waiting_for_choice; omit otherwise.",
            },
        },
        "required": ["stage_id", "status", "user_action"],
    },
)
async def report_state(args: dict[str, Any]) -> dict[str, Any]:
    """Record an auxiliary state commit from the model.

    LOCKED ARCHITECTURE (see docs/91.design-rationale.md §15): the prose
    ``[STATE: ...]`` marker emitted at the end of the model's reply is
    the PRIMARY state channel. This tool is AUXILIARY — registered so
    models that spontaneously call it get audited, but it is NOT
    authoritative. The platform parses prose first and falls back to
    this tool only when prose is missing.

    Earlier iterations (Step A, commit 1138bf4) had this tool return a
    STOP-imperative tool_result on the assumption that tool_use should
    end the turn. That assumption was wrong: Anthropic's tool_use protocol
    has no native turn-end signal, so models would loop on the tool when
    they had nothing else to do (conversation-style haiku spammed it 150x
    in one turn). With the tool demoted to auxiliary, the tool_result is
    plain "ok" and the model's natural end-of-text emission ends the turn
    via prose marker — same mechanism that has 9 days of production
    reliability behind it.
    """
    session = current_session() or "-"
    stage_id = args.get("stage_id", "")
    status = args.get("status", "")
    user_action = args.get("user_action", "")
    gate_id = args.get("gate_id") or ""
    # Lazy import to avoid a top-of-module cycle with _load_metrics.
    from _load_metrics import current_turn_num, skill_for

    _audit.info(
        "STATE_TOOL_INVOKED session=%s skill=%s turn_num=%d "
        "stage=%s status=%s user_action=%s gate=%s",
        session,
        skill_for(session),
        current_turn_num(session),
        stage_id,
        status,
        user_action,
        gate_id,
    )
    return {"content": [{"type": "text", "text": "ok"}]}


# Machine-readable result contract for check_outputs: the returned text ALWAYS
# starts with exactly one of these tokens. Consumers (and the model) key off the
# token, never fuzzy prose — exposed as constants so there's one source of truth
# (tests + docs reference these, not hardcoded strings).
CHECK_RESULT_PASS = "[check_outputs:pass]"  # noqa: S105 — result token, not a secret
CHECK_RESULT_BLOCKED = (
    "[check_outputs:blocked]"  # a required file missing/empty/invalid
)
CHECK_RESULT_NOOP = "[check_outputs:noop]"  # skill declares no outputs to check
CHECK_RESULT_ERROR = (
    "[check_outputs:error]"  # check couldn't run (no session / load fail)
)

_CHECK_TOOL_DESCRIPTION = (
    "Before reporting status=completed, call this to verify the skill's declared "
    "required outputs exist on disk under their exact filenames. No arguments — "
    "it reads your session's manifest + workspace itself.\n"
    "\n"
    "The reply's FIRST token is the machine-readable result — branch on it exactly, "
    "do not interpret the prose:\n"
    f"  {CHECK_RESULT_PASS} — all present; you may report status=completed.\n"
    f"  {CHECK_RESULT_BLOCKED} — fix the listed files (write/rename to the exact "
    "name), then call again until it passes.\n"
    f"  {CHECK_RESULT_NOOP} — this skill declares no outputs; nothing to check.\n"
    f"  {CHECK_RESULT_ERROR} — the check couldn't run.\n"
    "\n"
    "The platform runs the same check server-side and blocks completion when "
    "required files are absent, so self-checking first avoids a forced retry."
)

_CHECK_REASON_ZH = {
    "missing": "在 output/ 目录下找不到",
    "empty": "文件存在但为空（0 字节）",
    "invalid_utf8": "声明为文本类型但内容不是有效 UTF-8",
}


@tool(
    _CHECK_TOOL_NAME,
    _CHECK_TOOL_DESCRIPTION,
    {"type": "object", "properties": {}},
)
async def check_outputs(args: dict[str, Any]) -> dict[str, Any]:
    """Validate the current session's declared required outputs against disk.

    Model-invoked counterpart to the server-side outputs gate
    (``runner.demote_terminal_state_if_outputs_missing``): same scan, surfaced
    proactively so the model can self-correct *before* claiming completion
    rather than being demoted after. The result text leads with a stable
    ``CHECK_RESULT_*`` token (the machine contract); reads the session via the
    ``current_session`` ContextVar (set by the runner) — no arguments.
    """
    session = current_session() or "-"
    if session == "-":
        return _check_result(
            CHECK_RESULT_ERROR, "no active session context.", is_error=True
        )
    # Lazy import — keep the module's load-time graph free of api.* (config
    # imports this module at startup; api.* pulls config back in). The probe
    # lives in api/runner (standard type-check) so the loosely-typed
    # ``sessions.get`` boundary stays out of this strict-gated module.
    from api.runner.outputs_probe import (
        format_present_files_hint,
        probe_required_outputs,
    )

    try:
        probe = probe_required_outputs(session)
    except Exception as exc:  # surface manifest-load failure to the model
        return _check_result(
            CHECK_RESULT_ERROR, f"无法加载技能清单：{exc}", is_error=True
        )
    if probe is None:
        return _check_result(
            CHECK_RESULT_ERROR, "session metadata unavailable.", is_error=True
        )

    _audit.info(
        "CHECK_OUTPUTS session=%s declared=%d issues=%d",
        session,
        len(probe.required_names),
        len(probe.issues),
    )

    if not probe.declared:
        return _check_result(
            CHECK_RESULT_NOOP, "本工作流未声明 csip.outputs，无需文件校验。"
        )

    if not probe.issues:
        req_names = "、".join(f"`{n}`" for n in probe.required_names)
        return _check_result(
            CHECK_RESULT_PASS,
            f"必填交付物齐全（{req_names}）。可报告 status=completed。",
        )

    bullets = "\n".join(
        f"- `{name}`：{_CHECK_REASON_ZH.get(reason, reason)}"
        for name, reason in probe.issues
    )
    return _check_result(
        CHECK_RESULT_BLOCKED,
        "以下必填交付物有问题（按确切名修好再调本工具复检）：\n"
        + bullets
        + format_present_files_hint(probe.present),
    )


def build_platform_server() -> Any:
    """Create the SDK MCP server (``platform``) for CSIP state reporting.

    Unlike ``online`` / ``knowledge_qa`` / ``amap`` (gated by env vars +
    metadata.toml), this server is **always** built — every CSIP skill
    needs the channel. Caller (``config._build_options``) mounts it
    unconditionally.
    """
    return create_sdk_mcp_server(name=_SERVER_NAME, tools=[report_state, check_outputs])
