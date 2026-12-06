"""End-of-turn publish helpers for the SSE producers.

Extracted from ``stream.py`` as part of the P2.1 split. Three helpers
share the same surface — they publish on the producer's channel(s) and
do not own SDK / pool state — so they collect here to keep ``stream.py``
focused on lifecycle orchestration.

- :func:`_publish_done_trailers` — emits ``warnings`` + ``summary`` after
  a turn lands ``done=true`` (workflow complete).
- :func:`_publish_resources_mid_turn` — emits ``warnings`` + resources
  list on a NON-final turn so a report written at a gate is viewable
  before the workflow finishes.
- :func:`_publish_terminal_error` — emits ``event: error`` on both
  channels and returns a tuple the caller uses to decide ``close_reason``.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import config
from _logging import get_logger
from _request_usage import RequestUsage
from security import PromptInjectionError, find_missing_kb_files

from .. import csip, sessions, storage
from .. import sse_protocol as proto

logger = get_logger("api.runner")


async def _publish_request_end_and_done(
    *,
    main_channel,
    request_usage: RequestUsage,
    terminal_reason: str,
) -> None:
    """Publish the ``request_end`` + ``done`` pair signalling turn completion
    on the SSE wire, then log ``[stream-terminal-reason]`` for ops grep.

    The two SSE frames + the log line always fire together at the producer's
    success exit, so the trio lives in one helper. ``terminal_reason`` is
    the classifier output (see :mod:`stream_classify`).
    """
    await main_channel.publish(
        {
            "event": proto.EVENT_REQUEST_END,
            "data": {"total_tokens": request_usage.to_dict()},
        }
    )
    # Carry the platform's terminal classification on the ``done`` event
    # so SSE consumers can branch UI without reconstructing the decision
    # from the prior ``state`` event + retry logs. Backwards compat:
    # older clients treating ``done`` as a bare lifecycle frame ignore
    # the new field.
    await main_channel.publish(
        {
            "event": proto.EVENT_DONE,
            "data": {"terminal_reason": terminal_reason},
        }
    )
    logger.info("[stream-terminal-reason] %s", terminal_reason)


async def _publish_turn_completion(
    *,
    session_id: str,
    workspace,
    accumulated_text: list[str],
    raw_text_sink: list[str],
    catalog: csip.StageCatalog,
    main_channel,
    request_usage: RequestUsage,
    terminal_reason: str,
    done_flag: bool,
    model: str | None,
) -> None:
    """End-of-turn fan-out: done trailer (if final) OR mid-turn resources
    (if not), then the ``request_end`` + ``done`` pair.

    Shared by both SSE producers. The only inter-producer difference was
    where the ``model`` label comes from (continued-chat reads
    ``meta["model"]``, new-session reads ``getattr(options, "model", None)``),
    so callers resolve that themselves and pass it in. Keeps the
    end-of-turn sequencing — done branch vs mid-turn branch and the
    always-fired request_end/done pair — in one place so a future change
    only edits one spot.
    """
    if done_flag:
        turn_message = await _publish_done_trailers(
            session_id=session_id,
            workspace=workspace,
            accumulated_text=accumulated_text,
            raw_text_sink=raw_text_sink,
            catalog=catalog,
            main_channel=main_channel,
            model=model,
        )
    else:
        turn_message = ""
        # Mid-workflow turn (e.g. report written at Stage 6, paused at
        # the report-confirm gate): register + push resources so the
        # result panel shows the file now, not only after done.
        await _publish_resources_mid_turn(
            session_id=session_id,
            workspace=workspace,
            catalog=catalog,
            main_channel=main_channel,
        )
    # Persist a per-turn checkpoint for both final and non-final streaming
    # turns. Recovery consumers use turn_seq + total_tokens to dedupe and
    # account a completed turn after a backend restart; final turns also carry
    # the clean summary text for poll-after-restart.
    await sessions.record_turn_result(session_id, turn_message, request_usage.to_dict())
    await _publish_request_end_and_done(
        main_channel=main_channel,
        request_usage=request_usage,
        terminal_reason=terminal_reason,
    )


async def _publish_done_trailers(
    *,
    session_id: str,
    workspace: str | Path,
    accumulated_text: list[str],
    raw_text_sink: list[str],
    catalog: csip.StageCatalog,
    main_channel,
    model: str | None,
) -> str:
    """Run save_result + grounding + clean_summary; publish warnings + summary
    + done frames on ``main_channel``. Called only when the turn ended with
    ``done=true``."""
    from ..chat.summary import generate_clean_summary

    raw_text = "\n".join(accumulated_text).strip()
    workspace_str = str(workspace)
    sanitized_text, save_summary = storage.save_result(
        session_id,
        raw_text,
        workspace_dir=workspace_str,
        outputs=list(catalog.outputs),
    )
    warnings = [f"missing_required_output:{n}" for n in save_summary.missing_required]
    missing_kb = find_missing_kb_files(
        "\n".join(raw_text_sink),
        workspace_str,
    )
    warnings.extend(f"missing_kb_file:{p}" for p in missing_kb)
    resources = storage.list_session_resources(session_id)
    await main_channel.publish(
        {
            "event": proto.EVENT_WARNINGS,
            "data": {"warnings": warnings, "resources": resources},
        }
    )
    if sanitized_text:
        summary_text = await generate_clean_summary(sanitized_text, model=model)
    else:
        if resources:
            files = ", ".join(r["filename"] for r in resources)
            summary_text = f"工作流已完成。产出文件：{files}。"
        else:
            summary_text = "工作流已完成。"
    await main_channel.publish(
        {
            "event": proto.EVENT_SUMMARY,
            "data": {"summary": summary_text},
        }
    )
    return summary_text


async def _publish_resources_mid_turn(
    *,
    session_id: str,
    workspace: str | Path,
    catalog: csip.StageCatalog,
    main_channel,
) -> None:
    """Register output/ deliverables and push a ``warnings``/``resources`` frame
    on a NON-final turn.

    Deliverables are written mid-workflow (the orchestrator writes its report
    at Stage 6, then pauses at the report-confirm gate) but ``_publish_done_
    trailers`` only runs at ``done=true`` — so the client had no resources to
    show until the whole workflow completed, even though the report was on disk
    and the model said so. Run the same manifest registration each turn so the
    result panel populates as soon as the file exists. The clean summary stays
    a done-only trailer; this emits resources only (idempotent UPSERT, so the
    done turn re-registering is harmless).
    """
    if not catalog.outputs:
        return
    _, save_summary = storage.save_result(
        session_id,
        "",
        workspace_dir=str(workspace),
        outputs=list(catalog.outputs),
    )
    resources = storage.list_session_resources(session_id)
    if not resources:
        return
    warnings = [
        f"missing_required_output:{name}" for name in save_summary.missing_required
    ]
    await main_channel.publish(
        {
            "event": proto.EVENT_WARNINGS,
            "data": {"warnings": warnings, "resources": resources},
        }
    )


async def _publish_terminal_error(
    *,
    exc: BaseException,
    session_id: str,
    log_tag: str,
    main_channel,
    thinking_channel,
) -> tuple[bool, str, str]:
    """Publish ``event: error`` on both channels and return
    ``(is_cancel, code, msg)`` for the caller's cleanup branch."""
    is_cancel = isinstance(exc, asyncio.CancelledError)
    # ``content_policy`` is a distinct terminal code so the frontend can stop
    # the SSE silent-retry loop and surface a clear "请求未通过内容审核" toast
    # instead of looking like a transient outage. The message text stays
    # generic — never echo the matched keyword (see _UNTRUSTED_DATA_ANCHOR).
    if isinstance(exc, PromptInjectionError):
        code = proto.ERRCODE_CONTENT_POLICY
        # Message authoritatively lives on the exception (guard.py:616) —
        # don't duplicate the literal here.
        msg = str(exc)
    elif isinstance(exc, config.UpstreamOptionError):
        # Caller requested an upstream label the project doesn't allow — a
        # request error, not a transient outage. Distinct non-retryable code so
        # the frontend stops the SSE retry loop (mirrors the sync path's HTTP
        # 400 fail-loud). Message is on the exception (no keyword echo concern).
        code = proto.ERRCODE_INVALID_UPSTREAM
        msg = str(exc)
    elif is_cancel:
        code = proto.ERRCODE_INTERRUPTED
        msg = "Turn interrupted"
    else:
        code = proto.ERRCODE_STREAM_FAILED
        msg = "Service temporarily unavailable. Please retry."
    logger.warning("[%s] %s for session=%s: %r", log_tag, code, session_id, exc)
    # Mirror the batch path's ``[turn-failed]`` so dashboards can count
    # SDK-failing turns across batch + SSE with one query. Distinguish
    # interrupted (user/watchdog cancel) and content-policy rejection
    # (audited separately via INJECTION_REJECTED) from real SDK failure
    # so we don't false-positive on intentional cancels.
    if not is_cancel and not isinstance(
        exc, (PromptInjectionError, config.UpstreamOptionError)
    ):
        logger.warning(
            "[turn-failed] stream path type=%s exc=%r",
            type(exc).__name__,
            exc,
        )
    for ch in (main_channel, thinking_channel):
        try:
            await ch.publish(
                {
                    "event": proto.EVENT_ERROR,
                    "data": {"code": code, "message": msg},
                }
            )
        except Exception:  # nosec — channel may already be closed
            pass
    return is_cancel, code, msg
