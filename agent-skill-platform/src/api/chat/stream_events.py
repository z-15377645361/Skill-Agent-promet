"""Streaming counterpart of ``chat/stream.py::collect_turn``.

Yields ``(channel, event)`` pairs as the SDK turn unfolds:

- ``"main"`` — events for ``/chat/stream`` subscribers (turn_start /
  phase / text_chunk / state / turn_end). Tool-use and tool-result
  blocks are intentionally **not** emitted to the wire — they are
  consumed locally so ``skill_loaded`` tracking and phase transitions
  still work, but operators inspect tool invocations via the audit log
  rather than the SSE stream.
- ``"thinking"`` — events for ``/thinking/stream`` sidecar subscribers
  (thinking_chunk only)

The producer task that consumes ``stream_turn`` is responsible for fan-
out, heartbeat injection on a separate timer, and terminal save_result /
clean_summary work — see ``runner.stream._stream_producer``.

Marker retry: ``stream_turn`` itself stays single-pass and emits
exactly one turn (turn_start → ... → turn_end). The retry that ``batch``
gets via ``collect_turn`` is implemented one level up in
``runner/stream_drive.py:_drive_stream_turn`` — when its drain finishes without
seeing a ``state`` event, it calls ``client.query(RETRY_NUDGE)`` and
re-drives ``stream_turn`` once, this time consuming events internally
(state captured, turn_start/turn_end not republished). This keeps a
single turn boundary on the wire while matching docs/02 §4.2's
"retry once, then fall back to unstructured" contract across paths.
2026-05-13 chaos run O3 motivated lifting this from a known v1 gap.
"""

from __future__ import annotations

import asyncio
import datetime
import os
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeSDKClient,
    RateLimitEvent,
    ResultMessage,
    ServerToolResultBlock,
    ServerToolUseBlock,
    StreamEvent,
    TextBlock,
    ThinkingBlock,
    ToolResultBlock,
    ToolUseBlock,
)

from _load_metrics import bump_boundary_violation, bump_turn
from _logging import (
    current_project,
    current_session,
    current_skill,
    current_upstream,
    get_logger,
    set_model,
)
from _request_usage import record_llm_turn
from api import sse_protocol as proto
from security import (
    StreamingSanitizer,
    get_audit_logger,
    safe_result_message,
    sanitize_text,
    scan_output_patterns,
    scrub_csip_marker_for_thinking,
)

from ..csip import StageCatalog
from ._usage import log_turn_usage
from .marker import (
    count_tools_after_last_report_state as _count_tools_after_last_report_state,
)
from .marker import (
    default_state,
    strip_markers,
)
from .sdk_decode import result_summary, thinking_text
from .state_resolution import resolve_state_channels
from .tool_progress import summarize_tool

logger = get_logger(__name__)

_MAIN = "main"
_THINKING = "thinking"

# Sliding-window size for the text path scrub. Sized to comfortably exceed
# any plausible absolute path the model would reference (PATH_MAX is 4 KiB
# but real ``/Users/...`` references rarely exceed a few hundred chars).
_TEXT_SANITIZER_WINDOW = 1024


# Wall-clock ceiling for a single SDK message when at least one tool call is
# in flight. The per-msg ``wait_for`` in ``stream_turn`` is the deepest
# safety net against a wedged SDK / wedged tool — never disabled, just
# stretched to a value large enough that a legitimate MCP query (KB
# semantic search, long-haul web_fetch) has room to finish.
#
# Decoupled from the project-level ``get_request_timeout`` (which is the
# *idle* ceiling — applied when nothing is running). Tools take longer
# than idle by definition, so collapsing both into one number forced a
# bad tradeoff: small ⇒ truncates legitimate tools, large ⇒ wedged SDK
# takes forever to detect. With a separate constant we get tight idle
# detection (60s–1800s) AND roomy tool ceilings (default 1h).
#
# Override via env ``TOOL_RUNTIME_CEILING_SECONDS`` for skills that
# legitimately run a single MCP call >1h (rare; today's worst-case
# datavibe KB call is ~5–10 min).
_TOOL_RUNTIME_CEILING_SECONDS = int(
    os.environ.get("TOOL_RUNTIME_CEILING_SECONDS", "3600")
)


def _now_iso() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat()


def _chunks(text: str, n: int) -> list[str]:
    if not text:
        return []
    return [text[i : i + n] for i in range(0, len(text), n)]


def _sanitize(raw: str, *, source: str) -> str:
    """Block-granularity sanitize used for thinking content.

    Thinking blocks are not split mid-sentence by the SDK and the sidecar
    optimises for low-latency display, so the cross-block path-leak risk
    that motivates the streaming sanitizer for ``text`` doesn't apply.

    Adds a thinking-only ``[STATE:...]`` redact on top of the standard
    rules — see ``security.sanitize.scrub_csip_marker_for_thinking`` for
    why this isn't in the global ``_RULES`` (batch path's parse_state runs
    after sanitize and would break if the protocol marker got rewritten).
    """
    cleaned = scrub_csip_marker_for_thinking(sanitize_text(raw))
    scan_output_patterns(cleaned, source=source)
    return cleaned


async def stream_turn(
    client: ClaudeSDKClient,
    catalog: StageCatalog,
    *,
    timeout: float,
    lang: str = "zh",
    raw_text_sink: list[str] | None = None,
    on_sdk_session_id: Callable[[str], Awaitable[None]] | None = None,
) -> AsyncIterator[tuple[str, dict]]:
    """Drain one ``client.receive_response()`` cycle as SSE event tuples.

    ``raw_text_sink``, when supplied, accumulates the *pre-sanitize* text
    blocks (markers stripped from the final block) so callers can run
    end-of-turn checks like grounding against the model's true output
    rather than the redacted wire view.

    ``on_sdk_session_id`` — early-bind durability hook (streaming counterpart
    of the batch ``_consume_stream`` one). Fired once, on the first SDK message
    carrying a ``session_id``, so the platform persists ``sdk_session_id``
    mid-turn and a FIRST streaming turn interrupted by a restart stays
    resumable instead of being downgraded to ``error``.
    """

    turn_id = uuid.uuid4().hex
    yield (
        _MAIN,
        {
            "event": proto.EVENT_TURN_START,
            "data": {"turn_id": turn_id, "started_at": _now_iso()},
        },
    )

    pending_text: str | None = None
    duration_ms: int | None = None
    cost_usd: float | None = None
    sdk_session_id: str | None = None
    skill_loaded = False
    api_error_status: int | None = None
    last_phase: str | None = None
    # Phase 1 analytics — the actual model that served this turn
    # (post-fallback). Captured from ResultMessage.usage same as batch path.
    model_name: str = "-"
    text_flush = int(os.environ.get("STREAM_TEXT_BLOCK_FLUSH_CHARS", "512"))
    text_sanitizer = StreamingSanitizer(
        window=_TEXT_SANITIZER_WINDOW,
        source="stream-text",
    )

    def _phase_evt(new_phase: str):
        nonlocal last_phase
        if last_phase != new_phase:
            last_phase = new_phase
            return (_MAIN, {"event": proto.EVENT_PHASE, "data": {"phase": new_phase}})
        return None

    async def _drain():
        async for msg in client.receive_response():
            yield msg

    drain = _drain()
    # Count of tool_use blocks the model has emitted without a matching
    # tool_result. While > 0 an MCP / server tool is mid-call and the SDK
    # iterator is legitimately silent waiting on the tool result — we
    # stretch the per-message timeout to ``_TOOL_RUNTIME_CEILING_SECONDS``
    # in that window so a long-running KB query doesn't trip ``timeout``,
    # which is the *idle* ceiling (applied only when nothing is running).
    # Pre-change a single value did double duty and forced a bad tradeoff
    # between "tight idle detection" and "roomy tool runtime"; symptom
    # was a ~5 min KB query surfacing as ``stream_failed`` even though
    # the SDK was healthy.
    in_flight_tools = 0
    # Phase 1 state-channel accumulator — see ``marker.parse_state_from_tool_use``.
    # Every ToolUseBlock the model emits this turn lands here; the parser picks
    # the last ``report_state`` call at end-of-turn.
    tool_use_blocks: list = []
    while True:
        wait_timeout = (
            max(timeout, _TOOL_RUNTIME_CEILING_SECONDS)
            if in_flight_tools > 0
            else timeout
        )
        try:
            msg = await asyncio.wait_for(drain.__anext__(), timeout=wait_timeout)
        except TimeoutError:
            # Annotate the exception with the in-flight context so the
            # outer ``_publish_terminal_error`` log line distinguishes
            # "SDK truly hung" (in_flight=0) from "tool exceeded the
            # 1h ceiling" (in_flight>0) without a second exception
            # type. ``logger.warning`` here surfaces the cause at the
            # site that detected it; the terminal handler re-logs at
            # ``[turn-failed]`` with the exc repr.
            logger.warning(
                "[stream-timeout] no SDK message for %ds in_flight_tools=%d",
                wait_timeout,
                in_flight_tools,
            )
            raise
        except StopAsyncIteration:
            break

        # Early-bind: persist sdk_session_id on the FIRST message carrying it
        # (see the hook's docstring). Cleared after firing → one fsync per turn,
        # not per message. A persist failure never breaks the stream; the
        # end-of-turn bind in stream.py stays authoritative.
        if on_sdk_session_id is not None:
            _early_sid = getattr(msg, "session_id", None)
            if _early_sid:
                _cb, on_sdk_session_id = on_sdk_session_id, None
                try:
                    await _cb(_early_sid)
                except Exception as exc:
                    logger.warning("[early-bind] session_id persist failed: %r", exc)

        if isinstance(msg, AssistantMessage):
            for block in msg.content:
                if isinstance(block, TextBlock):
                    if pending_text is not None:
                        # The previously held text block is now confirmed
                        # not to be the last one — feed it through the
                        # sliding-window sanitizer so a path string that
                        # straddles this block and the next is still
                        # caught when the next block's text arrives.
                        if raw_text_sink is not None:
                            raw_text_sink.append(pending_text)
                        emitted = text_sanitizer.feed(pending_text)
                        for chunk in _chunks(emitted, text_flush):
                            yield (
                                _MAIN,
                                {
                                    "event": proto.EVENT_TEXT_CHUNK,
                                    "data": {"text": chunk},
                                },
                            )
                    pending_text = block.text
                    pe = _phase_evt("text")
                    if pe:
                        yield pe
                elif isinstance(block, ThinkingBlock):
                    text = thinking_text(block)
                    if text:
                        cleaned = _sanitize(text, source="stream-thinking")
                        logger.info("[thinking] len=%d text=%r", len(cleaned), cleaned)
                        yield (
                            _THINKING,
                            {
                                "event": proto.EVENT_THINKING_DELTA,
                                "data": {"delta": cleaned},
                            },
                        )
                    pe = _phase_evt("thinking")
                    if pe:
                        yield pe
                elif isinstance(block, ToolUseBlock):
                    # Raw tool invocations stay hidden from the wire —
                    # operators inspect them via the audit log, and the
                    # raw input may contain paths / tokens we don't want
                    # leaving the platform.
                    #
                    # We do, however, surface a *whitelisted, sanitized*
                    # progress event for known long-running tools (KB
                    # queries, web fetches) so the user sees something
                    # specific instead of the generic "调用工具" rotator
                    # for the 1-5 minutes the tool is blocking. See
                    # ``tool_progress.summarize_tool``.
                    in_flight_tools += 1
                    if block.name == "Skill":
                        skill_loaded = True
                    # Capture for the Phase 1 state channel — same rationale
                    # as the batch path's _consume_stream: save every block,
                    # let the parser filter by name.
                    tool_use_blocks.append(block)
                    pe = _phase_evt("tool_use")
                    if pe:
                        yield pe
                    summary = summarize_tool(block.name, block.input)
                    if summary is not None:
                        # No absolute timestamp on the wire. datavibe-backend
                        # stamps the receipt instant in its own clock space
                        # and emits ``elapsed_ms`` (a same-clock delta) to
                        # the SPA, so the elapsed counter is immune to the
                        # platform↔backend↔browser clock alignment.
                        yield (
                            _MAIN,
                            {
                                "event": proto.EVENT_TOOL_PROGRESS,
                                "data": {
                                    **summary,
                                    "tool_use_id": block.id,
                                },
                            },
                        )
                elif isinstance(block, ToolResultBlock):
                    # Tool results carry the same leakage risk as inputs,
                    # but the wire benefits from a "this tool finished"
                    # signal so the frontend timer can stop. Emit just
                    # the id + an ok flag — never the result body.
                    # Clamp the decrement so a stray ToolResultBlock
                    # without a matching ToolUseBlock (defensive against
                    # SDK shape surprises — e.g. continuation turns that
                    # surface only the tail of a tool exchange) can't
                    # drive ``in_flight_tools`` negative and accidentally
                    # disable the long-tool ceiling on the next wait.
                    in_flight_tools = max(0, in_flight_tools - 1)
                    yield (
                        _MAIN,
                        {
                            "event": proto.EVENT_TOOL_PROGRESS_DONE,
                            "data": {
                                "tool_use_id": block.tool_use_id,
                                "ok": not bool(block.is_error),
                            },
                        },
                    )
                elif isinstance(block, ServerToolUseBlock):
                    # Server-executed tool calls (advisor / web_search /
                    # code_execution etc.) — claude-agent-sdk 0.1.65 stopped
                    # silently dropping these. Mirror the wire behaviour of
                    # local tool calls: emit a generic ``tool_progress``
                    # event so the frontend can render a spinner; the raw
                    # input never goes to the wire.
                    in_flight_tools += 1
                    pe = _phase_evt("tool_use")
                    if pe:
                        yield pe
                    yield (
                        _MAIN,
                        {
                            "event": proto.EVENT_TOOL_PROGRESS,
                            "data": {
                                "tool": f"server:{block.name}",
                                "tool_use_id": block.id,
                            },
                        },
                    )
                elif isinstance(block, ServerToolResultBlock):
                    in_flight_tools = max(0, in_flight_tools - 1)
                    yield (
                        _MAIN,
                        {
                            "event": proto.EVENT_TOOL_PROGRESS_DONE,
                            "data": {
                                "tool_use_id": block.tool_use_id,
                                # Server tool results don't carry an explicit
                                # is_error flag in the SDK shape; assume ok and
                                # let the model's subsequent text reflect any
                                # failure.
                                "ok": True,
                            },
                        },
                    )
        elif isinstance(msg, RateLimitEvent):
            # See chat/turn.py::_consume_stream for rationale. We do NOT
            # emit a wire event here — the model's prose already reflects
            # the slowdown and we don't want to leak provider quota state
            # to clients. Audit-only.
            info = msg.rate_limit_info
            logger.warning(
                "[stream-rate-limit] status=%s type=%s utilization=%s resets_at=%s",
                info.status,
                info.rate_limit_type,
                info.utilization,
                info.resets_at,
            )
        elif isinstance(msg, StreamEvent):
            # Token-level partials. The streaming UX path here aggregates on
            # the AssistantMessage block boundary and runs a sliding-window
            # path-leak sanitiser between blocks; consuming partial deltas
            # safely requires reworking that pipeline (UTF-8 boundary
            # handling, sanitiser window sizing). Until that lands we drop
            # the partials so flipping ``include_partial_messages=True``
            # doesn't break the wire format.
            pass
        elif isinstance(msg, ResultMessage):
            result = result_summary(msg)
            duration_ms = result.duration_ms
            cost_usd = result.cost_usd
            sdk_session_id = result.session_id
            # Same model-extraction rationale as batch path.
            if result.model_name:
                model_name = result.model_name
            # Per-run stop signal, mirror of chat/turn.py (source=stream) so one
            # grep '[turn-stop]' audits sdk_turns / stop_reason across both the
            # batch and SSE paths. ``num_turns`` = SDK internal agentic turns
            # (bounded by max_turns), distinct from platform ``llm_turns``.
            logger.info(
                "[turn-stop] source=stream sdk_turns=%s stop_reason=%s subtype=%s "
                "is_error=%s duration_ms=%s",
                # ``num_turns`` via getattr — observability must never crash a
                # turn if a message shape / SDK version lacks the field.
                result.num_turns,
                result.stop_reason,
                result.subtype,
                result.is_error,
                duration_ms,
            )
            # Surface token usage incl. cache_*_input_tokens so audits can
            # actually verify ``exclude_dynamic_sections=True`` is hitting
            # the upstream prompt cache (the only way to confirm without
            # tcpdump is the per-turn ``cache_read_input_tokens`` field).
            # Format aligned with chat/turn.py so log consumers can parse
            # both paths uniformly. ``msg.usage`` is upstream-shape JSON;
            # we pull well-known fields explicitly *and* dump the raw dict
            # so any future API additions still get captured.
            if result.usage is not None:
                record_llm_turn(
                    log_turn_usage(logger, result.usage, cost_usd, result.model_usage)
                )
            api_error_status = result.api_error_status
            if result.is_error:
                # Mirrors the warning in chat/turn.py::_consume_stream so the
                # streaming path also classifies upstream HTTP failures
                # (claude-agent-sdk 0.1.76 ResultMessage.api_error_status —
                # not yet in pyright's stubs).
                logger.warning(
                    "[stream-result-error] subtype=%s api_status=%s stop_reason=%s",
                    result.subtype,
                    api_error_status,
                    result.stop_reason,
                )
            if result.result_text and pending_text is None:
                pending_text = result.result_text
            # On an errored turn the held text carries the upstream body —
            # squid's error page (egress block / DNS / TCP) OR an upstream API
            # rejection (auth / quota / billing) that embeds the provider's
            # identity + billing URLs. Sanitize it regardless of whether it
            # arrived via ``msg.result`` or an assistant ``TextBlock`` (the CLI
            # surfaces the error either way). Previously nested under
            # ``pending_text is None``, so a TextBlock-delivered error bypassed
            # the guard and flushed raw at end-of-stream. Mirror of turn.py.
            if result.is_error and pending_text:
                classified = safe_result_message(
                    pending_text,
                    api_status=api_error_status,
                )
                if classified is not None:
                    safe_msg, category = classified
                    get_audit_logger().warning(
                        "UPSTREAM_ERROR_CLASSIFIED category=%s api_status=%s "
                        "subtype=%s original_len=%d source=stream",
                        category,
                        api_error_status,
                        result.subtype,
                        len(pending_text),
                    )
                    pending_text = safe_msg

    # Phase 1 turn-boundary diagnostic — see chat/turn.py for the same audit
    # contract on the batch path. Stream variant carries the same enriched
    # field set + stream=1 marker so log scans don't need separate queries.
    post_state_tools = _count_tools_after_last_report_state(tool_use_blocks)
    if post_state_tools > 0:
        logger.warning(
            "[csip-post-state-tool] model called %d more tool(s) after "
            "report_state (stream) — turn boundary broken",
            post_state_tools,
        )
        _final_status = "-"
        _final_stage = "-"
        for _b in reversed(tool_use_blocks):
            if getattr(_b, "name", None) == "mcp__platform__report_state":
                _args = getattr(_b, "input", None) or {}
                if isinstance(_args, dict):
                    _final_status = str(_args.get("status") or "-")
                    _final_stage = str(_args.get("stage_id") or "-")
                break
        bump_boundary_violation(current_session() or "")
        get_audit_logger().warning(
            "STATE_TURN_BOUNDARY_VIOLATION session=%s skill=%s stage=%s "
            "final_status=%s post_state_tools=%d stream=1",
            current_session() or "-",
            current_skill(),
            _final_stage,
            _final_status,
            post_state_tools,
        )

    # End of stream — resolve marker.
    # ``parse_reason`` is None on success, ``"no_marker"`` when the model
    # emitted nothing parseable, or one of the malformed-marker tags
    # (``invalid_status`` / ``invalid_user_action`` /
    # ``gate_status_without_gate_id``). The producer reads this off the
    # ``turn_end`` event to decide whether to emit a hard
    # ``csip_invalid_marker`` error (malformed) vs the soft
    # ``terminal_reason=ambiguous`` path (truly absent marker).
    resolution = resolve_state_channels(pending_text, tool_use_blocks, catalog)
    state = resolution.state or default_state()
    parse_reason = resolution.parse_reason
    state_source = resolution.source
    tool_reason = resolution.tool_reason
    if resolution.state is not None:
        from security import observe_stage

        observe_stage(current_session(), resolution.state["stage_id"])

    # Text rendering — always runs (independent of state source). The
    # ``strip_markers`` call is harmless on tool_use-only turns since the
    # regex finds nothing to strip, and any prose marker in the tail still
    # gets stripped before the chunk goes on the wire either way.
    if pending_text is not None:
        body = strip_markers(pending_text)
        if body:
            if raw_text_sink is not None:
                raw_text_sink.append(body)
            tail = text_sanitizer.feed(body) + text_sanitizer.flush()
        else:
            # Final block was just the marker — drain any tail held over
            # from prior blocks so it still ships to the client.
            tail = text_sanitizer.flush()
    else:
        # No text blocks at all — still drain in case prior feeds left
        # bytes in the buffer (defensive; should be empty here).
        tail = text_sanitizer.flush()
    for chunk in _chunks(tail, text_flush):
        yield (
            _MAIN,
            {
                "event": proto.EVENT_TEXT_CHUNK,
                "data": {"text": chunk},
            },
        )

    # Detect dual emission — model wrote prose [STATE: ...] AND called the
    # tool. See chat/turn.py for the analytic motivation.
    prose_also_stream = resolution.prose_also
    # Tool-call spam detector — see chat/turn.py for the kimi observation.
    tool_call_count = resolution.tool_call_count

    sid_for_aggr = current_session() or "-"
    turn_num = bump_turn(
        sid_for_aggr,
        source=state_source,
        retry=False,
        prose_also=prose_also_stream,
    )
    # Carry the model into the ContextVar for any downstream emission in
    # this request scope (same as batch path).
    set_model(model_name)

    # One audit row per turn — same shape + field set as the batch path,
    # with stream=1 marker. See chat/turn.py for the field roster.
    get_audit_logger().info(
        "STATE_SOURCE source=%s status=%s retry=%s tool_reason=%s "
        "prose_also=%s tool_call_count=%d session=%s skill=%s project=%s "
        "upstream=%s stage=%s gate=%s turn_num=%d model=%s stream=1",
        state_source,
        state.get("status", "none"),
        False,
        tool_reason or "-",
        str(bool(prose_also_stream)).lower(),
        tool_call_count,
        sid_for_aggr,
        current_skill(),
        current_project(),
        current_upstream(),
        state.get("stage_id") or "-",
        state.get("gate_id") or "-",
        turn_num,
        model_name or "-",
    )

    pe = _phase_evt("finalizing")
    if pe:
        yield pe

    if state["status"] != "unstructured":
        yield (
            _MAIN,
            {
                "event": proto.EVENT_STATE,
                "data": {
                    "stage_id": state.get("stage_id"),
                    "stage_label": state.get("stage_label"),
                    "gate_id": state.get("gate_id"),
                    "gate_label": state.get("gate_label"),
                    "status": state.get("status"),
                    "user_action_required": state.get("user_action_required"),
                    "is_final": state.get("is_final"),
                },
            },
        )

    yield (
        _MAIN,
        {
            "event": proto.EVENT_TURN_END,
            "data": {
                "turn_id": turn_id,
                "done": state["status"] == "completed",
                "duration_ms": duration_ms,
                "sdk_session_id": sdk_session_id,
                "skill_loaded": skill_loaded,
                "api_error_status": api_error_status,
                # ``parse_reason`` is the platform-internal classification of how
                # the marker resolved this turn: ``None`` on success,
                # ``"no_marker"`` when none was emitted, or one of the malformed
                # tags. Consumed by ``_drive_stream_turn`` to decide whether the
                # turn ends as a hard ``csip_invalid_marker`` error vs the soft
                # ``terminal_reason=ambiguous`` done. Field is internal to the
                # platform↔producer hop; the public ``done`` event carries the
                # client-facing ``terminal_reason`` instead.
                "parse_reason": parse_reason,
            },
        },
    )
