"""Manifest-declared output retry for batch and stream turns."""

from __future__ import annotations

from pathlib import Path

from claude_agent_sdk import ClaudeSDKClient

from _logging import get_logger
from security import get_audit_logger

from .. import csip
from ..chat import collect_turn
from ..storage.scanner import collect_declared_outputs, required_issues
from . import output_contract
from .content_validators import default_content_validators
from .stream_classify import (
    demote_gate_state_if_stage_outputs_missing,
    demote_terminal_state_if_outputs_missing,
)

logger = get_logger("api.runner")
_audit = get_audit_logger()


def _sum_opt(a, b):
    if a is None and b is None:
        return None
    return (a or 0) + (b or 0)


async def collect_with_outputs_retry(
    client: ClaudeSDKClient,
    catalog: csip.StageCatalog,
    workspace: Path | None,
    *,
    timeout: int,
    on_sdk_session_id=None,
    prior_output_block_count: int = 0,
) -> dict:
    """Wrap ``collect_turn`` with one corrective retry for declared outputs."""

    turn = await collect_turn(
        client,
        catalog,
        timeout=timeout,
        on_sdk_session_id=on_sdk_session_id,
    )
    if not catalog.outputs or workspace is None:
        return turn
    if not turn.get("done"):
        demoted_state, gate_issues = demote_gate_state_if_stage_outputs_missing(
            turn.get("session_state"), workspace, catalog.outputs
        )
        if gate_issues:
            logger.warning(
                "[outputs-gate] step-gate state demoted to blocked - "
                "required output(s) missing: %s",
                [f"{name}:{reason}" for name, reason in gate_issues],
            )
            turn = dict(turn)
            turn["session_state"] = demoted_state
            turn["warnings"] = [
                f"missing_stage_output:{name}" for name, _ in gate_issues
            ]
        return turn

    issues = required_issues(
        collect_declared_outputs(
            workspace,
            list(catalog.outputs),
            content_validators=default_content_validators(),
        )
    )
    if not issues:
        return turn

    logger.info(
        "[outputs-retry] nudging LLM - %d required output(s) failed: %s",
        len(issues),
        [f"{name}:{reason}" for name, reason in issues],
    )
    _audit.warning(
        "MANIFEST_RETRY workspace=%s issues=%s",
        workspace,
        [(name, reason) for name, reason in issues],
    )
    await client.query(
        output_contract.build_outputs_retry_prompt(
            issues,
            workspace,
            terminal_stage=catalog.terminal_stage_id,
        )
    )
    retry = await collect_turn(
        client,
        catalog,
        timeout=min(timeout, output_contract.OUTPUTS_RETRY_TIMEOUT_CAP),
        allow_retry=False,
    )

    merged = dict(turn)
    if retry.get("message"):
        merged["message"] = retry["message"]
    merged["duration_ms"] = _sum_opt(turn.get("duration_ms"), retry.get("duration_ms"))
    merged["cost_usd"] = _sum_opt(turn.get("cost_usd"), retry.get("cost_usd"))

    retry_state = retry.get("session_state") or {}
    if retry_state.get("status") == "completed":
        merged["session_state"] = retry_state
        merged["done"] = True

    demoted_state, issues_after = demote_terminal_state_if_outputs_missing(
        merged.get("session_state"),
        workspace,
        catalog.outputs,
        terminal_stage=catalog.terminal_stage_id,
    )
    if issues_after:
        logger.warning(
            "[outputs-retry-result] outcome=degraded surviving=%s",
            [f"{name}:{reason}" for name, reason in issues_after],
        )
        _audit.warning(
            "MANIFEST_DEGRADED workspace=%s issues=%s",
            workspace,
            [(name, reason) for name, reason in issues_after],
        )
        surviving = "、".join(name for name, _ in issues_after)
        final_demoted = dict(demoted_state or {})
        block_count = output_contract.apply_output_block_escalation(
            final_demoted, prior_output_block_count
        )
        if final_demoted.get("user_action_required") == "manual_intervention":
            msg = (
                f"⚠️ 报告已连续 {block_count} 次未按声明文件名落盘（缺：{surviving}）。"
                "平台已停止自动重试，请人工检查 output/ 目录后重新操作。"
            )
        else:
            msg = (
                f"⚠️ 工作流未完成：声明的必填最终交付物还没写进 output/（缺：{surviving}）。"
                "请回复「重新生成报告」，我会按声明的文件名把母版报告补齐后再交付。"
            )
        merged["session_state"] = final_demoted
        merged["done"] = False
        merged["warnings"] = [
            f"missing_required_output:{name}" for name, _ in issues_after
        ]
        merged["message"] = msg
    else:
        logger.info(
            "[outputs-retry-result] outcome=resolved required=%d",
            len(issues),
        )
    return merged
