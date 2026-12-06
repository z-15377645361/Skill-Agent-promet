"""SDK client acquisition + orphan-resume self-heal + per-turn drain.

Extracted from ``stream.py`` as part of the P2.1 split:

- :func:`_acquire_stream_client` — shared cold/warm path for fetching a
  ``ClaudeSDKClient`` from the pool or creating a fresh one.
- :func:`_is_orphan_resume_error` + ``_ORPHAN_RESUME_RE`` — detect the
  ``claude --resume <stale-uuid>`` exit-1 failure mode so the producer
  can self-heal by retrying without ``--resume``.
- :func:`_drive_stream_turn` — drain one SDK turn (incl. one CSIP retry
  on missing marker), publish channel events, return a tuple summarising
  the turn for the producer.
"""

from __future__ import annotations

import re
import time

from claude_agent_sdk import ClaudeSDKClient
from claude_agent_sdk._errors import ProcessError

from _logging import get_logger
from api import sdk_stderr

from .. import csip
from .. import sse_protocol as proto
from ..chat.marker_retry import RETRY_NUDGE
from . import pool as pool
from .stream_classify import classify_terminal_reason
from .stream_output_gate import (
    gate_initial_state_event,
    gate_retry_terminal_state_event,
)
from .stream_turn_fold import StreamTurnEndState

logger = get_logger("api.runner")


# ---------------------------------------------------------------------------
# Orphan resume-id detection
# ---------------------------------------------------------------------------

# Stderr signature emitted by the bundled ``claude`` CLI when ``--resume <id>``
# points at a jsonl file that no longer exists. Triggered most commonly when
# the container's overlay layer was wiped (``podman rm``) before
# ``/root/.claude/projects`` was persisted to a host volume — the platform
# SQLite ``sessions.sdk_session_id`` survives the wipe but its target jsonl
# does not, so the next resume attempt exits 1. After the deploy script
# learns to mount ``claude-projects/`` this stops happening for new sessions,
# but pre-existing orphans + cross-machine migrations still need the
# self-heal path here.
_ORPHAN_RESUME_RE = re.compile(r"No conversation found with session ID:")


def _is_orphan_resume_error(session_id: str, exc: BaseException) -> bool:
    """True iff ``exc`` looks like ``claude --resume <stale-uuid>`` exit 1.

    The SDK transport hardcodes ``ProcessError.stderr="Check stderr output
    for details"`` (subprocess_cli.py:705), so the captured per-line stderr
    buffer (``api.sdk_stderr.recent_sdk_stderr``) is the only reliable signal —
    inspecting ``exc.stderr`` would always miss.
    """
    if not isinstance(exc, ProcessError):
        return False
    if getattr(exc, "exit_code", None) != 1:
        return False
    for line in sdk_stderr.recent_sdk_stderr(session_id):
        if _ORPHAN_RESUME_RE.search(line):
            return True
    return False


# ---------------------------------------------------------------------------
# Client acquisition (shared between both producers)
# ---------------------------------------------------------------------------


async def _acquire_stream_client(
    session_id: str,
    options,
) -> tuple[ClaudeSDKClient, bool]:
    """Return (client, came_from_pool). Cold path on miss.

    Emits ``[pool-hit]`` / ``[pool-miss]`` matching the batch path so the
    SSE path's hit ratio shows up on the same dashboard query.
    """
    cached = pool.get_cached(session_id)
    if cached is not None:
        logger.info("[pool-hit] session=%s", session_id)
        return cached, True
    logger.info("[pool-miss] session=%s", session_id)
    client = ClaudeSDKClient(options=options)
    await client.connect()
    return client, False


# ---------------------------------------------------------------------------
# Per-turn drain
# ---------------------------------------------------------------------------


async def _drive_stream_turn(
    *,
    session_id: str,
    client: ClaudeSDKClient,
    catalog: csip.StageCatalog,
    workspace: str | None,
    timeout: int,
    lang: str,
    main_channel,
    thinking_channel,
    phase_state: dict,
    raw_text_sink: list[str],
    prior_output_block_count: int = 0,
) -> tuple[bool, list[str], dict | None, int | None, float | None, str | None, str]:
    """Drain ``stream_events.stream_turn`` into channels, return summary state.

    Returns: ``(done_flag, accumulated_text, session_state, duration_ms,
    cost_usd, sdk_session_id, terminal_reason)``. ``session_state`` is only
    populated when a ``state`` event flows through (i.e. the marker parsed
    successfully). ``terminal_reason`` is one of the values listed at
    :func:`stream_classify.classify_terminal_reason` and is also used by
    this function to decide whether to publish ``event:error
    code=csip_invalid_marker`` (only when
    ``terminal_reason == "invalid_marker"``).

    Logs (parity with the batch ``@timed("turn")`` path so a single grep
    of agent.log answers "how long did each stream-mode turn take?" and
    "did each turn emit a clean CSIP marker?"):

    - ``[turn] start`` / ``[turn] end duration_ms=NNN`` around the drain
    - ``[csip-structured] status=... stage_id=... gate_id=...`` once a
      ``state`` event arrives, OR ``[csip-no-marker]`` if the turn
      finishes without one **and** the retry below also failed. The
      stream path now mirrors batch ``collect_turn`` TD-006: missing
      marker → send ``RETRY_NUDGE`` → re-drive ``stream_turn`` once →
      capture state from the retry (events NOT republished to the wire).
      Retry-only frames are logged via ``[csip-stream-retry]`` and
      ``[csip-stream-retry-result]`` for ops greppability.
    """
    from _request_timing import record_stage as _record_stage

    from ..chat import stream_events

    accumulated_text: list[str] = []
    turn_end_state = StreamTurnEndState()
    # Set when the outputs-gate demotes a workflow-complete state because a
    # required declared output is missing — forces done_flag False at return
    # so the SSE fan-out takes the mid-turn (non-final) branch.
    outputs_gate_blocked = False
    # A terminal workflow-complete turn whose required declared output is
    # missing: stash the issues + demoted state so the post-drain outputs-retry
    # can give the model ONE corrective nudge (parity with the batch path's
    # collect_with_outputs_retry) before we hand a blocked state back. The
    # blocked ``state`` event is *deferred* (held, not published) so a retry
    # that recovers the file lets the client jump straight to final, never
    # flapping blocked→final.
    pending_outputs_issues: list[tuple[str, str]] | None = None
    pending_terminal_state: dict | None = None
    pending_demoted_state: dict | None = None
    session_state: dict | None = None
    csip_logged = False
    # Track whether *any* turn (initial or retry) produced a malformed-but-
    # recognisable marker. Distinguishes "no marker emitted" (model didn't
    # try) from "marker shape broken" (model tried, got syntax wrong). The
    # latter escalates to a ``csip_invalid_marker`` error event below; the
    # former falls through to ``terminal_reason=ambiguous``.

    turn_started_at = time.monotonic()
    logger.info("[turn] start")
    first_msg_at: float | None = None
    first_thinking_at: float | None = None
    first_text_at: float | None = None
    first_tool_at: float | None = None

    # Early-bind durability hook: persist sdk_session_id the moment the SDK
    # emits it (first message), not at turn_end — so a FIRST streaming turn
    # (``/start/stream``) interrupted by a restart is resumable instead of
    # downgraded to ``error``. Lazy sessions import mirrors the ``stream_events``
    # import below (avoids a module-load cycle through the runner package).
    async def _early_bind(sdk_sid: str) -> None:
        from .. import sessions

        await sessions.bind_sdk_session(session_id, sdk_sid)

    try:
        async for ch, evt in stream_events.stream_turn(
            client,
            catalog,
            timeout=timeout,
            lang=lang,
            raw_text_sink=raw_text_sink,
            on_sdk_session_id=_early_bind,
        ):
            if ch == "main":
                event = evt["event"]
                data = evt["data"]
                skip_publish = False
                # Outputs gate (BEFORE publish): a ``state`` event is the
                # authoritative workflow-lock signal the moment it hits the
                # wire — datavibe mirrors resources + locks on ``is_final``.
                # So a workflow-complete marker whose required declared output
                # is still missing must be demoted to ``blocked`` here, not at
                # post-drain classification (by then the client already saw
                # ``is_final=true`` and there's no un-sending it). Demoting the
                # event in place keeps ``session_state`` + the wire consistent.
                if event == proto.EVENT_STATE:
                    gate_decision = gate_initial_state_event(
                        dict(data),
                        workspace,
                        catalog.outputs,
                        terminal_stage=catalog.terminal_stage_id,
                    )
                    if gate_decision.pending_terminal_issues is not None:
                        # Workflow claims complete but a required declared output
                        # is missing. Don't publish the blocked state yet:
                        # defer it and let the post-drain outputs-retry nudge
                        # the model (most misses are a mis-named file it can
                        # rename in one shot).
                        pending_outputs_issues = gate_decision.pending_terminal_issues
                        pending_terminal_state = gate_decision.pending_terminal_state
                        pending_demoted_state = gate_decision.pending_demoted_state
                        skip_publish = not gate_decision.publish
                    else:
                        # Not terminal (or terminal & complete) — try the
                        # per-step gate guard: an intermediate file tagged for the
                        # stage this turn is pausing at must be on disk before the
                        # gate reaches the client. Per-step gates hand back to the
                        # user regardless, so (mirroring batch) they demote in
                        # place without a nudge.
                        if gate_decision.stage_gate_issues:
                            outputs_gate_blocked = (
                                outputs_gate_blocked
                                or gate_decision.outputs_gate_blocked
                            )
                            data = gate_decision.data
                            evt = {"event": proto.EVENT_STATE, "data": data}
                            logger.warning(
                                "[outputs-gate] step-gate state demoted to "
                                "blocked — required output(s) missing: %s",
                                [
                                    f"{n}:{r}"
                                    for n, r in gate_decision.stage_gate_issues
                                ],
                            )
                if not skip_publish:
                    await main_channel.publish(evt)
                phase_state["last_event_at"] = time.monotonic()
                # Latency profiling: `turn_start` is synthesised by
                # stream_events before the SDK drain begins, so anything
                # else on the main channel is the first SDK-sourced event.
                if event != proto.EVENT_TURN_START and first_msg_at is None:
                    first_msg_at = time.monotonic()
                    logger.info(
                        "[sdk-latency] first_msg after %.0fms (event=%s)",
                        (first_msg_at - turn_started_at) * 1000,
                        event,
                    )
                if event == proto.EVENT_PHASE:
                    phase_state["current"] = data.get("phase") or phase_state["current"]
                elif event == proto.EVENT_TEXT_CHUNK:
                    if first_text_at is None:
                        first_text_at = time.monotonic()
                        logger.info(
                            "[sdk-latency] first_text after %.0fms",
                            (first_text_at - turn_started_at) * 1000,
                        )
                    accumulated_text.append(data.get("text", ""))
                elif event in (
                    proto.EVENT_TOOL_PROGRESS,
                    proto.EVENT_TOOL_PROGRESS_DONE,
                ):
                    if first_tool_at is None and event == proto.EVENT_TOOL_PROGRESS:
                        first_tool_at = time.monotonic()
                        logger.info(
                            "[sdk-latency] first_tool after %.0fms (tool=%s)",
                            (first_tool_at - turn_started_at) * 1000,
                            data.get("name") or data.get("tool") or "?",
                        )
                elif event == proto.EVENT_STATE:
                    session_state = dict(data)
                    # Mirror api.chat.turn._build_turn_dict so log queries
                    # joining stream + batch sessions don't need two greps.
                    logger.info(
                        "[csip-structured] status=%s stage_id=%s gate_id=%s",
                        data.get("status"),
                        data.get("stage_id"),
                        data.get("gate_id"),
                    )
                    csip_logged = True
                elif event == proto.EVENT_TURN_END:
                    turn_end_state.apply_primary_turn_end(data)
            else:  # thinking
                if (
                    first_thinking_at is None
                    and evt.get("event") == proto.EVENT_THINKING_DELTA
                ):
                    first_thinking_at = time.monotonic()
                    logger.info(
                        "[sdk-latency] first_thinking after %.0fms",
                        (first_thinking_at - turn_started_at) * 1000,
                    )
                    if first_msg_at is None:
                        first_msg_at = first_thinking_at
                        logger.info(
                            "[sdk-latency] first_msg after %.0fms (event=thinking_delta)",
                            (first_msg_at - turn_started_at) * 1000,
                        )
                await thinking_channel.publish(evt)

        # If the turn drained cleanly without a CSIP marker, send one nudge
        # and re-drive ``stream_turn`` against the same client. Matches the
        # batch path's TD-006 retry (see ``chat/turn.py:collect_turn``) so
        # the protocol contract in docs/02 §4.2 ("retry once, then fall back
        # to unstructured") holds across batch + stream. Retry events are
        # NOT republished to the wire — the client already saw one complete
        # turn; the retry is a purely internal patch to recover the missing
        # marker. Bounded to one attempt; cost/duration get merged. Discovered
        # by 2026-05-13 chaos run O3 — workflow stalls at stage transitions
        # when model forgets the marker.
        if not csip_logged:
            logger.info("[csip-stream-retry] no marker — nudging LLM")
            retry_started_at = time.monotonic()
            try:
                await client.query(RETRY_NUDGE)
                async for ch, evt in stream_events.stream_turn(
                    client,
                    catalog,
                    timeout=timeout,
                    lang=lang,
                    raw_text_sink=None,  # retry should emit only the marker; don't pollute outer sink
                ):
                    if ch != "main":
                        continue
                    event = evt["event"]
                    data = evt["data"]
                    if event == proto.EVENT_STATE:
                        # Same outputs gate as the main drain — the retry's
                        # recovered marker is equally authoritative on the wire.
                        retry_gate = gate_retry_terminal_state_event(
                            dict(data),
                            workspace,
                            catalog.outputs,
                            terminal_stage=catalog.terminal_stage_id,
                        )
                        if retry_gate.pending_terminal_issues:
                            outputs_gate_blocked = (
                                outputs_gate_blocked or retry_gate.outputs_gate_blocked
                            )
                            data = retry_gate.data
                            evt = {"event": proto.EVENT_STATE, "data": data}
                            logger.warning(
                                "[outputs-gate] (retry) workflow-complete demoted to "
                                "blocked — required output(s) missing: %s",
                                [
                                    f"{n}:{r}"
                                    for n, r in retry_gate.pending_terminal_issues
                                ],
                            )
                        session_state = dict(data)
                        # Republish ONLY the recovered ``state`` event (not the
                        # retry's text/thinking — those would duplicate prose the
                        # client already saw). The ``state`` marker is the
                        # authoritative workflow signal: it carries ``is_final`` /
                        # ``gate_id`` that clients gate on (datavibe mirrors
                        # resources + locks the session on ``is_final``). The
                        # initial drain emitted no ``state`` event (that's why we
                        # entered the retry), so this is the turn's first and only
                        # one — no double-handling. Without this, ``terminal_reason``
                        # (computed from ``session_state`` below) says
                        # ``workflow_complete`` while the wire never carried
                        # ``is_final=True`` → client never observes completion.
                        await main_channel.publish(evt)
                        logger.info(
                            "[csip-structured] status=%s stage_id=%s gate_id=%s (after retry)",
                            data.get("status"),
                            data.get("stage_id"),
                            data.get("gate_id"),
                        )
                        csip_logged = True
                    elif event == proto.EVENT_TURN_END:
                        turn_end_state.merge_retry_turn_end(data)
            except Exception as exc:
                # Retry failure shouldn't break the outer ``finally`` book-
                # keeping — keep the original turn's data and let the
                # csip-no-marker line fire as before.
                logger.warning("[csip-stream-retry] failed: %s", exc)
            retry_duration_ms = (time.monotonic() - retry_started_at) * 1000
            logger.info(
                "[csip-stream-retry-result] outcome=%s retry_duration_ms=%.0f",
                "success" if csip_logged else "still_no_marker",
                retry_duration_ms,
            )

        # Outputs-retry: the terminal turn claimed complete but a required
        # declared output was missing (its blocked state was deferred above,
        # not yet on the wire). Give the model ONE corrective nudge — the same
        # ``[平台校验]`` prompt the batch path uses, which lists the files now in
        # ``output/`` so a mis-named report can be *renamed* rather than
        # regenerated — and re-drive once. Closes the SSE/batch asymmetry where
        # stream mode (datavibe) only demoted and stranded the user to re-prompt
        # by hand. Generic across skills: keys off ``catalog.outputs``, not any
        # one skill. Bounded to one attempt; if the file is still missing after
        # the nudge we publish the deferred blocked state so the workflow never
        # locks as complete with a required deliverable absent.
        if pending_outputs_issues is not None:
            from .stream_outputs_retry import run_stream_outputs_retry

            retry_outcome = await run_stream_outputs_retry(
                client=client,
                catalog=catalog,
                workspace=workspace,
                timeout=timeout,
                lang=lang,
                main_channel=main_channel,
                accumulated_text=accumulated_text,
                raw_text_sink=raw_text_sink,
                turn_end_state=turn_end_state,
                pending_outputs_issues=pending_outputs_issues,
                pending_terminal_state=pending_terminal_state,
                pending_demoted_state=pending_demoted_state,
                prior_output_block_count=prior_output_block_count,
            )
            outputs_gate_blocked = (
                outputs_gate_blocked or retry_outcome.outputs_gate_blocked
            )
            session_state = retry_outcome.session_state
    finally:
        # Emit even on cancellation / exception so partial-turn audits
        # still see *something*. The duration is wall-clock for the
        # drive call; the SDK's own ``duration_ms`` (if any) lands in
        # ``turn_end`` and is captured separately above.
        #
        # ``no-marker`` (vs the batch path's ``unstructured``) reflects
        # the fallback after retry above also failed — same semantics as
        # batch's ``[csip-unstructured]``. The retry block bridges them so
        # the line now fires only when the model truly refuses to emit a
        # marker despite the nudge.
        if not csip_logged:
            logger.info(
                "[csip-no-marker] turn ended without CSIP marker (retry attempted, still missing)"
            )
        # Wall-clock turn duration measured at the platform — distinct from
        # the SDK-self-reported ``duration_ms`` captured around line 518 from
        # the result message. Both end up under the spec-mandated output field
        # name ``duration_ms=`` but they describe different things; named
        # explicitly here to avoid the shadow.
        turn_wall_ms = (time.monotonic() - turn_started_at) * 1000

        def _fmt(t: float | None) -> str:
            return f"{(t - turn_started_at) * 1000:.0f}" if t is not None else "n/a"

        logger.info(
            "[sdk-latency] summary first_msg=%sms first_thinking=%sms first_text=%sms first_tool=%sms total=%.0fms",
            _fmt(first_msg_at),
            _fmt(first_thinking_at),
            _fmt(first_text_at),
            _fmt(first_tool_at),
            turn_wall_ms,
        )
        logger.info("[turn] end duration_ms=%.0f", turn_wall_ms)
        # Feed the request-timing accumulator so the SSE path's
        # ``[request-summary]`` line lists ``turn_ms`` the same way the
        # batch path does (which gets it for free via ``@timed("turn")``).
        _record_stage("turn", turn_wall_ms)

    # The outputs gate demoted a workflow-complete state: ``done_flag`` came
    # from the ``turn_end`` event (the model's status=completed) independently
    # of ``session_state``, so force it False here too. This routes the SSE
    # fan-out through the mid-turn branch (resources + missing_required warning,
    # no done trailers) and ``terminal_reason`` below reads the demoted state.
    if outputs_gate_blocked:
        turn_end_state.done_flag = False

    terminal_reason = classify_terminal_reason(
        session_state, turn_end_state.saw_invalid_marker
    )
    if terminal_reason == "invalid_marker":
        # The model emitted a marker the regex matched but vocabulary /
        # gate validation rejected (e.g. ``status=waiting_for_choice``
        # with no ``gate=<id>``). Retry produced the same error. Surface
        # to the client as a hard ``csip_invalid_marker`` error rather
        # than the soft ``done`` path — the workflow state is genuinely
        # unknown and any client UI that pretends otherwise (showing
        # "still thinking" or "completed") misleads the user. Backend
        # translator short-circuits its loop on ``error``, so the
        # subsequent ``request_end`` / ``done`` from the producer never
        # double-handle for this case.
        logger.warning(
            "[csip-invalid-marker] turn ended with malformed marker; "
            "publishing csip_invalid_marker error event"
        )
        try:
            await main_channel.publish(
                {
                    "event": proto.EVENT_ERROR,
                    "data": {
                        "code": proto.ERRCODE_CSIP_INVALID_MARKER,
                        "message": "模型这次没有返回有效的工作流状态，当前轮次已停止。请重新发送，或换一种说法再试。",
                    },
                }
            )
        except Exception:  # nosec — channel may be closed mid-publish
            pass

    return (
        turn_end_state.done_flag,
        accumulated_text,
        session_state,
        turn_end_state.duration_ms,
        turn_end_state.cost_usd,
        turn_end_state.sdk_returned,
        terminal_reason,
    )
