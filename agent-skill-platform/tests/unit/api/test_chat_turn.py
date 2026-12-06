"""Per-turn (batch) collection + collect_turn (with TD-006 retry).

Module under test was renamed from ``api.chat.stream`` to ``api.chat.turn``
to disambiguate from the SSE streaming path in ``stream_events``."""

import asyncio

import pytest

from api.chat import context_usage as context_usage_mod
from api.chat import marker_retry as marker_retry_mod
from api.chat import turn as stream_mod
from api.csip import StageCatalog

# ---------------------------------------------------------------------------
# Fake SDK objects — mirror the duck-typed shape collect_turn expects.
# ---------------------------------------------------------------------------


class _FakeTextBlock:
    def __init__(self, text: str):
        self.text = text


class _FakeToolUseBlock:
    def __init__(self, name: str, input: dict | None = None, id: str = "tu-x"):
        self.name = name
        self.input = input
        self.id = id


class _FakeAssistantMessage:
    def __init__(self, blocks: list, *, session_id=None):
        self.content = blocks
        # Real AssistantMessage carries session_id (message_parser passes
        # ``data.get("session_id")``); the early-bind hook reads it here.
        self.session_id = session_id


class _FakeResultMessage:
    def __init__(
        self,
        *,
        session_id=None,
        duration_ms=None,
        cost_usd=None,
        result="",
        is_error=False,
        api_error_status=None,
        subtype="success",
        stop_reason=None,
        usage=None,
        model_usage=None,
    ):
        self.session_id = session_id
        self.duration_ms = duration_ms
        self.total_cost_usd = cost_usd
        self.result = result
        self.is_error = is_error
        self.api_error_status = api_error_status
        self.subtype = subtype
        self.stop_reason = stop_reason
        # Mirror real ResultMessage shape (Anthropic SDK 0.1.x). Default to None
        # so existing tests don't need to pass these; targeted tests can supply
        # dicts to drive ``[turn-usage]`` / ``record_llm_turn`` paths.
        self.usage = usage
        self.model_usage = model_usage


class _FakeStream:
    def __init__(self, messages: list):
        self._messages = list(messages)

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self._messages:
            raise StopAsyncIteration
        return self._messages.pop(0)


class _FakeClient:
    """Multi-turn fake client. Each .receive_response() pulls the next batch."""

    def __init__(self, batches: list[list]):
        self._batches = list(batches)
        self.queries: list[str] = []

    async def query(self, prompt: str) -> None:
        self.queries.append(prompt)

    def receive_response(self):
        return _FakeStream(self._batches.pop(0))


class _FakeServerToolUseBlock:
    def __init__(self, name: str = "web_search", id: str = "srv-1", input=None):
        self.name = name
        self.id = id
        self.input = input or {}


class _FakeServerToolResultBlock:
    def __init__(self, tool_use_id: str = "srv-1", content=None):
        self.tool_use_id = tool_use_id
        self.content = content if content is not None else {"results": []}


class _FakeRateLimitInfo:
    def __init__(
        self,
        *,
        status="allowed_warning",
        rate_limit_type="five_hour",
        utilization=0.85,
        resets_at=1700000000,
    ):
        self.status = status
        self.rate_limit_type = rate_limit_type
        self.utilization = utilization
        self.resets_at = resets_at


class _FakeRateLimitEvent:
    def __init__(self, *, info=None, uuid="evt-1", session_id="sdk-x"):
        self.rate_limit_info = info or _FakeRateLimitInfo()
        self.uuid = uuid
        self.session_id = session_id


@pytest.fixture(autouse=True)
def _patch_sdk_types(monkeypatch):
    """collect_turn uses isinstance() against SDK message classes — patch them."""
    monkeypatch.setattr(stream_mod, "AssistantMessage", _FakeAssistantMessage)
    monkeypatch.setattr(stream_mod, "TextBlock", _FakeTextBlock)
    monkeypatch.setattr(stream_mod, "ToolUseBlock", _FakeToolUseBlock)
    monkeypatch.setattr(stream_mod, "ServerToolUseBlock", _FakeServerToolUseBlock)
    monkeypatch.setattr(stream_mod, "ServerToolResultBlock", _FakeServerToolResultBlock)
    monkeypatch.setattr(stream_mod, "ResultMessage", _FakeResultMessage)
    monkeypatch.setattr(stream_mod, "RateLimitEvent", _FakeRateLimitEvent)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _turn(
    text: str, *, session_id="sdk-x", duration_ms=100, cost_usd=0.001, skill_use=False
) -> list:
    """Build one turn's worth of streamed messages."""
    blocks = [_FakeTextBlock(text)]
    if skill_use:
        blocks.append(_FakeToolUseBlock("Skill"))  # type: ignore[arg-type]
    return [
        _FakeAssistantMessage(blocks),
        _FakeResultMessage(
            session_id=session_id,
            duration_ms=duration_ms,
            cost_usd=cost_usd,
        ),
    ]


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_consume_stream_sanitizes_per_block_log_snippets(caplog):
    """Regression: ``[turn-text]`` / ``[turn-thinking]`` / ``[turn-tool-result]``
    log lines run BEFORE the turn-level ``sanitize_text`` at the end of the
    function. Without per-block sanitize, anything the model leaks (token,
    IP-URL, JWT, secret assignment) lands in ``logs/agent.log`` unredacted."""
    import logging

    class _Thinking:
        def __init__(self, text: str):
            self.thinking = text

    class _ToolResult:
        def __init__(self, content: str):
            self.content = content
            self.tool_use_id = "tu-1"
            self.is_error = False

    blocks = [
        _FakeTextBlock(
            "see http://10.0.0.5/api with token=secret-abc-xyz now\n"
            "[STATE: stage=s1 status=in_progress user_action=none]"
        ),
        _Thinking("URL is http://192.168.1.10/admin and api_key=hunter2"),
        _ToolResult("found at http://172.16.0.4/svc, password='p@ss'"),
        _FakeTextBlock("wrap up [STATE: stage=s1 status=completed user_action=none]"),
    ]
    client = _FakeClient([[_FakeAssistantMessage(blocks), _FakeResultMessage()]])

    # Patch the SDK isinstance targets used by ``_consume_stream`` for
    # thinking and tool-result blocks too.
    import api.chat.turn as stream_mod_inner

    original_thinking = getattr(stream_mod_inner, "ThinkingBlock", None)
    original_tool_result = getattr(stream_mod_inner, "ToolResultBlock", None)
    stream_mod_inner.ThinkingBlock = _Thinking  # type: ignore[attr-defined]
    stream_mod_inner.ToolResultBlock = _ToolResult  # type: ignore[attr-defined]

    app_logger = logging.getLogger("api.chat.turn")
    app_logger.addHandler(caplog.handler)
    app_logger.setLevel(logging.INFO)
    try:
        await stream_mod._consume_stream(client)  # type: ignore[arg-type]
    finally:
        app_logger.removeHandler(caplog.handler)
        if original_thinking is not None:
            stream_mod_inner.ThinkingBlock = original_thinking  # type: ignore[attr-defined]
        if original_tool_result is not None:
            stream_mod_inner.ToolResultBlock = original_tool_result  # type: ignore[attr-defined]

    full_log = "\n".join(r.getMessage() for r in caplog.records)
    # Every secret family must be redacted in the per-block snippets.
    assert "10.0.0.5" not in full_log
    assert "192.168.1.10" not in full_log
    assert "172.16.0.4" not in full_log
    assert "secret-abc-xyz" not in full_log
    assert "hunter2" not in full_log
    assert "p@ss" not in full_log
    # And the placeholder confirms sanitize ran (not just absent by chance).
    assert "[URL]" in full_log
    assert "[REDACTED]" in full_log


@pytest.mark.asyncio
async def test_consume_stream_scans_after_strip_markers(caplog):
    """Regression: the trailing CSIP ``[STATE: ...]`` marker is the protocol
    channel between runtime and SDK and present in *every* well-formed turn.
    The exit-side ``scan_output_patterns`` must run on the marker-stripped
    text so the audit log isn't flooded with false-positive
    ``skill_manifest_leak`` hits on every turn."""
    import logging

    text = (
        "Some perfectly normal turn output. The conclusion is X.\n"
        "[STATE: stage=s1 status=completed user_action=none]"
    )
    client = _FakeClient([_turn(text)])
    audit_logger = logging.getLogger("audit")
    audit_logger.addHandler(caplog.handler)
    audit_logger.setLevel(logging.WARNING)
    try:
        await stream_mod._consume_stream(client)  # type: ignore[arg-type]
    finally:
        audit_logger.removeHandler(caplog.handler)
    audit_messages = [r.getMessage() for r in caplog.records if r.name == "audit"]
    skill_manifest_hits = [m for m in audit_messages if "skill_manifest_leak" in m]
    assert not skill_manifest_hits, (
        "trailing CSIP marker must not trigger skill_manifest_leak audit; "
        f"got: {skill_manifest_hits}"
    )


@pytest.mark.asyncio
async def test_collect_turn_parses_marker_on_first_pass():
    text = "Working on it. [STATE: stage=s1 status=in_progress user_action=none]"
    client = _FakeClient([_turn(text)])
    catalog = StageCatalog(stage_labels={"s1": "First"})
    result = await stream_mod.collect_turn(client, catalog, timeout=5)  # type: ignore[arg-type]

    assert result["session_state"]["status"] == "in_progress"
    assert result["session_state"]["stage_label"] == "First"
    assert result["done"] is False
    assert result["sdk_session_id"] == "sdk-x"
    assert result["message"] == "Working on it."  # marker stripped
    assert client.queries == []  # no retry


# ---------------------------------------------------------------------------
# Phase 1 audit shape — STATE_SOURCE captures source / status / retry /
# tool_reason / session, so ops can distinguish "model never called the
# tool" (tool_reason=no_marker) from "model called but args invalid"
# (tool_reason=invalid_status etc.) without losing it to the prose fallback.
# ---------------------------------------------------------------------------


def _report_state_block(**args) -> _FakeToolUseBlock:
    return _FakeToolUseBlock("mcp__platform__report_state", input=args)


def _turn_with_tool(text: str, tool_block: _FakeToolUseBlock | None) -> list:
    """Like _turn() but injects a report_state tool_use block in the assistant message."""
    blocks: list = [_FakeTextBlock(text)]
    if tool_block is not None:
        blocks.append(tool_block)
    return [
        _FakeAssistantMessage(blocks),
        _FakeResultMessage(session_id="sdk-x", duration_ms=50, cost_usd=0.001),
    ]


def _state_source_lines(records: list) -> list[str]:
    return [
        r.getMessage()
        for r in records
        if r.name == "audit" and r.getMessage().startswith("STATE_SOURCE")
    ]


@pytest.mark.asyncio
async def test_audit_state_source_tool_use_success(caplog):
    """Valid tool_use args → source=tool_use, tool_reason=- (no failure to report)."""
    import logging

    tool = _report_state_block(stage_id="s1", status="in_progress", user_action="none")
    client = _FakeClient([_turn_with_tool("doing work.", tool)])
    audit = logging.getLogger("audit")
    audit.addHandler(caplog.handler)
    audit.setLevel(logging.INFO)
    try:
        await stream_mod.collect_turn(client, StageCatalog(), timeout=5)  # type: ignore[arg-type]
    finally:
        audit.removeHandler(caplog.handler)
    lines = _state_source_lines(caplog.records)
    assert len(lines) == 1
    line = lines[0]
    assert "source=tool_use" in line
    assert "status=in_progress" in line
    assert "retry=False" in line
    assert "tool_reason=-" in line
    assert (
        "session=" in line
    )  # value depends on contextvar; just verify field is present


@pytest.mark.asyncio
async def test_audit_state_source_tool_malformed_then_prose(caplog):
    """tool_use args invalid AND prose marker present → source=prose,
    tool_reason=invalid_status. This is the diagnostic case Phase 2 needs."""
    import logging

    bad_tool = _report_state_block(
        stage_id="s1",
        status="made_up",
        user_action="none",
    )
    text_with_prose = "doing. [STATE: stage=s1 status=in_progress user_action=none]"
    client = _FakeClient([_turn_with_tool(text_with_prose, bad_tool)])
    audit = logging.getLogger("audit")
    audit.addHandler(caplog.handler)
    audit.setLevel(logging.INFO)
    try:
        result = await stream_mod.collect_turn(client, StageCatalog(), timeout=5)  # type: ignore[arg-type]
    finally:
        audit.removeHandler(caplog.handler)
    # Prose won the parse (tool was malformed)
    assert result["session_state"]["status"] == "in_progress"
    lines = _state_source_lines(caplog.records)
    assert len(lines) == 1
    line = lines[0]
    assert "source=prose" in line
    assert "tool_reason=invalid_status" in line, line


@pytest.mark.asyncio
async def test_audit_state_source_no_tool_call(caplog):
    """No tool_use call → tool_reason=no_marker. Prose marker present → source=prose."""
    import logging

    client = _FakeClient(
        [_turn("doing. [STATE: stage=s1 status=in_progress user_action=none]")]
    )
    audit = logging.getLogger("audit")
    audit.addHandler(caplog.handler)
    audit.setLevel(logging.INFO)
    try:
        await stream_mod.collect_turn(client, StageCatalog(), timeout=5)  # type: ignore[arg-type]
    finally:
        audit.removeHandler(caplog.handler)
    line = _state_source_lines(caplog.records)[0]
    assert "source=prose" in line
    assert "tool_reason=no_marker" in line


@pytest.mark.asyncio
async def test_audit_state_source_prose_wins_over_valid_tool(caplog):
    """LOCKED architectural invariant (docs/91 §15): when BOTH prose marker
    AND a valid tool_use call are present, prose wins. The tool_use call
    is still recorded (tool_reason=- meaning successfully parsed) but does
    not take precedence. This was the inverse before B; reverting this
    behavior would re-enable the Phase 1 failure modes."""
    import logging

    tool = _report_state_block(stage_id="s1", status="in_progress", user_action="none")
    text_with_prose = "doing. [STATE: stage=s1 status=in_progress user_action=none]"
    client = _FakeClient([_turn_with_tool(text_with_prose, tool)])
    audit = logging.getLogger("audit")
    audit.addHandler(caplog.handler)
    audit.setLevel(logging.INFO)
    try:
        await stream_mod.collect_turn(client, StageCatalog(), timeout=5)  # type: ignore[arg-type]
    finally:
        audit.removeHandler(caplog.handler)
    line = _state_source_lines(caplog.records)[0]
    assert "source=prose" in line, line
    # tool_reason="-" means tool_use parser parsed successfully (no error)
    assert "tool_reason=-" in line, line
    # prose_also makes less sense in this scheme (both present is normal); the
    # row still records the fact for backward-compat with audit consumers.
    assert "prose_also=true" in line, line


@pytest.mark.asyncio
async def test_collect_turn_propagates_skill_loaded_flag():
    text = "Loaded. [STATE: stage=s1 status=in_progress user_action=none]"
    client = _FakeClient([_turn(text, skill_use=True)])
    result = await stream_mod.collect_turn(client, StageCatalog(), timeout=5)  # type: ignore[arg-type]
    assert result["skill_loaded"] is True


@pytest.mark.asyncio
async def test_collect_turn_dedupes_repeated_text_chunks(monkeypatch):
    """Streaming SDKs sometimes re-emit the same TextBlock — collect_turn dedups."""
    repeated = [
        _FakeAssistantMessage([_FakeTextBlock("hello")]),
        _FakeAssistantMessage([_FakeTextBlock("hello")]),  # dup
        _FakeAssistantMessage(
            [_FakeTextBlock("[STATE: stage=s1 status=in_progress user_action=none]")]
        ),
        _FakeResultMessage(session_id="sdk-x", duration_ms=10, cost_usd=0.0),
    ]
    client = _FakeClient([repeated])
    result = await stream_mod.collect_turn(client, StageCatalog(), timeout=5)  # type: ignore[arg-type]
    assert result["message"].count("hello") == 1


# ---------------------------------------------------------------------------
# Retry path (TD-006)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_collect_turn_retries_when_marker_missing():
    first = _turn(
        "I forgot the marker.", session_id="sdk-x", duration_ms=50, cost_usd=0.005
    )
    retry = _turn(
        "[STATE: stage=s1 status=completed user_action=none]",
        session_id="sdk-y",
        duration_ms=20,
        cost_usd=0.001,
    )
    client = _FakeClient([first, retry])
    result = await stream_mod.collect_turn(client, StageCatalog(), timeout=5)  # type: ignore[arg-type]

    assert result["session_state"]["status"] == "completed"
    assert result["done"] is True
    assert len(client.queries) == 1


@pytest.mark.asyncio
async def test_collect_turn_keeps_first_prose_after_retry():
    """The user-visible body must come from the first turn; the retry is only the marker."""
    first = _turn(
        "Here is my analysis.", session_id="sdk-x", duration_ms=50, cost_usd=0.005
    )
    retry = _turn(
        "[STATE: stage=s1 status=completed user_action=none]",
        session_id="sdk-y",
        duration_ms=20,
        cost_usd=0.001,
    )
    client = _FakeClient([first, retry])
    result = await stream_mod.collect_turn(client, StageCatalog(), timeout=5)  # type: ignore[arg-type]

    assert "Here is my analysis." in result["message"]
    assert "[STATE:" not in result["message"]


@pytest.mark.asyncio
async def test_collect_turn_retry_carries_sdk_session_from_retry_when_present():
    first = _turn("forgot marker", session_id="sdk-first")
    retry = _turn(
        "[STATE: stage=s1 status=completed user_action=none]",
        session_id="sdk-retry",
    )
    client = _FakeClient([first, retry])
    result = await stream_mod.collect_turn(client, StageCatalog(), timeout=5)  # type: ignore[arg-type]
    assert result["sdk_session_id"] == "sdk-retry"


@pytest.mark.asyncio
async def test_collect_turn_retry_falls_back_to_unstructured():
    first = _turn("no marker")
    retry = _turn("still no marker")
    client = _FakeClient([first, retry])
    result = await stream_mod.collect_turn(client, StageCatalog(), timeout=5)  # type: ignore[arg-type]

    assert result["session_state"]["status"] == "unstructured"
    assert result["done"] is False


@pytest.mark.asyncio
async def test_collect_turn_skips_retry_when_disabled():
    client = _FakeClient([_turn("no marker")])
    result = await stream_mod.collect_turn(
        client,
        StageCatalog(),
        timeout=5,
        allow_retry=False,  # type: ignore[arg-type]
    )
    assert result["session_state"]["status"] == "unstructured"
    assert client.queries == []


# ---------------------------------------------------------------------------
# Cost / duration accounting after retry
# ---------------------------------------------------------------------------


def test_merge_retry_frame_sums_cost_and_duration():
    first = stream_mod._TurnFrame(
        text="t1",
        skill_loaded=False,
        sdk_session_id="a",
        duration_ms=100,
        cost_usd=0.5,
    )
    retry = stream_mod._TurnFrame(
        text="t2",
        skill_loaded=False,
        sdk_session_id="b",
        duration_ms=50,
        cost_usd=0.2,
    )
    merged = stream_mod._merge_retry_frame(first, retry)
    assert merged.duration_ms == 150
    assert merged.cost_usd == pytest.approx(0.7)
    assert merged.sdk_session_id == "b"


def test_merge_retry_frame_preserves_first_session_when_retry_missing_it():
    first = stream_mod._TurnFrame(
        text="t1",
        skill_loaded=False,
        sdk_session_id="a",
        duration_ms=100,
        cost_usd=0.1,
    )
    retry = stream_mod._TurnFrame(
        text="t2",
        skill_loaded=False,
        sdk_session_id=None,
        duration_ms=None,
        cost_usd=None,
    )
    merged = stream_mod._merge_retry_frame(first, retry)
    assert merged.sdk_session_id == "a"
    assert merged.duration_ms == 100
    assert merged.cost_usd == pytest.approx(0.1)


def test_merge_retry_frame_returns_none_for_both_none():
    first = stream_mod._TurnFrame(
        text="",
        skill_loaded=False,
        sdk_session_id=None,
        duration_ms=None,
        cost_usd=None,
    )
    retry = stream_mod._TurnFrame(
        text="",
        skill_loaded=False,
        sdk_session_id=None,
        duration_ms=None,
        cost_usd=None,
    )
    merged = stream_mod._merge_retry_frame(first, retry)
    assert merged.duration_ms is None
    assert merged.cost_usd is None


# ---------------------------------------------------------------------------
# Timeout
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_collect_turn_raises_timeout_when_stream_hangs(monkeypatch):
    class _HangingStream:
        def __aiter__(self):
            return self

        async def __anext__(self):
            await asyncio.sleep(10)
            raise StopAsyncIteration

    class _HangingClient:
        async def query(self, prompt: str) -> None:
            return None

        def receive_response(self):
            return _HangingStream()

    with pytest.raises(asyncio.TimeoutError):
        await stream_mod.collect_turn(_HangingClient(), StageCatalog(), timeout=1)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# CSIP retry nudge content — strong stop-and-emit-marker framing. Earlier
# versions of the prompt let the model interpret the nudge as a "continue
# the workflow" signal; pin the escalation phrases so a future tone-down
# (e.g. "make it less aggressive") doesn't silently regress the failure
# mode that motivated the rewrite.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "phrase",
    [
        "STOP",
        "Do not continue the workflow",
        "Do not advance to the next stage",
        "Do not call any tool",
        "for the turn you just finished",
        "state-machine snapshot",
        "declared terminal stage",
        "exact stage_id from the workflow context",
        "ONLY that single marker line",
    ],
)
def test_retry_nudge_carries_explicit_stop_directives(phrase):
    """Each phrase corresponds to a previously-observed failure mode in
    audit logs. Removing any one of them silently re-opens the door for
    that mode (e.g. dropping ``Do not call any tool`` lets the model
    relaunch KB queries during retry instead of emitting the marker)."""
    assert phrase in marker_retry_mod.RETRY_NUDGE


@pytest.mark.asyncio
async def test_retry_nudge_actually_dispatched_to_client_with_stop_directives():
    """End-to-end: when retry fires, the *exact* escalated nudge text
    reaches ``client.query`` — not a watered-down version that a future
    refactor might assemble in a wrapper. Pin via prefix match so test
    is robust to whitespace tweaks but catches semantic regression."""
    text_no_marker = "Stage 3.5 done. Now I proceed to Stage 4..."
    text_with_marker = "[STATE: stage=s1 status=completed user_action=none]"
    client = _FakeClient(
        [
            [
                _FakeAssistantMessage([_FakeTextBlock(text_no_marker)]),
                _FakeResultMessage(),
            ],
            [
                _FakeAssistantMessage([_FakeTextBlock(text_with_marker)]),
                _FakeResultMessage(),
            ],
        ]
    )
    await stream_mod.collect_turn(client, StageCatalog(), timeout=5)  # type: ignore[arg-type]
    assert len(client.queries) == 1
    nudge_sent = client.queries[0]
    # Three smoke signals — anchor (turn header), middle (stop block),
    # tail (output discipline). Together they prove the *whole* prompt
    # made it across, not just the opening sentence.
    assert "did not include the required [STATE: ...] marker" in nudge_sent
    assert "STOP. Do not continue the workflow" in nudge_sent
    assert "state-machine snapshot" in nudge_sent
    assert "declared terminal stage" in nudge_sent
    assert "exact stage_id from the workflow context" in nudge_sent
    assert "ONLY that single marker line" in nudge_sent


# ---------------------------------------------------------------------------
# CSIP retry audit log — structured "result" line for retry-frequency
# analysis (count, success-rate, which stage triggers most often).
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_collect_turn_logs_retry_result_on_success(caplog):
    """When retry rescues a missing marker, audit log must record
    ``outcome=success`` plus the resolved stage/gate so ops can grep
    "how often does retry actually save the turn"."""
    import logging

    text_no_marker = "I forgot the marker line."
    text_with_marker = "[STATE: stage=s1 status=in_progress user_action=none]"
    client = _FakeClient(
        [
            # First turn: no marker → triggers retry
            [
                _FakeAssistantMessage([_FakeTextBlock(text_no_marker)]),
                _FakeResultMessage(),
            ],
            # Retry turn: marker present
            [
                _FakeAssistantMessage([_FakeTextBlock(text_with_marker)]),
                _FakeResultMessage(duration_ms=12345),
            ],
        ]
    )
    app_logger = logging.getLogger("api.chat.turn")
    app_logger.addHandler(caplog.handler)
    app_logger.setLevel(logging.INFO)
    try:
        await stream_mod.collect_turn(
            client, StageCatalog(stage_labels={"s1": "First"}), timeout=5
        )  # type: ignore[arg-type]
    finally:
        app_logger.removeHandler(caplog.handler)
    log = "\n".join(r.getMessage() for r in caplog.records)
    assert "[csip-retry] no valid marker" in log
    assert "[csip-retry-result]" in log
    assert "outcome=success" in log
    assert "stage_after=s1" in log
    assert "status_after=in_progress" in log
    # retry_duration_ms surfaces the SECOND turn's duration (12345), not
    # the merged total — useful for pinpointing which retries are slow.
    assert "retry_duration_ms=12345" in log


@pytest.mark.asyncio
async def test_collect_turn_logs_retry_result_on_fallback(caplog):
    """When retry ALSO fails to produce a marker (model goes off-script
    a second time), the turn degrades to ``unstructured`` and the audit
    row must record ``outcome=fallback_unstructured`` so ops can spot
    pathological skills where the model never recovers."""
    import logging

    bad_text = "still no marker, sorry"
    client = _FakeClient(
        [
            [_FakeAssistantMessage([_FakeTextBlock(bad_text)]), _FakeResultMessage()],
            [
                _FakeAssistantMessage([_FakeTextBlock(bad_text)]),
                _FakeResultMessage(duration_ms=999),
            ],
        ]
    )
    app_logger = logging.getLogger("api.chat.turn")
    app_logger.addHandler(caplog.handler)
    app_logger.setLevel(logging.INFO)
    try:
        result = await stream_mod.collect_turn(client, StageCatalog(), timeout=5)  # type: ignore[arg-type]
    finally:
        app_logger.removeHandler(caplog.handler)
    log = "\n".join(r.getMessage() for r in caplog.records)
    assert "[csip-retry-result]" in log
    assert "outcome=fallback_unstructured" in log
    assert "retry_duration_ms=999" in log
    # And the turn really did degrade to default state.
    assert result["session_state"]["status"] == "unstructured"


@pytest.mark.asyncio
async def test_collect_turn_does_not_log_retry_result_when_no_retry(caplog):
    """Pin: the structured retry audit row is exclusive to retry-triggered
    turns. Healthy turns must stay quiet to keep the audit log signal-rich
    (otherwise ``grep "[csip-retry-result]"`` ratio is meaningless)."""
    import logging

    text = "ok\n[STATE: stage=s1 status=completed user_action=none]"
    client = _FakeClient([_turn(text)])
    app_logger = logging.getLogger("api.chat.turn")
    app_logger.addHandler(caplog.handler)
    app_logger.setLevel(logging.INFO)
    try:
        await stream_mod.collect_turn(client, StageCatalog(), timeout=5)  # type: ignore[arg-type]
    finally:
        app_logger.removeHandler(caplog.handler)
    log = "\n".join(r.getMessage() for r in caplog.records)
    assert "[csip-retry-result]" not in log
    assert "[csip-retry]" not in log


@pytest.mark.asyncio
async def test_collect_turn_does_not_log_retry_result_when_retry_disabled(caplog):
    """``allow_retry=False`` short-circuits the retry path entirely — no
    nudge sent, no retry audit row. Pin so a refactor that always emits
    the audit row (even for the bypass path) doesn't spam the log."""
    import logging

    bad_text = "no marker here"
    client = _FakeClient(
        [
            [_FakeAssistantMessage([_FakeTextBlock(bad_text)]), _FakeResultMessage()],
        ]
    )
    app_logger = logging.getLogger("api.chat.turn")
    app_logger.addHandler(caplog.handler)
    app_logger.setLevel(logging.INFO)
    try:
        await stream_mod.collect_turn(
            client,
            StageCatalog(),
            timeout=5,
            allow_retry=False,  # type: ignore[arg-type]
        )
    finally:
        app_logger.removeHandler(caplog.handler)
    log = "\n".join(r.getMessage() for r in caplog.records)
    assert "[csip-retry-result]" not in log
    assert "[csip-retry]" not in log


# ---------------------------------------------------------------------------
# CSIP retry timeout scaling — fixed regression where heavy projects (datavibe
# 1800s base) hit a 60s retry cap and surfaced as ``TimeoutError("")`` →
# empty ``turn_error``. The retry now scales as ``main_timeout // 4`` with a
# 60s floor so per-project overrides propagate naturally.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "main_timeout,expected",
    [
        (60, 60),  # tiny project: floor wins, retry == floor
        (240, 60),  # 60 vs 60 — boundary; floor still applies
        (300, 75),  # default project: 75s — small bump above floor
        (600, 150),  # medium: 150s
        (1800, 450),  # datavibe: 450s — was the empirically-failing regression
        (3600, 900),  # extreme: 15min retry, still bounded by main wait
    ],
)
def test_compute_retry_timeout_scales_with_main_timeout(main_timeout, expected):
    """Pin the proportional retry-budget formula. The 60s floor protects
    small projects from arithmetic underflows; the //4 ratio gives heavy
    workloads enough headroom for the model to finish stage output during
    the retry pass instead of being killed mid-write."""
    assert marker_retry_mod.compute_retry_timeout(main_timeout) == expected


def test_retry_timeout_floor_is_at_least_one_minute():
    """Defensive: regardless of how small the main timeout shrinks (operator
    typo, env override of 5), the retry floor is 60s. Going below that
    would force the model to emit the marker faster than network latency
    + first-token time on a normal API call."""
    assert marker_retry_mod.compute_retry_timeout(0) >= 60
    assert marker_retry_mod.compute_retry_timeout(1) >= 60


# ---------------------------------------------------------------------------
# Server tool blocks + RateLimitEvent — claude-agent-sdk 0.1.65 / receive-
# stream additions; previously silently dropped by the isinstance chain.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_consume_stream_logs_server_tool_use(caplog):
    """ServerToolUseBlock used to flow as ``content=[]`` on older SDKs. After
    0.1.65 they reach the consumer; ``_consume_stream`` must log them so
    operators can audit advisor / web_search / code_execution invocations."""
    import logging

    blocks = [
        _FakeServerToolUseBlock(
            name="advisor", id="adv-1", input={"question": "best practice for X"}
        ),
        _FakeTextBlock("done\n[STATE: stage=s1 status=completed user_action=none]"),
    ]
    client = _FakeClient([[_FakeAssistantMessage(blocks), _FakeResultMessage()]])

    app_logger = logging.getLogger("api.chat.turn")
    app_logger.addHandler(caplog.handler)
    app_logger.setLevel(logging.INFO)
    try:
        await stream_mod._consume_stream(client)  # type: ignore[arg-type]  # type: ignore[arg-type]
    finally:
        app_logger.removeHandler(caplog.handler)

    log = "\n".join(r.getMessage() for r in caplog.records)
    assert "[turn-server-tool-use]" in log
    assert "advisor" in log
    assert "adv-1" in log


@pytest.mark.asyncio
async def test_consume_stream_logs_server_tool_result(caplog):
    import logging

    blocks = [
        _FakeServerToolResultBlock(
            tool_use_id="srv-9", content={"results": ["a", "b"]}
        ),
        _FakeTextBlock("ok\n[STATE: stage=s1 status=completed user_action=none]"),
    ]
    client = _FakeClient([[_FakeAssistantMessage(blocks), _FakeResultMessage()]])

    app_logger = logging.getLogger("api.chat.turn")
    app_logger.addHandler(caplog.handler)
    app_logger.setLevel(logging.INFO)
    try:
        await stream_mod._consume_stream(client)  # type: ignore[arg-type]  # type: ignore[arg-type]
    finally:
        app_logger.removeHandler(caplog.handler)

    log = "\n".join(r.getMessage() for r in caplog.records)
    assert "[turn-server-tool-result]" in log
    assert "srv-9" in log


@pytest.mark.asyncio
async def test_collect_turn_logs_context_usage_when_enabled(caplog, monkeypatch):
    """Pin the observability hook: ``client.get_context_usage()`` is called
    once per ``collect_turn`` and the result lands in ``logs/agent.log`` as
    ``[context-usage]`` with model + percentage + auto-compact state.
    Without this, ops can't see a session approaching auto-compact (which
    silently changes prior turns into summaries)."""
    import logging

    class _Client(_FakeClient):
        def __init__(self, batches):
            super().__init__(batches)
            self.context_calls = 0

        async def get_context_usage(self):
            self.context_calls += 1
            return {
                "model": "claude-opus-4-7",
                "totalTokens": 12345,
                "maxTokens": 200000,
                "percentage": 0.06,
                "isAutoCompactEnabled": True,
                "rawMaxTokens": 200000,
                "categories": [],
                "memoryFiles": [],
                "mcpTools": [],
                "agents": [],
                "gridRows": [],
            }

    text = "ok\n[STATE: stage=s1 status=completed user_action=none]"
    client = _Client([_turn(text)])

    monkeypatch.setattr(context_usage_mod, "_CONTEXT_USAGE_PROBE_ENABLED", True)
    app_logger = logging.getLogger("api.chat.turn")
    app_logger.addHandler(caplog.handler)
    app_logger.setLevel(logging.INFO)
    try:
        await stream_mod.collect_turn(client, StageCatalog(), timeout=5)  # type: ignore[arg-type]
    finally:
        app_logger.removeHandler(caplog.handler)

    assert client.context_calls == 1
    log = "\n".join(r.getMessage() for r in caplog.records)
    assert "[context-usage]" in log
    assert "claude-opus-4-7" in log
    # percentage is rendered as a percent (0.06 → "6.00%")
    assert "6.00%" in log
    assert "auto_compact=True" in log


@pytest.mark.asyncio
async def test_collect_turn_normalizes_percentage_shape_fraction(caplog, monkeypatch):
    """SDK semantics for ``percentage``: fraction in [0, 1]. ``log_context_usage``
    multiplies by 100 to render a human-readable %. Pin the heuristic so a
    refactor that double-multiplies (or drops the multiply) is caught."""
    import logging

    class _Client(_FakeClient):
        async def get_context_usage(self):
            return {
                "model": "m",
                "totalTokens": 100,
                "maxTokens": 1000,
                "percentage": 0.5,
                "isAutoCompactEnabled": False,
                "rawMaxTokens": 1000,
                "categories": [],
                "memoryFiles": [],
                "mcpTools": [],
                "agents": [],
                "gridRows": [],
            }

    text = "ok\n[STATE: stage=s1 status=completed user_action=none]"
    client = _Client([_turn(text)])
    monkeypatch.setattr(context_usage_mod, "_CONTEXT_USAGE_PROBE_ENABLED", True)
    app_logger = logging.getLogger("api.chat.turn")
    app_logger.addHandler(caplog.handler)
    app_logger.setLevel(logging.INFO)
    try:
        await stream_mod.collect_turn(client, StageCatalog(), timeout=5)  # type: ignore[arg-type]
    finally:
        app_logger.removeHandler(caplog.handler)
    log = "\n".join(r.getMessage() for r in caplog.records)
    assert "pct=50.00%" in log


@pytest.mark.asyncio
async def test_collect_turn_normalizes_percentage_shape_already_percent(
    caplog, monkeypatch
):
    """If the SDK ever returns an already-formatted percentage (>1), the
    heuristic must NOT multiply again. Defensive — protects against a
    silent SDK shape change that would otherwise log "5000.00%"."""
    import logging

    class _Client(_FakeClient):
        async def get_context_usage(self):
            return {
                "model": "m",
                "totalTokens": 100,
                "maxTokens": 1000,
                "percentage": 50.0,
                "isAutoCompactEnabled": False,
                "rawMaxTokens": 1000,
                "categories": [],
                "memoryFiles": [],
                "mcpTools": [],
                "agents": [],
                "gridRows": [],
            }

    text = "ok\n[STATE: stage=s1 status=completed user_action=none]"
    client = _Client([_turn(text)])
    monkeypatch.setattr(context_usage_mod, "_CONTEXT_USAGE_PROBE_ENABLED", True)
    app_logger = logging.getLogger("api.chat.turn")
    app_logger.addHandler(caplog.handler)
    app_logger.setLevel(logging.INFO)
    try:
        await stream_mod.collect_turn(client, StageCatalog(), timeout=5)  # type: ignore[arg-type]
    finally:
        app_logger.removeHandler(caplog.handler)
    log = "\n".join(r.getMessage() for r in caplog.records)
    assert "pct=50.00%" in log
    assert "5000.00%" not in log  # explicit guard against double-multiply


@pytest.mark.asyncio
async def test_collect_turn_context_usage_handles_missing_fields(caplog, monkeypatch):
    """The SDK can return a partial response — e.g. when the CLI hasn't
    populated ``apiUsage`` yet. The probe must format defaults instead of
    raising a TypeError on ``None`` formatting."""
    import logging

    class _Client(_FakeClient):
        async def get_context_usage(self):
            return {}  # everything missing

    text = "ok\n[STATE: stage=s1 status=completed user_action=none]"
    client = _Client([_turn(text)])
    monkeypatch.setattr(context_usage_mod, "_CONTEXT_USAGE_PROBE_ENABLED", True)
    app_logger = logging.getLogger("api.chat.turn")
    app_logger.addHandler(caplog.handler)
    app_logger.setLevel(logging.INFO)
    try:
        await stream_mod.collect_turn(client, StageCatalog(), timeout=5)  # type: ignore[arg-type]
    finally:
        app_logger.removeHandler(caplog.handler)
    log = "\n".join(r.getMessage() for r in caplog.records)
    # Must format with defaults, not raise.
    assert "[context-usage]" in log
    assert "pct=0.00%" in log


@pytest.mark.asyncio
async def test_consume_stream_handles_rate_limit_before_assistant_message(caplog):
    """SDK ordering is not strictly defined — a RateLimitEvent may arrive
    before any AssistantMessage if the upstream rejects on first token. The
    consumer must not crash; should log audit + then keep draining the
    stream until a ResultMessage arrives."""
    import logging

    rate_event = _FakeRateLimitEvent()
    client = _FakeClient(
        [
            [
                rate_event,  # arrives first
                _FakeAssistantMessage(
                    [
                        _FakeTextBlock(
                            "got it\n[STATE: stage=s1 status=completed user_action=none]"
                        )
                    ]
                ),
                _FakeResultMessage(),
            ]
        ]
    )
    app_logger = logging.getLogger("api.chat.turn")
    app_logger.addHandler(caplog.handler)
    app_logger.setLevel(logging.WARNING)
    try:
        frame = await stream_mod._consume_stream(client)  # type: ignore[arg-type]
    finally:
        app_logger.removeHandler(caplog.handler)
    log = "\n".join(r.getMessage() for r in caplog.records)
    assert "[turn-rate-limit]" in log
    # Text from later AssistantMessage still landed.
    assert "got it" in frame.text


@pytest.mark.asyncio
async def test_consume_stream_handles_multiple_server_tool_blocks_in_one_message(
    caplog,
):
    """A single AssistantMessage can carry multiple ServerToolUseBlocks
    when the model batches advisor / web_search calls. Each must be logged
    independently — pin the loop body so a refactor that early-breaks the
    block iteration is caught."""
    import logging

    blocks = [
        _FakeServerToolUseBlock(name="web_search", id="srv-A"),
        _FakeServerToolUseBlock(name="advisor", id="srv-B"),
        _FakeServerToolUseBlock(name="code_execution", id="srv-C"),
        _FakeTextBlock("done\n[STATE: stage=s1 status=completed user_action=none]"),
    ]
    client = _FakeClient([[_FakeAssistantMessage(blocks), _FakeResultMessage()]])
    app_logger = logging.getLogger("api.chat.turn")
    app_logger.addHandler(caplog.handler)
    app_logger.setLevel(logging.INFO)
    try:
        await stream_mod._consume_stream(client)  # type: ignore[arg-type]  # type: ignore[arg-type]
    finally:
        app_logger.removeHandler(caplog.handler)
    log = "\n".join(r.getMessage() for r in caplog.records)
    for sid in ("srv-A", "srv-B", "srv-C"):
        assert sid in log, f"server tool {sid} dropped — loop iteration broken?"


@pytest.mark.asyncio
async def test_collect_turn_skips_context_usage_when_disabled(monkeypatch):
    class _Client(_FakeClient):
        def __init__(self, batches):
            super().__init__(batches)
            self.context_calls = 0

        async def get_context_usage(self):
            self.context_calls += 1
            return {}

    text = "ok\n[STATE: stage=s1 status=completed user_action=none]"
    client = _Client([_turn(text)])

    monkeypatch.setattr(context_usage_mod, "_CONTEXT_USAGE_PROBE_ENABLED", False)
    await stream_mod.collect_turn(client, StageCatalog(), timeout=5)  # type: ignore[arg-type]
    assert client.context_calls == 0, "probe must not run when CONTEXT_USAGE_PROBE=0"


@pytest.mark.asyncio
async def test_collect_turn_swallows_context_usage_errors(monkeypatch):
    """The probe must NEVER fail a turn — a flaky CLI control channel,
    transient timeout, or attribute mismatch should degrade silently."""

    class _Client(_FakeClient):
        async def get_context_usage(self):
            raise RuntimeError("control channel closed")

    text = "ok\n[STATE: stage=s1 status=completed user_action=none]"
    client = _Client([_turn(text)])
    monkeypatch.setattr(context_usage_mod, "_CONTEXT_USAGE_PROBE_ENABLED", True)
    # Must not raise.
    result = await stream_mod.collect_turn(client, StageCatalog(), timeout=5)  # type: ignore[arg-type]
    assert result["done"] is True


@pytest.mark.asyncio
async def test_collect_turn_swallows_context_usage_timeout(monkeypatch):
    """A stuck ``get_context_usage()`` must not extend turn duration past
    the configured probe timeout."""

    class _Client(_FakeClient):
        async def get_context_usage(self):
            await asyncio.sleep(10)
            return {}

    text = "ok\n[STATE: stage=s1 status=completed user_action=none]"
    client = _Client([_turn(text)])
    monkeypatch.setattr(context_usage_mod, "_CONTEXT_USAGE_PROBE_ENABLED", True)
    monkeypatch.setattr(context_usage_mod, "_CONTEXT_USAGE_PROBE_TIMEOUT", 0.05)
    result = await stream_mod.collect_turn(client, StageCatalog(), timeout=5)  # type: ignore[arg-type]
    assert result["done"] is True


class _FakeStreamEvent:
    def __init__(
        self, *, event=None, uuid="ev-1", session_id="sdk-x", parent_tool_use_id=None
    ):
        self.event = event or {
            "type": "content_block_delta",
            "delta": {"type": "text_delta", "text": "tok"},
        }
        self.uuid = uuid
        self.session_id = session_id
        self.parent_tool_use_id = parent_tool_use_id


@pytest.mark.asyncio
async def test_consume_stream_drops_partial_stream_events(monkeypatch):
    """When ``include_partial_messages=True`` is flipped on, the batch
    consumer must not crash. It aggregates on AssistantMessage / TextBlock
    boundaries; partials are dropped silently."""
    monkeypatch.setattr(stream_mod, "StreamEvent", _FakeStreamEvent)

    blocks = [
        _FakeTextBlock(
            "hello world\n[STATE: stage=s1 status=completed user_action=none]"
        )
    ]
    client = _FakeClient(
        [
            [
                _FakeAssistantMessage(blocks),
                _FakeStreamEvent(),
                _FakeStreamEvent(event={"type": "message_stop"}),
                _FakeResultMessage(session_id="sdk-x", duration_ms=10, cost_usd=0.0),
            ]
        ]
    )
    frame = await stream_mod._consume_stream(client)  # type: ignore[arg-type]
    assert "hello world" in frame.text


@pytest.mark.asyncio
async def test_consume_stream_logs_api_error_status_on_errored_result(caplog):
    """``ResultMessage(is_error=True, api_error_status=429)`` is the only
    safe-to-log signal we have for upstream rate limits / backend 5xx (raw
    error text from upstream may leak prompt fragments). Pin: log line
    must carry the HTTP status, subtype, and stop_reason — those three
    classify the failure for ops without echoing model output."""
    import logging

    blocks = [
        _FakeTextBlock(
            "I tried but the call failed.\n[STATE: stage=s1 status=blocked user_action=retry]"
        )
    ]
    client = _FakeClient(
        [
            [
                _FakeAssistantMessage(blocks),
                _FakeResultMessage(
                    is_error=True,
                    api_error_status=429,
                    subtype="error_during_execution",
                    stop_reason="rate_limit",
                ),
            ]
        ]
    )
    app_logger = logging.getLogger("api.chat.turn")
    app_logger.addHandler(caplog.handler)
    app_logger.setLevel(logging.WARNING)
    try:
        await stream_mod._consume_stream(client)  # type: ignore[arg-type]  # type: ignore[arg-type]
    finally:
        app_logger.removeHandler(caplog.handler)
    log = "\n".join(r.getMessage() for r in caplog.records)
    assert "[turn-result-error]" in log
    assert "429" in log
    assert "error_during_execution" in log
    assert "rate_limit" in log


@pytest.mark.asyncio
async def test_consume_stream_does_not_log_error_on_success(caplog):
    """The error log line is exclusively for ``is_error=True`` results.
    Successful turns must stay quiet at WARNING — otherwise ops dashboards
    light up red on every healthy turn."""
    import logging

    text = "all good\n[STATE: stage=s1 status=completed user_action=none]"
    client = _FakeClient([_turn(text)])
    app_logger = logging.getLogger("api.chat.turn")
    app_logger.addHandler(caplog.handler)
    app_logger.setLevel(logging.WARNING)
    try:
        await stream_mod._consume_stream(client)  # type: ignore[arg-type]  # type: ignore[arg-type]
    finally:
        app_logger.removeHandler(caplog.handler)
    log = "\n".join(r.getMessage() for r in caplog.records)
    assert "[turn-result-error]" not in log


@pytest.mark.asyncio
async def test_consume_stream_logs_rate_limit_event(caplog):
    """RateLimitEvent shows up interleaved with response messages on quota
    pressure; we record it as audit-only (non-blocking) so operators can
    spot when a slow turn was actually a rate-limit warmup."""
    import logging

    rate_event = _FakeRateLimitEvent(
        info=_FakeRateLimitInfo(
            status="allowed_warning",
            rate_limit_type="five_hour",
            utilization=0.95,
            resets_at=1700000000,
        )
    )
    client = _FakeClient(
        [
            [
                _FakeAssistantMessage(
                    [
                        _FakeTextBlock(
                            "ok\n[STATE: stage=s1 status=completed user_action=none]"
                        )
                    ]
                ),
                rate_event,
                _FakeResultMessage(),
            ]
        ]
    )

    app_logger = logging.getLogger("api.chat.turn")
    app_logger.addHandler(caplog.handler)
    app_logger.setLevel(logging.WARNING)
    try:
        frame = await stream_mod._consume_stream(client)  # type: ignore[arg-type]
    finally:
        app_logger.removeHandler(caplog.handler)

    log = "\n".join(r.getMessage() for r in caplog.records)
    assert "[turn-rate-limit]" in log
    assert "allowed_warning" in log
    # The RateLimitEvent must NOT corrupt the turn frame — the response
    # text is still collected from the AssistantMessage.
    assert "ok" in frame.text


@pytest.mark.asyncio
async def test_consume_stream_hides_upstream_error_surfaced_as_textblock():
    """Regression: an upstream 403/quota body the CLI surfaces as an assistant
    TextBlock must not reach the user-facing text. It used to ride out verbatim
    because the safe_result_message guard only covered the ResultMessage path —
    the TextBlock landed in chunks raw, and sanitize_text doesn't redact error
    prose (provider name / billing URL)."""
    raw = (
        "Failed to authenticate. API Error: 403 You've reached your usage "
        "limit for this billing cycle. Upgrade to get more: "
        "https://www.kimi.com/code/console?from=quota-upgrade"
    )
    client = _FakeClient(
        [
            [
                _FakeAssistantMessage([_FakeTextBlock(raw)]),
                _FakeResultMessage(
                    result=raw,
                    is_error=True,
                    api_error_status=403,
                    subtype="error",
                ),
            ]
        ]
    )
    frame = await stream_mod._consume_stream(client)  # type: ignore[arg-type]
    assert "服务暂时不可用" in frame.text  # safe fallback present
    low = frame.text.lower()
    for leak in (
        "kimi",
        "usage limit",
        "failed to authenticate",
        "quota-upgrade",
        "upgrade to get more",
    ):
        assert leak not in low, f"leaked upstream detail {leak!r} in {frame.text!r}"


# ---------------------------------------------------------------------------
# Early-bind durability hook (restart-resumability of a FIRST turn)
#
# The SDK assigns session_id on its first frame, but the platform used to
# persist it only at turn end. A first turn interrupted mid-flight by a
# restart then had no sdk_session_id → reconcile downgraded it to ``error``
# (lost work). The ``on_sdk_session_id`` hook binds it the moment it appears.
# ---------------------------------------------------------------------------


class _RaisingStream:
    """Yields a few messages, then raises — simulates a mid-turn crash/restart."""

    def __init__(self, messages: list, exc: BaseException):
        self._messages = list(messages)
        self._exc = exc

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self._messages:
            return self._messages.pop(0)
        raise self._exc


class _RaisingClient:
    def __init__(self, messages: list, exc: BaseException):
        self._messages = messages
        self._exc = exc

    def receive_response(self):
        return _RaisingStream(self._messages, self._exc)


@pytest.mark.asyncio
async def test_consume_stream_early_binds_session_id_from_first_message():
    """The hook fires with the session_id carried by the first AssistantMessage,
    not the one on the trailing ResultMessage."""
    seen: list[str] = []

    async def _hook(sid: str) -> None:
        seen.append(sid)

    client = _FakeClient(
        [
            [
                _FakeAssistantMessage(
                    [_FakeTextBlock("working...")], session_id="sdk-early"
                ),
                _FakeResultMessage(
                    session_id="sdk-early", duration_ms=10, cost_usd=0.0
                ),
            ]
        ]
    )
    await stream_mod._consume_stream(client, on_sdk_session_id=_hook)  # type: ignore[arg-type]
    assert seen == ["sdk-early"]


@pytest.mark.asyncio
async def test_consume_stream_early_bind_fires_before_turn_completes():
    """Data-loss regression: when the stream dies AFTER the first frame but
    BEFORE the ResultMessage (a restart mid-turn), the hook must already have
    fired — that's what makes the interrupted first turn resumable."""
    seen: list[str] = []

    async def _hook(sid: str) -> None:
        seen.append(sid)

    client = _RaisingClient(
        [_FakeAssistantMessage([_FakeTextBlock("half done")], session_id="sdk-x")],
        RuntimeError("connection reset (restart)"),
    )
    with pytest.raises(RuntimeError):
        await stream_mod._consume_stream(client, on_sdk_session_id=_hook)  # type: ignore[arg-type]
    assert seen == ["sdk-x"], "session_id must be bound before the turn was interrupted"


@pytest.mark.asyncio
async def test_consume_stream_early_bind_fires_exactly_once():
    """One fsync per turn, not per message: the hook fires only on the first
    message that carries a session_id, even across many frames."""
    calls: list[str] = []

    async def _hook(sid: str) -> None:
        calls.append(sid)

    client = _FakeClient(
        [
            [
                _FakeAssistantMessage([_FakeTextBlock("a")], session_id="sdk-1"),
                _FakeAssistantMessage([_FakeTextBlock("b")], session_id="sdk-1"),
                _FakeResultMessage(session_id="sdk-1", duration_ms=10, cost_usd=0.0),
            ]
        ]
    )
    await stream_mod._consume_stream(client, on_sdk_session_id=_hook)  # type: ignore[arg-type]
    assert calls == ["sdk-1"]


@pytest.mark.asyncio
async def test_consume_stream_early_bind_failure_does_not_break_turn():
    """The hook is best-effort durability — a persist failure is swallowed so a
    transient DB write error can't fail an otherwise-healthy turn."""

    async def _hook(sid: str) -> None:
        raise OSError("disk full")

    client = _FakeClient(
        [
            [
                _FakeAssistantMessage([_FakeTextBlock("hello")], session_id="sdk-9"),
                _FakeResultMessage(session_id="sdk-9", duration_ms=10, cost_usd=0.0),
            ]
        ]
    )
    frame = await stream_mod._consume_stream(client, on_sdk_session_id=_hook)  # type: ignore[arg-type]
    assert "hello" in frame.text
    assert frame.sdk_session_id == "sdk-9"
