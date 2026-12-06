"""Outputs retry orchestration for streaming turns."""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from claude_agent_sdk import ClaudeSDKClient

from _logging import get_logger

from .. import csip
from .. import sse_protocol as proto
from ..chat import stream_events
from .output_contract import (
    OUTPUTS_RETRY_TIMEOUT_CAP,
    apply_output_block_escalation,
    build_outputs_retry_prompt,
)
from .stream_classify import demote_terminal_state_if_outputs_missing
from .stream_turn_fold import StreamTurnEndState

logger = get_logger("api.runner")


@dataclass(frozen=True)
class StreamOutputsRetryOutcome:
    session_state: dict | None
    outputs_gate_blocked: bool


async def run_stream_outputs_retry(
    *,
    client: ClaudeSDKClient,
    catalog: csip.StageCatalog,
    workspace: str | Path | None,
    timeout: int,
    lang: str,
    main_channel: Any,
    accumulated_text: list[str],
    raw_text_sink: list[str],
    turn_end_state: StreamTurnEndState,
    pending_outputs_issues: list[tuple[str, str]],
    pending_terminal_state: dict | None,
    pending_demoted_state: dict | None,
    prior_output_block_count: int,
) -> StreamOutputsRetryOutcome:
    """Give a terminal stream turn one corrective nudge for missing outputs."""

    logger.info(
        "[outputs-stream-retry] nudging LLM — %d required output(s) failed: %s",
        len(pending_outputs_issues),
        [f"{n}:{r}" for n, r in pending_outputs_issues],
    )
    retry_started_at = time.monotonic()
    recovered_state: dict | None = None
    outputs_gate_blocked = False
    try:
        await client.query(
            build_outputs_retry_prompt(
                pending_outputs_issues,
                Path(workspace) if workspace else None,
                terminal_stage=catalog.terminal_stage_id,
            )
        )
        async for ch, evt in stream_events.stream_turn(
            client,
            catalog,
            timeout=min(timeout, OUTPUTS_RETRY_TIMEOUT_CAP),
            lang=lang,
            raw_text_sink=raw_text_sink,
        ):
            if ch != "main":
                continue
            event = evt["event"]
            data = evt["data"]
            if event == proto.EVENT_TEXT_CHUNK:
                accumulated_text.append(data.get("text", ""))
                await main_channel.publish(evt)
            elif event == proto.EVENT_STATE:
                gated, issues_after = demote_terminal_state_if_outputs_missing(
                    dict(data),
                    workspace,
                    catalog.outputs,
                    terminal_stage=catalog.terminal_stage_id,
                )
                if issues_after and gated is not None:
                    outputs_gate_blocked = True
                    apply_output_block_escalation(gated, prior_output_block_count)
                    data = gated
                    evt = {"event": proto.EVENT_STATE, "data": gated}
                    logger.warning(
                        "[outputs-gate] (retry) workflow-complete still "
                        "missing required output(s): %s block_count=%d",
                        [f"{n}:{r}" for n, r in issues_after],
                        gated.get("output_block_count", 0),
                    )
                recovered_state = dict(data)
                await main_channel.publish(evt)
            elif event == proto.EVENT_TURN_END:
                turn_end_state.merge_retry_turn_end(data, promote_done=True)
    except Exception as exc:
        logger.warning("[outputs-stream-retry] failed: %s", exc)
    if recovered_state is None:
        rechecked_state, rechecked_issues = _recheck_markerless_retry_state(
            pending_terminal_state,
            workspace,
            catalog,
        )
        if rechecked_state is not None and not rechecked_issues:
            recovered_state = rechecked_state
            await main_channel.publish(
                {"event": proto.EVENT_STATE, "data": recovered_state}
            )
        else:
            outputs_gate_blocked = True
            demoted_state = (
                rechecked_state
                if rechecked_state is not None and rechecked_issues
                else pending_demoted_state
            )
            if demoted_state is not None:
                apply_output_block_escalation(demoted_state, prior_output_block_count)
                await main_channel.publish(
                    {"event": proto.EVENT_STATE, "data": demoted_state}
                )
            recovered_state = demoted_state
    logger.info(
        "[outputs-stream-retry-result] outcome=%s retry_duration_ms=%.0f",
        "degraded" if outputs_gate_blocked else "resolved",
        (time.monotonic() - retry_started_at) * 1000,
    )
    return StreamOutputsRetryOutcome(
        session_state=recovered_state,
        outputs_gate_blocked=outputs_gate_blocked,
    )


def _recheck_markerless_retry_state(
    pending_terminal_state: dict | None,
    workspace: str | Path | None,
    catalog: csip.StageCatalog,
) -> tuple[dict | None, list[tuple[str, str]] | None]:
    """Re-run the terminal output gate after a markerless retry."""
    if pending_terminal_state is None:
        return None, None
    return demote_terminal_state_if_outputs_missing(
        dict(pending_terminal_state),
        workspace,
        catalog.outputs,
        terminal_stage=catalog.terminal_stage_id,
    )
