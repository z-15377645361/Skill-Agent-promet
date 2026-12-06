"""Manifest-declared output enforcement for runner turns.

Batch and streaming turns both need the same policy: required declared outputs
must exist before a terminal state is accepted, staged outputs must exist before
their gate is accepted, and repeated misses eventually escalate to manual
intervention. Keeping that policy here leaves SDK orchestration modules focused
on transport and retry flow.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

from .content_validators import default_content_validators

# After this many consecutive failed nudges for the same required outputs,
# demote user_action_required to "manual_intervention" so callers stop
# auto-retrying and surface the blockage to the human.
OUTPUTS_BLOCK_MAX = 3
OUTPUTS_RETRY_TIMEOUT_CAP = 600

_GATE_WAITING_STATUSES = frozenset(
    {"waiting_for_input", "waiting_for_confirmation", "waiting_for_choice"}
)


def apply_output_block_escalation(state: dict, prior_output_block_count: int) -> int:
    """Bump consecutive output-block count and escalate at the cap."""
    block_count = prior_output_block_count + 1
    state["output_block_count"] = block_count
    if block_count >= OUTPUTS_BLOCK_MAX:
        state["user_action_required"] = "manual_intervention"
    return block_count


def build_outputs_retry_prompt(
    issues: list[tuple[str, str]],
    workspace: Path | None = None,
    *,
    terminal_stage: str | None = None,
) -> str:
    """Compose the corrective ``[平台校验]`` user message for an outputs retry."""
    from .outputs_probe import format_present_files_hint

    found: list[str] = []
    if workspace is not None:
        output_dir = workspace / "output"
        if output_dir.is_dir():
            found = sorted(p.name for p in output_dir.iterdir() if p.is_file())

    bullets = []
    needs_marker_retry = False
    for name, reason in issues:
        if reason == "terminal_stage_not_allowed":
            needs_marker_retry = True
            if terminal_stage:
                bullets.append(
                    f"- `{name}`：你把工作流提前标成了 completed。"
                    f"只有 `{terminal_stage}` 这个 stage 可以返回 `status=completed`；"
                    f"当前这个 stage 先继续推进，不要在这里结束工作流。"
                )
            else:
                bullets.append(
                    f"- `{name}`：你把工作流提前标成了 completed。"
                    "当前这个 stage 还不能结束工作流；请改回非 completed 状态。"
                )
            continue
        if reason == "missing":
            bullets.append(
                f"- `{name}`：在 output/ 目录下找不到。"
                f"用 Write 工具，**file_path 直接写 `output/{name}`**"
                "（你的工作目录已经是 session workspace，不要加 `workspace/` 前缀，"
                "否则会写到 `workspace/output/` 这种错位置）。"
            )
        elif reason == "empty":
            bullets.append(
                f"- `{name}`：文件存在但为空（0 字节）。"
                f"用 Write 工具 file_path=`output/{name}` 重新写入完整内容。"
            )
        elif reason == "invalid_utf8":
            bullets.append(
                f"- `{name}`：声明为文本类型但内容不是有效 UTF-8。"
                f"用 Write 工具 file_path=`output/{name}` 写入纯文本内容（不要写入二进制）。"
            )
        else:
            bullets.append(f"- `{name}`：{reason}")

    if needs_marker_retry:
        tail = (
            "\n\n请修正后重新输出一条正确的 [STATE: stage="
            f"{terminal_stage or '...'} status=completed user_action=none] marker，"
            "不要猜别的 stage 名，也不要在这个 stage 标成 completed。"
        )
    else:
        tail = (
            "\n\n请修正后回应一句简短确认（不需要重写 [STATE: ...] marker，"
            "也不需要解释原因，专注修正即可）。"
        )

    return (
        "[平台校验] 你声明的 csip.outputs 必填产物有以下问题：\n"
        + "\n".join(bullets)
        + format_present_files_hint(found)
        + tail
    )


def demote_terminal_state_if_outputs_missing(
    state: dict | None,
    workspace: str | Path | None,
    outputs: Iterable[Any] | None,
    *,
    terminal_stage: str | None = None,
) -> tuple[dict | None, list[tuple[str, str]]]:
    """Guard a terminal marker against missing outputs or premature completion."""
    if not state or workspace is None:
        return state, []
    declared = list(outputs or [])
    if not declared:
        return state, []
    if not (state.get("is_final") or state.get("status") == "completed"):
        return state, []

    from ..storage.scanner import collect_declared_outputs, required_issues

    issues = required_issues(
        collect_declared_outputs(
            Path(workspace),
            declared,
            content_validators=default_content_validators(),
        )
    )
    if not issues:
        terminal_stage = terminal_stage or _declared_terminal_stage(declared)
        if terminal_stage is None or state.get("stage_id") == terminal_stage:
            return state, []

        stage_id = state.get("stage_id") or "<missing>"
        demoted = _retry_blocked_state(state)
        demoted["blocking_reason"] = f"invalid_terminal_stage:{stage_id}"
        return demoted, [(stage_id, "terminal_stage_not_allowed")]

    demoted = _retry_blocked_state(state)
    demoted["blocking_reason"] = "missing_required_output:" + ",".join(
        n for n, _ in issues
    )
    return demoted, issues


def demote_gate_state_if_stage_outputs_missing(
    state: dict | None,
    workspace: str | Path | None,
    outputs: Iterable[Any] | None,
) -> tuple[dict | None, list[tuple[str, str]]]:
    """Guard a per-step gate against the step's deliverables being unwritten."""
    if not state or workspace is None:
        return state, []
    stage_id = state.get("stage_id")
    if not stage_id:
        return state, []
    if state.get("is_final") or state.get("status") not in _GATE_WAITING_STATUSES:
        return state, []
    stage_outputs = [
        o for o in (outputs or []) if getattr(o, "stage", None) == stage_id
    ]
    if not stage_outputs:
        return state, []

    from ..storage.scanner import collect_declared_outputs, required_issues

    issues = required_issues(
        collect_declared_outputs(
            Path(workspace),
            stage_outputs,
            content_validators=default_content_validators(),
        )
    )
    if not issues:
        return state, []

    demoted = _retry_blocked_state(state)
    demoted["blocking_reason"] = "missing_stage_output:" + ",".join(
        n for n, _ in issues
    )
    return demoted, issues


def _declared_terminal_stage(outputs: Iterable[Any]) -> str | None:
    """Infer the only stage allowed to emit ``status=completed``."""
    terminal_stage: str | None = None
    for output in outputs:
        if getattr(output, "required", True) is False:
            continue
        stage = getattr(output, "stage", None)
        if stage:
            terminal_stage = stage
    return terminal_stage


def _retry_blocked_state(state: dict) -> dict:
    demoted = dict(state)
    demoted["status"] = "blocked"
    demoted["is_final"] = False
    demoted["user_action_required"] = "retry"
    demoted["gate_id"] = None
    return demoted
