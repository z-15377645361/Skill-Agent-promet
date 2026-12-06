"""stream_turn — splits SDK output into main + thinking SSE event channels."""

from __future__ import annotations

import asyncio

import pytest

from api.chat import stream_events as se
from api.csip import StageCatalog

# ---------------------------------------------------------------------------
# Fake SDK objects — same shape collect_turn / stream_turn expect via isinstance.
# ---------------------------------------------------------------------------


class _FakeTextBlock:
    def __init__(self, text: str):
        self.text = text


class _FakeThinkingBlock:
    def __init__(self, text: str):
        self.thinking = text


class _FakeToolUseBlock:
    def __init__(self, name: str, id: str = "t1", input=None):
        self.name = name
        self.id = id
        self.input = input or {}


class _FakeToolResultBlock:
    def __init__(self, tool_use_id="t1", name="Skill", content="ok", is_error=False):
        self.tool_use_id = tool_use_id
        self.name = name
        self.content = content
        self.is_error = is_error


class _FakeAssistantMessage:
    def __init__(self, blocks: list):
        self.content = blocks


class _FakeResultMessage:
    def __init__(
        self,
        *,
        session_id="sdk-x",
        duration_ms=10,
        cost_usd=0.001,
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
    def __init__(self, batches: list):
        self._batches = list(batches)

    async def query(self, prompt: str):
        pass

    def receive_response(self):
        return _FakeStream(self._batches.pop(0))


@pytest.fixture(autouse=True)
def _patch_sdk_types(monkeypatch):
    monkeypatch.setattr(se, "AssistantMessage", _FakeAssistantMessage)
    monkeypatch.setattr(se, "TextBlock", _FakeTextBlock)
    monkeypatch.setattr(se, "ThinkingBlock", _FakeThinkingBlock)
    monkeypatch.setattr(se, "ToolUseBlock", _FakeToolUseBlock)
    monkeypatch.setattr(se, "ToolResultBlock", _FakeToolResultBlock)
    monkeypatch.setattr(se, "ResultMessage", _FakeResultMessage)


def _drain(client, catalog=None, **kw):
    """Helper: collect all (channel, event) tuples."""
    catalog = catalog or StageCatalog()

    async def _run():
        events = []
        async for ch, evt in se.stream_turn(client, catalog, timeout=5, **kw):
            events.append((ch, evt))
        return events

    return _run


# ---------------------------------------------------------------------------
# Happy paths
# ---------------------------------------------------------------------------


async def test_emits_turn_start_first_and_turn_end_last():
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
                _FakeResultMessage(),
            ]
        ]
    )
    events = await _drain(client)()
    assert events[0][1]["event"] == "turn_start"
    assert events[-1][1]["event"] == "turn_end"


async def test_text_chunk_appears_with_marker_stripped():
    client = _FakeClient(
        [
            [
                _FakeAssistantMessage(
                    [
                        _FakeTextBlock(
                            "Here is my answer.\n[STATE: stage=s1 status=completed user_action=none]"
                        )
                    ]
                ),
                _FakeResultMessage(),
            ]
        ]
    )
    events = await _drain(client)()
    text_events = [e for ch, e in events if ch == "main" and e["event"] == "text_chunk"]
    full = "".join(e["data"]["text"] for e in text_events)
    assert "Here is my answer." in full
    assert "[STATE:" not in full


async def test_state_event_emitted_when_marker_present():
    client = _FakeClient(
        [
            [
                _FakeAssistantMessage(
                    [
                        _FakeTextBlock(
                            "done\n[STATE: stage=s1 status=completed user_action=none]"
                        )
                    ]
                ),
                _FakeResultMessage(),
            ]
        ]
    )
    events = await _drain(client)()
    state_events = [e for ch, e in events if e["event"] == "state"]
    assert len(state_events) == 1
    assert state_events[0]["data"]["status"] == "completed"


async def test_no_state_event_when_marker_missing():
    client = _FakeClient(
        [
            [
                _FakeAssistantMessage([_FakeTextBlock("no marker here")]),
                _FakeResultMessage(),
            ]
        ]
    )
    events = await _drain(client)()
    assert not [e for ch, e in events if e["event"] == "state"]


async def test_thinking_block_lands_on_thinking_channel_not_main():
    client = _FakeClient(
        [
            [
                _FakeAssistantMessage(
                    [
                        _FakeThinkingBlock("internal reasoning"),
                        _FakeTextBlock(
                            "answer\n[STATE: stage=s1 status=completed user_action=none]"
                        ),
                    ]
                ),
                _FakeResultMessage(),
            ]
        ]
    )
    events = await _drain(client)()
    main_types = [e["event"] for ch, e in events if ch == "main"]
    thinking_types = [e["event"] for ch, e in events if ch == "thinking"]
    assert "thinking_delta" in thinking_types
    assert "thinking_delta" not in main_types
    assert any(
        e["data"]["delta"] == "internal reasoning"
        for ch, e in events
        if ch == "thinking"
    )


async def test_tool_use_and_tool_result_not_emitted_on_main():
    """Tool invocations are intentionally hidden from the wire.

    The blocks are still consumed so ``skill_loaded`` tracking and the
    ``tool_use`` phase transition keep working — covered by
    ``test_skill_loaded_flag_propagates_to_turn_end`` and
    ``test_phase_event_changes_with_block_type``.
    """
    client = _FakeClient(
        [
            [
                _FakeAssistantMessage(
                    [
                        _FakeToolUseBlock(name="Skill", id="t1", input={"q": "x"}),
                        _FakeToolResultBlock(
                            tool_use_id="t1", name="Skill", content="answer"
                        ),
                        _FakeTextBlock(
                            "done\n[STATE: stage=s1 status=completed user_action=none]"
                        ),
                    ]
                ),
                _FakeResultMessage(),
            ]
        ]
    )
    events = await _drain(client)()
    main_types = [e["event"] for ch, e in events if ch == "main"]
    assert "tool_use" not in main_types
    assert "tool_result" not in main_types


async def test_phase_event_changes_with_block_type():
    client = _FakeClient(
        [
            [
                _FakeAssistantMessage(
                    [
                        _FakeThinkingBlock("thinking..."),
                        _FakeToolUseBlock(name="Skill"),
                        _FakeTextBlock(
                            "ok\n[STATE: stage=s1 status=completed user_action=none]"
                        ),
                    ]
                ),
                _FakeResultMessage(),
            ]
        ]
    )
    events = await _drain(client)()
    phases = [e["data"]["phase"] for ch, e in events if e["event"] == "phase"]
    assert phases == ["thinking", "tool_use", "text", "finalizing"]


async def test_turn_end_includes_done_and_metadata():
    """``cost_usd`` was intentionally removed from the SSE event payload
    (integrator-facing) so a bundled-CLI-priced figure isn't leaked when the
    actual upstream is a third-party gateway. It's still recorded in the
    server-side ``[turn-usage]`` log for ops triage."""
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
                _FakeResultMessage(session_id="sdk-7", duration_ms=42, cost_usd=0.0123),
            ]
        ]
    )
    events = await _drain(client)()
    end = next(e for ch, e in events if e["event"] == "turn_end")
    assert end["data"]["done"] is True
    assert end["data"]["duration_ms"] == 42
    assert "cost_usd" not in end["data"], (
        "cost_usd must not appear in turn_end SSE data — see docstring"
    )
    assert end["data"]["sdk_session_id"] == "sdk-7"


async def test_turn_end_done_false_when_status_not_completed():
    client = _FakeClient(
        [
            [
                _FakeAssistantMessage(
                    [
                        _FakeTextBlock(
                            "wip\n[STATE: stage=s1 status=in_progress user_action=none]"
                        )
                    ]
                ),
                _FakeResultMessage(),
            ]
        ]
    )
    events = await _drain(client)()
    end = next(e for ch, e in events if e["event"] == "turn_end")
    assert end["data"]["done"] is False


async def test_long_text_block_split_into_multiple_chunks(monkeypatch):
    monkeypatch.setenv("STREAM_TEXT_BLOCK_FLUSH_CHARS", "10")
    client = _FakeClient(
        [
            [
                _FakeAssistantMessage(
                    [
                        _FakeTextBlock(
                            "abcdefghijklmnopqrstuvwxy\n[STATE: stage=s1 status=completed user_action=none]"
                        )
                    ]
                ),
                _FakeResultMessage(),
            ]
        ]
    )
    events = await _drain(client)()
    texts = [e["data"]["text"] for ch, e in events if e["event"] == "text_chunk"]
    # 25 chars + newline split into chunks of 10
    assert len(texts) >= 2


async def test_long_thinking_block_yields_full_delta(monkeypatch):
    monkeypatch.setenv("STREAM_THINKING_BLOCK_FLUSH_CHARS", "8")
    client = _FakeClient(
        [
            [
                _FakeAssistantMessage(
                    [
                        _FakeThinkingBlock("abcdefghijklmnopqrst"),  # 20 chars
                        _FakeTextBlock(
                            "ok\n[STATE: stage=s1 status=completed user_action=none]"
                        ),
                    ]
                ),
                _FakeResultMessage(),
            ]
        ]
    )
    events = await _drain(client)()
    thinking_chunks = [
        e for ch, e in events if ch == "thinking" and e["event"] == "thinking_delta"
    ]
    assert len(thinking_chunks) == 1  # full delta yielded as single block
    assert thinking_chunks[0]["data"]["delta"] == "abcdefghijklmnopqrst"


async def test_path_in_text_is_sanitized():
    client = _FakeClient(
        [
            [
                _FakeAssistantMessage(
                    [
                        _FakeTextBlock(
                            "see /Users/alice/secret.txt\n[STATE: stage=s1 status=completed user_action=none]"
                        )
                    ]
                ),
                _FakeResultMessage(),
            ]
        ]
    )
    events = await _drain(client)()
    full = "".join(e["data"]["text"] for ch, e in events if e["event"] == "text_chunk")
    assert "/Users/alice/secret.txt" not in full


async def test_path_split_across_text_blocks_is_still_scrubbed():
    """Sliding-window sanitizer catches a path string whose prefix lands in
    one TextBlock and suffix lands in the next — block-granularity
    sanitize would have leaked it."""
    client = _FakeClient(
        [
            [
                _FakeAssistantMessage(
                    [
                        _FakeTextBlock("first half /Users/al"),
                        _FakeTextBlock(
                            "ice/secret.txt\n[STATE: stage=s1 status=completed user_action=none]"
                        ),
                    ]
                ),
                _FakeResultMessage(),
            ]
        ]
    )
    events = await _drain(client)()
    full = "".join(e["data"]["text"] for ch, e in events if e["event"] == "text_chunk")
    assert "/Users/alice/secret.txt" not in full
    assert "[结果文件]" in full


async def test_raw_text_sink_collects_pre_sanitize_text():
    """``raw_text_sink`` lets the producer run grounding on the model's
    real output, not the redacted wire view."""
    sink: list[str] = []
    client = _FakeClient(
        [
            [
                _FakeAssistantMessage(
                    [
                        _FakeTextBlock("part one "),
                        _FakeTextBlock(
                            "see /Users/alice/x.md\n[STATE: stage=s1 status=completed user_action=none]"
                        ),
                    ]
                ),
                _FakeResultMessage(),
            ]
        ]
    )
    await _drain(client, raw_text_sink=sink)()
    joined = "\n".join(sink)
    assert "/Users/alice/x.md" in joined
    assert "[STATE:" not in joined  # marker stripped from final block


async def test_thinking_block_redacts_url_token_and_jwt():
    """The leak that prompted these patches lived in thinking. Verify the
    full sanitize ruleset (URL with IP / labeled token / JWT) runs on
    thinking blocks before they ship to the sidecar."""
    jwt = "eyJabc.eyJdef.signature"
    client = _FakeClient(
        [
            [
                _FakeAssistantMessage(
                    [
                        _FakeThinkingBlock(
                            "URL is `http://8.166.112.153/knowledge-engine`, "
                            f"token is `123123`, and the JWT is {jwt}"
                        ),
                        _FakeTextBlock(
                            "ok\n[STATE: stage=s1 status=completed user_action=none]"
                        ),
                    ]
                ),
                _FakeResultMessage(),
            ]
        ]
    )
    events = await _drain(client)()
    thinking = "".join(
        e["data"]["delta"]
        for ch, e in events
        if ch == "thinking" and e["event"] == "thinking_delta"
    )
    assert "8.166.112.153" not in thinking
    assert "knowledge-engine" not in thinking
    assert "123123" not in thinking
    assert jwt not in thinking
    assert "[URL]" in thinking
    assert "[REDACTED]" in thinking


async def test_text_block_redacts_url_and_secret():
    """Same families on the main text channel — paths *and* the new
    URL/secret families flow through the streaming sanitizer."""
    client = _FakeClient(
        [
            [
                _FakeAssistantMessage(
                    [
                        _FakeTextBlock(
                            "Connecting to http://10.0.0.1:8080/api with "
                            "token=secret-abc-123 to start.\n"
                            "[STATE: stage=s1 status=completed user_action=none]"
                        )
                    ]
                ),
                _FakeResultMessage(),
            ]
        ]
    )
    events = await _drain(client)()
    text = "".join(e["data"]["text"] for ch, e in events if e["event"] == "text_chunk")
    assert "10.0.0.1" not in text
    assert "secret-abc-123" not in text
    assert "[URL]" in text
    assert "[REDACTED]" in text


async def test_marker_retry_disabled_in_streaming_v1():
    """Streaming v1 does not implement marker retry — missing marker just yields
    no state event and turn_end.done=False. (Retry will be a separate task.)"""
    client = _FakeClient(
        [
            [
                _FakeAssistantMessage([_FakeTextBlock("forgot the marker")]),
                _FakeResultMessage(),
            ]
        ]
    )
    events = await _drain(client)()
    assert not [e for ch, e in events if e["event"] == "state"]
    end = next(e for ch, e in events if e["event"] == "turn_end")
    assert end["data"]["done"] is False


async def test_skill_loaded_flag_propagates_to_turn_end():
    client = _FakeClient(
        [
            [
                _FakeAssistantMessage(
                    [
                        _FakeToolUseBlock(name="Skill", id="t1"),
                        _FakeTextBlock(
                            "ok\n[STATE: stage=s1 status=completed user_action=none]"
                        ),
                    ]
                ),
                _FakeResultMessage(),
            ]
        ]
    )
    events = await _drain(client)()
    end = next(e for ch, e in events if e["event"] == "turn_end")
    assert end["data"]["skill_loaded"] is True


async def test_timeout_raises_when_stream_hangs():
    class _HangingStream:
        def __aiter__(self):
            return self

        async def __anext__(self):
            await asyncio.sleep(10)
            raise StopAsyncIteration

    class _HangingClient:
        async def query(self, prompt: str):
            return None

        def receive_response(self):
            return _HangingStream()

    with pytest.raises(asyncio.TimeoutError):
        async for _ in se.stream_turn(_HangingClient(), StageCatalog(), timeout=1):  # type: ignore[arg-type]
            pass


# ---------------------------------------------------------------------------
# In-flight-aware per-message timeout — pinned 2026-05-23 after a 5+ min
# KB query exceeded the project's idle ceiling and surfaced as
# ``stream_failed``. The fix decouples "idle wait" from "tool runtime"
# so a legitimate MCP call doesn't trip the safety net.
# ---------------------------------------------------------------------------


async def test_tool_in_flight_stretches_per_message_timeout(monkeypatch):
    """A msg gap that exceeds the idle ceiling MUST NOT trip while a tool
    is in flight: the wait stretches to ``_TOOL_RUNTIME_CEILING_SECONDS``.

    Scenario: model emits a ToolUseBlock, then the SDK is silent for a
    full 0.2s (3x the idle ceiling) while the imaginary MCP server runs,
    then the ToolResultBlock + final text arrive. Pre-fix the 0.2s gap
    would have raised TimeoutError; post-fix it's well under the
    stretched ceiling (set to 5s here) and the turn completes cleanly.
    """
    # Stretch ceiling well above the gap (5s) but keep idle tight (0.05s)
    # so the test pins the contract: gap > idle → would fire if no tool;
    # gap < ceiling → does NOT fire while tool is in flight.
    monkeypatch.setattr(se, "_TOOL_RUNTIME_CEILING_SECONDS", 5)

    class _SlowToolStream:
        """Yields tool_use, sleeps past the idle ceiling, then yields the
        tool result + completion."""

        def __init__(self):
            self._step = 0

        def __aiter__(self):
            return self

        async def __anext__(self):
            self._step += 1
            if self._step == 1:
                return _FakeAssistantMessage(
                    [
                        _FakeToolUseBlock(name="knowledge_qa", id="kb-1"),
                    ]
                )
            if self._step == 2:
                # 3x the idle ceiling — would fire pre-fix
                await asyncio.sleep(0.2)
                return _FakeAssistantMessage(
                    [
                        _FakeToolResultBlock(
                            tool_use_id="kb-1", content="result", is_error=False
                        ),
                        _FakeTextBlock(
                            "done\n[STATE: stage=s1 status=completed user_action=none]"
                        ),
                    ]
                )
            if self._step == 3:
                return _FakeResultMessage()
            raise StopAsyncIteration

    class _SlowToolClient:
        async def query(self, prompt: str):
            return None

        def receive_response(self):
            return _SlowToolStream()

    # idle ceiling = 0.05s, tool-runtime ceiling = 5s, gap = 0.2s.
    events = []
    async for ch, evt in se.stream_turn(
        _SlowToolClient(), StageCatalog(), timeout=0.05
    ):  # type: ignore[arg-type]
        events.append((ch, evt))

    # Turn completed past the in-flight wait without raising TimeoutError;
    # ``tool_progress_done`` proves the ToolUseBlock → sleep → ToolResultBlock
    # round-trip actually happened (so the long-wait branch was the one
    # exercised, not a coincidental fast path). ``tool_progress`` itself is
    # gated on ``summarize_tool``'s whitelist — orthogonal to the in-flight
    # counter, which increments on ANY ToolUseBlock regardless of summary.
    assert events[-1][1]["event"] == "turn_end"
    kinds = [e["event"] for ch, e in events if ch == "main"]
    assert "tool_progress_done" in kinds


async def test_idle_timeout_still_fires_when_no_tool_in_flight(monkeypatch):
    """Counterpoint to the stretch test: with NO tool in flight, the
    original ``timeout`` is the ceiling — wedged SDKs are still detected.

    Without this guard, raising ``_TOOL_RUNTIME_CEILING_SECONDS`` would
    have silently softened the safety net for the no-tool case too.
    """
    monkeypatch.setattr(se, "_TOOL_RUNTIME_CEILING_SECONDS", 5)

    class _IdleStream:
        def __aiter__(self):
            return self

        async def __anext__(self):
            await asyncio.sleep(5)  # well past idle ceiling
            raise StopAsyncIteration

    class _IdleClient:
        async def query(self, prompt: str):
            return None

        def receive_response(self):
            return _IdleStream()

    with pytest.raises(asyncio.TimeoutError):
        async for _ in se.stream_turn(_IdleClient(), StageCatalog(), timeout=0.05):  # type: ignore[arg-type]
            pass


async def test_tool_counter_clamps_at_zero_on_stray_result(monkeypatch):
    """A ToolResultBlock without a matching ToolUseBlock (defensive: SDK
    shape may surface tail-only exchanges on continuation turns) must
    NOT push the counter negative — otherwise the next genuine tool_use
    would leave the counter at 0 instead of 1 and the long-tool ceiling
    would be silently disabled.
    """
    monkeypatch.setattr(se, "_TOOL_RUNTIME_CEILING_SECONDS", 5)

    class _StrayResultThenSlowToolStream:
        def __init__(self):
            self._step = 0

        def __aiter__(self):
            return self

        async def __anext__(self):
            self._step += 1
            if self._step == 1:
                # Stray ToolResultBlock — would drive counter to -1
                # if we didn't clamp at 0.
                return _FakeAssistantMessage(
                    [
                        _FakeToolResultBlock(
                            tool_use_id="orphan", content="x", is_error=False
                        ),
                    ]
                )
            if self._step == 2:
                # Genuine tool_use — counter must reach 1, not 0.
                return _FakeAssistantMessage(
                    [
                        _FakeToolUseBlock(name="knowledge_qa", id="kb-1"),
                    ]
                )
            if self._step == 3:
                # Long gap — should be tolerated because counter == 1.
                await asyncio.sleep(0.2)
                return _FakeAssistantMessage(
                    [
                        _FakeToolResultBlock(
                            tool_use_id="kb-1", content="ok", is_error=False
                        ),
                        _FakeTextBlock(
                            "done\n[STATE: stage=s1 status=completed user_action=none]"
                        ),
                    ]
                )
            if self._step == 4:
                return _FakeResultMessage()
            raise StopAsyncIteration

    class _Client:
        async def query(self, prompt: str):
            return None

        def receive_response(self):
            return _StrayResultThenSlowToolStream()

    events = []
    async for ch, evt in se.stream_turn(_Client(), StageCatalog(), timeout=0.05):  # type: ignore[arg-type]
        events.append((ch, evt))
    # If the counter went to -1 and stayed there, step-3's gap would have
    # tripped the 0.05s idle timeout. Reaching turn_end proves the
    # clamp held the counter at 0, then the genuine tool_use moved it
    # to 1 in time for the wait.
    assert events[-1][1]["event"] == "turn_end"


# ---------------------------------------------------------------------------
# Token usage logging — pinned 2026-05-10 after multi-agent audit flagged
# that ``exclude_dynamic_sections=True`` (prompt cache opt-in) had no
# observability hook to confirm cache hits in production.
# ---------------------------------------------------------------------------


async def test_turn_usage_log_emits_cache_fields(caplog):
    """ResultMessage.usage carries Anthropic cache stats; surface them at
    INFO so audits can verify the prompt cache is hitting. Without this
    log, "warmed up" is faith, not data."""
    import logging

    text = "ok\n[STATE: stage=s1 status=completed user_action=none]"
    client = _FakeClient(
        [
            [
                _FakeAssistantMessage([_FakeTextBlock(text)]),
                _FakeResultMessage(
                    usage={
                        "input_tokens": 12,
                        "output_tokens": 34,
                        "cache_read_input_tokens": 5678,
                        "cache_creation_input_tokens": 0,
                    }
                ),
            ]
        ]
    )

    app_logger = logging.getLogger("api.chat.stream_events")
    app_logger.addHandler(caplog.handler)
    app_logger.setLevel(logging.INFO)
    try:
        await _drain(client)()
    finally:
        app_logger.removeHandler(caplog.handler)

    log_text = "\n".join(r.getMessage() for r in caplog.records)
    assert "[turn-usage]" in log_text
    assert "input=12" in log_text
    assert "output=34" in log_text
    assert "cache_read=5678" in log_text
    assert "cache_create=0" in log_text


async def test_turn_usage_log_omitted_when_usage_missing():
    """No ``usage`` dict on ResultMessage → no [turn-usage] line. Defends
    against an upstream API change that drops the field."""
    import logging

    text = "ok\n[STATE: stage=s1 status=completed user_action=none]"
    client = _FakeClient(
        [
            [
                _FakeAssistantMessage([_FakeTextBlock(text)]),
                _FakeResultMessage(usage=None),
            ]
        ]
    )

    log = logging.getLogger("api.chat.stream_events")
    records: list[logging.LogRecord] = []

    class _Capture(logging.Handler):
        def emit(self, record):
            records.append(record)

    handler = _Capture()
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    try:
        await _drain(client)()
    finally:
        log.removeHandler(handler)
    assert not any("[turn-usage]" in r.getMessage() for r in records)
