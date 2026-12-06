"""Per-turn (batch) consumption: drain SDK output, sanitize, parse marker.

Despite the SDK calling its iterator "stream", this is the **non-streaming**
collection path used by ``run_skill`` / ``chat`` — drain to completion,
return one ``_TurnFrame``, no SSE. The SSE counterpart lives in
``api.chat.stream_events``.

Includes TD-006 retry: when the model forgets the trailing ``[STATE: ...]``
marker we send one nudge and retry once before falling back to
``unstructured`` state.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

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
    timed,
)
from _request_usage import record_llm_turn
from security import (
    get_audit_logger,
    observe_stage,
    safe_result_message,
    sanitize_text,
    scan_output_patterns,
)

from ..csip import StageCatalog
from ._usage import log_turn_usage
from .context_usage import log_context_usage
from .marker import (
    count_tools_after_last_report_state as _count_tools_after_last_report_state,
)
from .marker import (
    default_state,
    strip_markers,
)
from .marker_retry import (
    RETRY_NUDGE,
    compute_retry_timeout,
)
from .sdk_decode import (
    block_input_preview,
    result_summary,
    thinking_text,
    tool_result_text,
)
from .state_resolution import resolve_state_channels

logger = get_logger(__name__)


@dataclass
class _TurnFrame:
    """Raw aggregate of a single SDK turn before marker post-processing.

    ``tool_use_blocks`` carries every ``ToolUseBlock`` the model emitted
    this turn, in order. The Phase 1 state channel
    (``mcp__platform__report_state``) is parsed from this list — see
    ``marker.parse_state_from_tool_use``. Non-CSIP tool calls (Bash, KB
    queries, etc.) are also captured but ignored by the state parser.
    """

    text: str
    skill_loaded: bool
    sdk_session_id: str | None
    duration_ms: int | None
    cost_usd: float | None
    tool_use_blocks: list = field(default_factory=list)
    # Model that actually served this turn — pulled from ResultMessage usage
    # so the audit row reflects fallback behavior (declared model vs the
    # one that actually replied when the primary errored). "-" when the
    # SDK didn't surface a model name (e.g. transport-level failure).
    model_name: str = "-"


def _append_chunk(chunks: list[str], text: str) -> None:
    """Append text deduped against the last entry (drops stream re-emits)."""
    normalized = text.rstrip()
    if not normalized:
        return
    if chunks and chunks[-1] == normalized:
        return
    chunks.append(normalized)


async def _consume_stream(
    client: ClaudeSDKClient,
    *,
    on_sdk_session_id: Callable[[str], Awaitable[None]] | None = None,
) -> _TurnFrame:
    """Drain a single client.receive_response() cycle into a _TurnFrame.

    ``on_sdk_session_id`` — early-bind durability hook. Fired exactly once,
    the moment the first SDK message carrying a ``session_id`` arrives (the
    model's first frame, well before any multi-minute tool work), so the
    platform can persist the ``sdk_session_id`` mid-turn instead of only at
    turn end. This is what makes a FIRST turn interrupted by a restart
    resumable: without it, an unfinished first turn has no persisted
    ``sdk_session_id`` and ``reconcile_orphaned_turns`` downgrades it to
    ``error`` (data loss). The authoritative end-of-turn bind still runs.
    """
    chunks: list[str] = []
    skill_loaded = False
    sdk_session_id: str | None = None
    duration_ms: int | None = None
    cost_usd: float | None = None
    model_name: str = "-"
    # Per-turn capture of the model's tool_use blocks. The Phase 1 state
    # channel (mcp__platform__report_state) is extracted from this list
    # downstream; we accumulate every ToolUseBlock (not just CSIP ones) so
    # the parser can run a single "find last report_state" scan.
    tool_use_blocks: list = []

    # Latency profiling: monotonic-clock from the moment we begin draining
    # (callers invoke client.query() right before, so this is effectively
    # "time since the message was handed to the SDK"). Mirrors the same
    # ``[sdk-latency]`` lines in runner/stream.py so log queries can pull
    # cold-start vs first-thinking vs first-text gaps from either path.
    started_at = time.monotonic()
    first_msg_at: float | None = None
    first_thinking_at: float | None = None
    first_text_at: float | None = None
    first_tool_at: float | None = None

    async for msg in client.receive_response():
        if first_msg_at is None:
            first_msg_at = time.monotonic()
            logger.info(
                "[sdk-latency] first_msg after %.0fms (type=%s)",
                (first_msg_at - started_at) * 1000,
                type(msg).__name__,
            )
        # Early-bind: persist sdk_session_id on the FIRST message that carries
        # it (init / first AssistantMessage), not at turn end — see the hook's
        # docstring above. Cleared after firing so we pay one fsync per turn,
        # not per message (``synchronous=FULL``). Never lets a persist failure
        # break the turn; the end-of-turn bind is the authoritative path.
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
                    if first_text_at is None:
                        first_text_at = time.monotonic()
                        logger.info(
                            "[sdk-latency] first_text after %.0fms",
                            (first_text_at - started_at) * 1000,
                        )
                    _append_chunk(chunks, block.text)
                    # First 200 chars of every text chunk — gives operators a
                    # streaming view of what the model is saying without dumping
                    # the full prose into logs (the prose is also returned on
                    # the API response, so duplicating it here is wasteful).
                    # Sanitize before logging: this snippet runs *before* the
                    # turn-level ``sanitize_text`` at the end of the function,
                    # so a token / IP-URL leaked by the model would otherwise
                    # land in ``logs/agent.log`` unredacted.
                    snippet = sanitize_text(block.text).strip().replace("\n", " ")[:200]
                    if snippet:
                        logger.info("[turn-text] %s", snippet)
                elif isinstance(block, ThinkingBlock):
                    if first_thinking_at is None:
                        first_thinking_at = time.monotonic()
                        logger.info(
                            "[sdk-latency] first_thinking after %.0fms",
                            (first_thinking_at - started_at) * 1000,
                        )
                    # Extended thinking blocks — the model's internal reasoning
                    # before user-visible prose. Hugely useful for debugging why
                    # a turn went one way vs another. Log full text at DEBUG,
                    # snippet at INFO so default logs stay readable.
                    text = thinking_text(block)
                    sanitized_text = sanitize_text(text)
                    snippet = sanitized_text.strip().replace("\n", " ")[:300]
                    logger.info("[turn-thinking] len=%d %s", len(text), snippet)
                    logger.debug("[turn-thinking-full] %s", sanitized_text)
                elif isinstance(block, ToolUseBlock):
                    if first_tool_at is None:
                        first_tool_at = time.monotonic()
                        logger.info(
                            "[sdk-latency] first_tool after %.0fms (tool=%s)",
                            (first_tool_at - started_at) * 1000,
                            block.name,
                        )
                    if block.name == "Skill":
                        skill_loaded = True
                    # Capture for the Phase 1 state-channel parser. We
                    # save *every* ToolUseBlock (not just report_state)
                    # so the parser stays the single point that knows
                    # the CSIP tool name; if Phase 2 expands the contract
                    # the parser changes without touching this loop.
                    tool_use_blocks.append(block)
                    # Inputs already go to the audit log via PreToolUse hook,
                    # but having them on the regular logger too lets ops
                    # correlate "what did the model decide to call" against
                    # neighbouring text/thinking blocks in one timeline.
                    input_preview = block_input_preview(block)
                    logger.info(
                        "[turn-tool-use] name=%s id=%s input=%s",
                        block.name,
                        getattr(block, "id", "?"),
                        input_preview,
                    )
                elif isinstance(block, ToolResultBlock):
                    # Tool results aren't in audit; this is the only place they
                    # surface. Truncate aggressively — KB queries can return
                    # tens of KB of UGC text we don't want flooding the log.
                    # Tool results may carry attacker-controlled content
                    # (search hits, fetched pages, KB docs) so the same
                    # sanitize rules apply before we log it.
                    text = tool_result_text(block)
                    snippet = sanitize_text(text).strip().replace("\n", " ")[:200]
                    logger.info(
                        "[turn-tool-result] tool_use_id=%s is_error=%s len=%d %s",
                        getattr(block, "tool_use_id", "?"),
                        getattr(block, "is_error", False),
                        len(text),
                        snippet,
                    )
                elif isinstance(block, ServerToolUseBlock):
                    # Server-executed tool calls (advisor / web_search /
                    # code_execution etc.) — claude-agent-sdk 0.1.65 stopped
                    # silently dropping these. We don't auto-allow any of
                    # them in the platform's allowlist today, but if a
                    # provider config exposes them they'll flow through;
                    # logging keeps them auditable instead of invisible.
                    input_preview = block_input_preview(block)
                    logger.info(
                        "[turn-server-tool-use] name=%s id=%s input=%s",
                        block.name,
                        getattr(block, "id", "?"),
                        input_preview,
                    )
                elif isinstance(block, ServerToolResultBlock):
                    text = tool_result_text(block)
                    snippet = sanitize_text(text).strip().replace("\n", " ")[:200]
                    logger.info(
                        "[turn-server-tool-result] tool_use_id=%s len=%d %s",
                        getattr(block, "tool_use_id", "?"),
                        len(text),
                        snippet,
                    )
        elif isinstance(msg, ResultMessage):
            result = result_summary(msg)
            result_text = result.result_text
            api_status = result.api_error_status
            # When the SDK reports an error, ``result`` carries whatever body
            # the upstream returned — squid's HTML error page if the egress
            # proxy blocked the host, OR an upstream API rejection body (auth
            # failure / quota / billing) that embeds the provider's identity
            # and billing URLs. ``safe_result_message`` replaces both with a
            # generic safe message (egress signatures, auth/quota signatures,
            # or any hard upstream-rejection HTTP status) so neither infra
            # detail nor provider identity reaches the client. Platform-
            # internal terminations (e.g. max_turns, no status, no signature)
            # still pass through unchanged.
            if result.is_error:
                classified = safe_result_message(result_text, api_status=api_status)
                if classified is not None:
                    safe_msg, category = classified
                    get_audit_logger().warning(
                        "UPSTREAM_ERROR_CLASSIFIED category=%s api_status=%s "
                        "subtype=%s original_len=%d",
                        category,
                        api_status,
                        result.subtype,
                        len(result_text),
                    )
                    # The same upstream error usually ALSO surfaced as an
                    # assistant TextBlock earlier this turn (the CLI prints it as
                    # text), already sitting in ``chunks`` verbatim — and
                    # ``sanitize_text`` doesn't redact error prose (provider
                    # name, billing URL). On a classified upstream rejection the
                    # whole turn IS the error, so discard the accumulated leaked
                    # text and keep only the safe message. (Trade-off: a rare
                    # real partial answer before a mid-stream quota hit is
                    # dropped too — leak-prevention wins; original_len is in the
                    # audit line above.)
                    chunks.clear()
                    result_text = safe_msg
            _append_chunk(chunks, result_text)
            sdk_session_id = result.session_id
            duration_ms = result.duration_ms
            cost_usd = result.cost_usd
            # Capture the model that actually served — usage["model"] is the
            # SDK-reported actual model (post-fallback). Keeps the last-seen
            # value when ResultMessage carries no usage dict (rare; transport-
            # level failures), so a successful early turn isn't overwritten by
            # a late no-usage frame.
            if result.model_name:
                model_name = result.model_name
            # Always-on per-run stop signal. ``num_turns`` is the SDK's INTERNAL
            # agentic turn count (tool-use cycles) bounded by ``max_turns`` —
            # distinct from the platform's ``llm_turns`` in [request-summary]
            # (= query/collect cycles, usually 1). This is the headroom signal
            # for "are runs approaching the cap?": grep '[turn-stop]' to audit
            # the sdk_turns distribution + stop_reason without waiting for a
            # run to actually hit the cap. Unconditional (not just is_error) so
            # a max_turns truncation that the SDK doesn't flag as an error is
            # still visible. See docs/93.
            logger.info(
                "[turn-stop] source=batch sdk_turns=%s stop_reason=%s subtype=%s "
                "is_error=%s duration_ms=%s",
                # ``num_turns`` via getattr — observability must never crash a
                # turn if a message shape / SDK version lacks the field.
                result.num_turns,
                result.stop_reason,
                result.subtype,
                result.is_error,
                duration_ms,
            )
            # Per-turn token usage. Third-party gateways may diverge from
            # the Anthropic field names, so we log the well-known counts
            # explicitly *and* dump the raw dict for any custom estimator
            # downstream. ``total_cost_usd`` is logged for comparison but
            # treated as advisory only when the backend is a proxy.
            if result.usage is not None:
                record_llm_turn(
                    log_turn_usage(logger, result.usage, cost_usd, result.model_usage)
                )
            # claude-agent-sdk 0.1.76 exposes the upstream HTTP status on
            # error results (e.g. 429 / 500 / 529). Surface it on errored
            # turns so operators can classify failures from one log line
            # instead of fishing in the audit trail. Safe to log — it's a
            # status code, no secrets or model output. ``api_status`` was
            # read once above and reused here.
            if result.is_error:
                logger.warning(
                    "[turn-result-error] subtype=%s api_status=%s stop_reason=%s",
                    result.subtype,
                    api_status,
                    result.stop_reason,
                )
        elif isinstance(msg, RateLimitEvent):
            # SDK rate-limit notifications interleaved with the response
            # stream — surfacing them turns "the turn just felt slow" into
            # an explicit signal. Non-blocking: we still consume the rest
            # of the response. ``rate_limit_info.raw`` may carry vendor
            # extras but ``status`` / ``utilization`` / ``resets_at`` are
            # the cross-vendor common fields.
            info = msg.rate_limit_info
            logger.warning(
                "[turn-rate-limit] status=%s type=%s utilization=%s resets_at=%s",
                info.status,
                info.rate_limit_type,
                info.utilization,
                info.resets_at,
            )
        elif isinstance(msg, StreamEvent):
            # Token-level partial-message events — only emitted when
            # ``include_partial_messages=True`` in ClaudeAgentOptions. The
            # batch consumer aggregates on block boundaries via the
            # AssistantMessage path, so partials are not needed here. We
            # drop them defensively so the pipeline doesn't break if the
            # env knob is flipped before the streaming UX rework lands.
            pass

    def _fmt(t: float | None) -> str:
        return f"{(t - started_at) * 1000:.0f}" if t is not None else "n/a"

    logger.info(
        "[sdk-latency] summary first_msg=%sms first_thinking=%sms first_text=%sms first_tool=%sms total=%.0fms",
        _fmt(first_msg_at),
        _fmt(first_thinking_at),
        _fmt(first_text_at),
        _fmt(first_tool_at),
        (time.monotonic() - started_at) * 1000,
    )

    sanitized = sanitize_text("\n".join(chunks).strip())
    # Exit-side scan: patterns that suggest the LLM is leaking system state,
    # claiming privileged actions, or echoing injection prose. Audit-only —
    # never blocks the response. See security.constants.OUTPUT_PATTERNS.
    #
    # Scan against the marker-stripped form so the trailing CSIP
    # ``[STATE: stage=...]`` line — which is the protocol channel between
    # runtime and SDK and *expected* in every well-formed turn — doesn't
    # trigger ``skill_manifest_leak``. We still return the un-stripped
    # ``sanitized`` text because ``collect_turn`` needs the marker for
    # ``parse_state`` before its own ``strip_markers`` call shapes the
    # client-facing message.
    scan_output_patterns(strip_markers(sanitized), source="turn")
    return _TurnFrame(
        text=sanitized,
        skill_loaded=skill_loaded,
        sdk_session_id=sdk_session_id,
        duration_ms=duration_ms,
        cost_usd=cost_usd,
        tool_use_blocks=tool_use_blocks,
        model_name=model_name,
    )


def _merge_retry_frame(initial: _TurnFrame, retry: _TurnFrame) -> _TurnFrame:
    """Keep the user-visible prose from the first frame; carry SDK metadata
    from whichever frame produced it; sum cost / duration so accounting reflects
    both LLM round-trips.

    ``tool_use_blocks`` follows the retry frame when the retry happened —
    the nudge typically asks the model to re-emit just the state, so the
    retry's blocks are the authoritative state-channel signal. Initial
    frame's prose is still kept (user-visible content stays unchanged),
    only the protocol channels get refreshed.
    """
    return _TurnFrame(
        text=initial.text,
        skill_loaded=initial.skill_loaded or retry.skill_loaded,
        sdk_session_id=retry.sdk_session_id or initial.sdk_session_id,
        duration_ms=_sum(initial.duration_ms, retry.duration_ms),
        cost_usd=_sum(initial.cost_usd, retry.cost_usd),
        tool_use_blocks=retry.tool_use_blocks or initial.tool_use_blocks,
        # Same fallback rationale as sdk_session_id — retry overrides initial
        # only when it actually carried a model name.
        model_name=retry.model_name if retry.model_name != "-" else initial.model_name,
    )


def _sum(a, b):
    if a is None and b is None:
        return None
    return (a or 0) + (b or 0)


@timed("collect_turn")
async def collect_turn(
    client: ClaudeSDKClient,
    catalog: StageCatalog,
    *,
    timeout: int,
    allow_retry: bool = True,
    on_sdk_session_id: Callable[[str], Awaitable[None]] | None = None,
) -> dict:
    """Run one collect cycle; on missing marker send a single nudge (TD-006).

    Returns a turn dict consumed by ``runner.py``: message, skill_loaded, done,
    session_state, sdk_session_id, duration_ms, cost_usd.

    ``on_sdk_session_id`` — early-bind hook forwarded to the first
    ``_consume_stream`` only (the retry reuses the same session, already
    bound). See ``_consume_stream`` for the data-loss rationale.
    """
    first = await asyncio.wait_for(
        _consume_stream(client, on_sdk_session_id=on_sdk_session_id),
        timeout=timeout,
    )
    # Carry the model name (post-fallback truth) into the ContextVar so any
    # downstream emission inside this request scope (clean_summary, audit)
    # sees it without having to re-extract from the ResultMessage.
    set_model(first.model_name)
    # Phase 1 turn-boundary diagnostic: if the model called report_state
    # and then continued calling other tools in the SAME turn, the SDK
    # turn never honored the "tool ends turn" contract. Quantifies the
    # datavibe-style failure mode (model hallucinates user input mid-turn
    # to bridge to next stage). Audit row carries skill + stage + final
    # status so production analysis can pinpoint WHICH skill / WHICH stage
    # is most prone to the violation.
    post_state_tools = _count_tools_after_last_report_state(first.tool_use_blocks)
    if post_state_tools > 0:
        logger.warning(
            "[csip-post-state-tool] model called %d more tool(s) after "
            "report_state — turn boundary broken",
            post_state_tools,
        )
        # Reach into the last report_state args for the final_status field —
        # the parser uses these same args, so the dim names align.
        _final_status = "-"
        _final_stage = "-"
        for _b in reversed(first.tool_use_blocks):
            if getattr(_b, "name", None) == "mcp__platform__report_state":
                _args = getattr(_b, "input", None) or {}
                if isinstance(_args, dict):
                    _final_status = str(_args.get("status") or "-")
                    _final_stage = str(_args.get("stage_id") or "-")
                break
        bump_boundary_violation(current_session() or "")
        get_audit_logger().warning(
            "STATE_TURN_BOUNDARY_VIOLATION session=%s skill=%s stage=%s "
            "final_status=%s post_state_tools=%d",
            current_session() or "-",
            current_skill(),
            _final_stage,
            _final_status,
            post_state_tools,
        )
    resolution = resolve_state_channels(first.text, first.tool_use_blocks, catalog)
    state = resolution.state
    state_source = resolution.source
    tool_reason = resolution.tool_reason

    retry_triggered = False
    retry_duration_ms: int | None = None
    retry_outcome: str | None = None  # "success" | "fallback_unstructured"

    if state is None and allow_retry:
        retry_triggered = True
        logger.info("[csip-retry] no valid marker — nudging LLM (TD-006)")
        await client.query(RETRY_NUDGE)
        retry_timeout = min(timeout, compute_retry_timeout(timeout))
        retry = await asyncio.wait_for(_consume_stream(client), timeout=retry_timeout)
        retry_duration_ms = retry.duration_ms
        retry_resolution = resolve_state_channels(
            retry.text,
            retry.tool_use_blocks,
            catalog,
        )
        if retry_resolution.state is not None:
            first = _merge_retry_frame(first, retry)
            merged_resolution = resolve_state_channels(
                first.text,
                first.tool_use_blocks,
                catalog,
            )
            state = retry_resolution.state
            state_source = retry_resolution.source
            tool_reason = retry_resolution.tool_reason
            resolution = merged_resolution
            retry_outcome = "success"
        else:
            retry_outcome = "fallback_unstructured"
            # Retry's tool_reason supersedes the initial one — the audit row
            # describes the final state, not the pre-retry intermediate.
            tool_reason = retry_resolution.tool_reason

    # Detect dual emission — model wrote prose [STATE: ...] AND called the
    # tool. When source=tool_use we still scan the text for prose markers
    # so the audit row records "did the model spend tokens on both
    # channels". Quantifies the Phase 1 → Phase 2 cost case.
    prose_also = resolution.prose_also
    # Count report_state calls in this turn. A single turn calling the tool
    # ≥10 times is a spam pattern (model loops on the STOP signal — observed
    # on kimi 2026-05-29 single-haiku turn at 150 calls). Sum of all turns'
    # tool_call_count maps to STATE_TOOL_INVOKED row count for the session,
    # so SESSION_SUMMARY can later expose total spam load if useful.
    tool_call_count = resolution.tool_call_count

    # Bump per-session counters BEFORE emitting the row so turn_num
    # reflects this turn (1-indexed). Returns the counter value.
    sid_for_aggr = current_session() or "-"
    turn_num = bump_turn(
        sid_for_aggr,
        source=state_source,
        retry=retry_triggered,
        prose_also=prose_also,
    )

    # One audit row per turn — keyed off the final decision (post-retry).
    # Enriched per Phase 1 analytics requirements so production log scans
    # answer "tool_use hit rate per skill / per stage / per turn position
    # / per model" without needing a sessions-DB join.
    #
    # Field roster (positional + commented for the docs table):
    #   source         — channel that won (tool_use / prose / none)
    #   status         — resolved CSIP status ("none" when both failed)
    #   retry          — whether the nudge fired this turn
    #   tool_reason    — tool_use parser verdict, always recorded (even
    #                    when source=prose) so "model didn't call tool"
    #                    (no_marker) vs "called but args rejected"
    #                    (invalid_*) is distinguishable
    #   prose_also     — model also wrote a parseable [STATE: ...] marker
    #                    in this same turn (dual emission)
    #   session        — explicit (audit formatter has no ContextAdapter
    #                    prefix unlike app logger)
    #   skill          — bound at runner entry via _logging.set_skill
    #   project        — bound at runner entry via _logging.set_project
    #   stage / gate   — from the resolved state dict; "-" when state is
    #                    None or gate is null
    #   turn_num       — per-session 1-indexed (from _load_metrics)
    #   model          — actual model that served the turn (post-fallback)
    get_audit_logger().info(
        "STATE_SOURCE source=%s status=%s retry=%s tool_reason=%s "
        "prose_also=%s tool_call_count=%d session=%s skill=%s project=%s "
        "upstream=%s stage=%s gate=%s turn_num=%d model=%s",
        state_source,
        state["status"] if state else "none",
        retry_triggered,
        tool_reason or "-",
        str(bool(prose_also)).lower(),
        tool_call_count,
        sid_for_aggr,
        current_skill(),
        current_project(),
        # upstream label is the reliable slice dimension for marker health —
        # ``model`` can read as the declared (Anthropic) name even when a
        # LiteLLM-proxied third party served the turn. See _logging.set_upstream.
        current_upstream(),
        (state or {}).get("stage_id") or "-",
        (state or {}).get("gate_id") or "-",
        turn_num,
        first.model_name or "-",
    )

    if state is None:
        state = default_state()
        logger.info("[csip-unstructured] turn produced no parseable marker")
    else:
        logger.info(
            "[csip-structured] status=%s stage_id=%s gate_id=%s",
            state["status"],
            state["stage_id"],
            state["gate_id"],
        )
        # Tag subsequent tool calls with this stage_id and, on transition,
        # emit the prior stage's STAGE_EXECUTION_PATTERN audit row. Pure
        # observation — see security.execution_pattern.
        observe_stage(current_session(), state["stage_id"])

    if retry_triggered:
        # Structured audit row for retry-frequency analysis. Greppable by
        # ``[csip-retry-result]`` in logs/agent.log; correlated to a session
        # via the ``[sid=...]`` prefix that ``_logging`` adds. Lets ops
        # answer "how often does retry fire?", "which stages forget the
        # marker most?", and "is retry actually rescuing the turn or just
        # delaying the unstructured fallback?" without manually pairing
        # log lines.
        logger.info(
            "[csip-retry-result] outcome=%s stage_after=%s gate_after=%s "
            "status_after=%s retry_duration_ms=%s",
            retry_outcome,
            state.get("stage_id"),
            state.get("gate_id"),
            state.get("status"),
            retry_duration_ms,
        )

    await log_context_usage(client, logger)

    return {
        "message": strip_markers(first.text),
        "skill_loaded": first.skill_loaded,
        "sdk_session_id": first.sdk_session_id,
        "session_state": state,
        "done": state["status"] == "completed",
        "duration_ms": first.duration_ms,
        "cost_usd": first.cost_usd,
    }
