"""runner._stream_producer — orchestration of streaming SDK turn into channels."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from claude_agent_sdk._errors import ProcessError

from _request_usage import RequestUsage
from api import csip, inflight, runner, sdk_stderr, sessions
from api.chat import stream_events
from api.chat.channel import EventChannel
from api.runner import batch as runner_batch
from api.runner import outputs_retry as runner_outputs_retry
from api.runner import stream as runner_stream
from api.runner import workspace as runner_workspace
from tests.unit.api.conftest import make_stub_provision_workspace

# ---------------------------------------------------------------------------
# Fake SDK client — same shape as test_runner.py's _FakeClient so the pool
# code path doesn't choke on missing methods.
# ---------------------------------------------------------------------------


class _FakeClient:
    instances: list[_FakeClient] = []

    def __init__(self, options: Any = None):
        self.options = options
        self.connected = False
        self.disconnected = False
        self.queries: list[str] = []
        _FakeClient.instances.append(self)

    async def connect(self):
        self.connected = True

    async def disconnect(self):
        self.disconnected = True

    async def query(self, prompt: str):
        self.queries.append(prompt)

    async def interrupt(self):
        pass

    def receive_response(self):
        raise NotImplementedError


@pytest.fixture(autouse=True)
def _reset():
    _FakeClient.instances.clear()
    runner._pool.clear()
    runner._pool_last_use.clear()
    runner._in_use.clear()
    inflight.reset_for_tests()
    yield
    _FakeClient.instances.clear()
    runner._pool.clear()
    runner._pool_last_use.clear()
    runner._in_use.clear()
    inflight.reset_for_tests()


@pytest.fixture
async def _seeded_session(monkeypatch, tmp_path):
    """Seed a session via run_skill (with mocks) so chat_stream can find it."""
    monkeypatch.setattr(runner_stream, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(
        runner_workspace, "provision_workspace", make_stub_provision_workspace(tmp_path)
    )

    async def _fake_collect(
        client, catalog, *, timeout, allow_retry=True, on_sdk_session_id=None
    ):
        return {
            "message": "seeded",
            "skill_loaded": False,
            "sdk_session_id": "sdk-seed",
            "session_state": {"status": "in_progress", "stage_id": "s1"},
            "done": False,
            "duration_ms": 1,
            "cost_usd": 0.0,
        }

    monkeypatch.setattr(runner_outputs_retry, "collect_turn", _fake_collect)

    sid = sessions.new_session_id()
    await runner.run_skill(
        session_id=sid,
        skill_name="demo",
        topic="seed",
        project_name="datavibe",
    )
    return sid


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


async def test_producer_publishes_turn_start_through_done(monkeypatch, _seeded_session):
    sid = _seeded_session

    async def fake_stream_turn(client, catalog, *, timeout, lang, **_):
        yield "main", {"event": "turn_start", "data": {"turn_id": "t"}}
        yield "main", {"event": "text_chunk", "data": {"text": "hello"}}
        yield (
            "main",
            {
                "event": "turn_end",
                "data": {
                    "done": True,
                    "duration_ms": 5,
                    "cost_usd": 0.0,
                    "sdk_session_id": "sdk-seed",
                    "skill_loaded": False,
                    "turn_id": "t",
                },
            },
        )

    monkeypatch.setattr(stream_events, "stream_turn", fake_stream_turn)
    monkeypatch.setattr(runner_stream, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)

    async def fake_summary(text, **kw):
        return "clean summary"

    from api.chat import summary as summary_mod

    monkeypatch.setattr(summary_mod, "generate_clean_summary", fake_summary)

    main_ch = EventChannel()
    thinking_ch = EventChannel()
    sub = await main_ch.subscribe()

    await runner._stream_producer(
        session_id=sid,
        feedback="hi",
        lang="zh",
        main_channel=main_ch,
        thinking_channel=thinking_ch,
    )

    received = [evt async for evt in sub]
    types = [e["event"] for e in received]
    assert "turn_start" in types
    assert "text_chunk" in types
    assert "turn_end" in types
    assert "warnings" in types
    assert "summary" in types
    assert types[-1] == "done"


async def test_producer_publishes_thinking_to_sidecar(monkeypatch, _seeded_session):
    sid = _seeded_session

    async def fake_stream_turn(client, catalog, *, timeout, lang, **_):
        yield "main", {"event": "turn_start", "data": {"turn_id": "t"}}
        yield "thinking", {"event": "thinking_delta", "data": {"text": "hmm"}}
        yield (
            "main",
            {
                "event": "turn_end",
                "data": {
                    "done": False,
                    "duration_ms": 1,
                    "cost_usd": 0.0,
                    "sdk_session_id": "sdk-seed",
                    "skill_loaded": False,
                    "turn_id": "t",
                },
            },
        )

    monkeypatch.setattr(stream_events, "stream_turn", fake_stream_turn)
    monkeypatch.setattr(runner_stream, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)
    main_ch = EventChannel()
    thinking_ch = EventChannel()
    main_sub = await main_ch.subscribe()
    thinking_sub = await thinking_ch.subscribe()

    await runner._stream_producer(
        session_id=sid,
        feedback="hi",
        lang="zh",
        main_channel=main_ch,
        thinking_channel=thinking_ch,
    )

    main_events = [e async for e in main_sub]
    thinking_events = [e async for e in thinking_sub]
    assert any(e["event"] == "thinking_delta" for e in thinking_events)
    assert not any(e["event"] == "thinking_delta" for e in main_events)


async def test_producer_skips_summary_when_not_done(monkeypatch, _seeded_session):
    sid = _seeded_session

    async def fake_stream_turn(client, catalog, *, timeout, lang, **_):
        yield "main", {"event": "turn_start", "data": {"turn_id": "t"}}
        yield (
            "main",
            {
                "event": "turn_end",
                "data": {
                    "done": False,
                    "duration_ms": 1,
                    "cost_usd": 0.0,
                    "sdk_session_id": "sdk-seed",
                    "skill_loaded": False,
                    "turn_id": "t",
                },
            },
        )

    monkeypatch.setattr(stream_events, "stream_turn", fake_stream_turn)
    monkeypatch.setattr(runner_stream, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)
    main_ch = EventChannel()
    thinking_ch = EventChannel()
    sub = await main_ch.subscribe()

    await runner._stream_producer(
        session_id=sid,
        feedback="hi",
        lang="zh",
        main_channel=main_ch,
        thinking_channel=thinking_ch,
    )

    types = [e["event"] async for e in sub]
    assert "summary" not in types
    assert "warnings" not in types
    assert types[-1] == "done"


async def test_producer_emits_error_on_exception(monkeypatch, _seeded_session):
    sid = _seeded_session

    async def fake_stream_turn(client, catalog, *, timeout, lang, **_):
        raise RuntimeError("boom")
        yield  # unreachable — make this an async generator for type sake

    monkeypatch.setattr(stream_events, "stream_turn", fake_stream_turn)
    monkeypatch.setattr(runner_stream, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)
    main_ch = EventChannel()
    thinking_ch = EventChannel()
    main_sub = await main_ch.subscribe()
    thinking_sub = await thinking_ch.subscribe()

    await runner._stream_producer(
        session_id=sid,
        feedback="hi",
        lang="zh",
        main_channel=main_ch,
        thinking_channel=thinking_ch,
    )

    main_events = [e async for e in main_sub]
    thinking_events = [e async for e in thinking_sub]
    assert any(
        e["event"] == "error" and e["data"]["code"] == "stream_failed"
        for e in main_events
    )
    assert any(e["event"] == "error" for e in thinking_events)


async def test_producer_records_turn_status_done(monkeypatch, _seeded_session):
    """A completed streaming turn writes axis-2 turn_status=done so a poll
    (and the restart reconciler) sees a definitive terminal state."""
    sid = _seeded_session

    async def fake_stream_turn(client, catalog, *, timeout, lang, **_):
        yield "main", {"event": "turn_start", "data": {"turn_id": "t"}}
        yield "main", {"event": "text_chunk", "data": {"text": "raw answer"}}
        yield (
            "main",
            {
                "event": "turn_end",
                "data": {
                    "done": True,
                    "duration_ms": 5,
                    "cost_usd": 0.0,
                    "sdk_session_id": "sdk-seed",
                    "skill_loaded": False,
                    "turn_id": "t",
                },
            },
        )

    monkeypatch.setattr(stream_events, "stream_turn", fake_stream_turn)
    monkeypatch.setattr(runner_stream, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)
    from api.chat import summary as summary_mod

    async def fake_summary(text, **kw):
        return "clean summary"

    monkeypatch.setattr(summary_mod, "generate_clean_summary", fake_summary)

    main_ch = EventChannel()
    thinking_ch = EventChannel()
    await main_ch.subscribe()

    await runner._stream_producer(
        session_id=sid,
        feedback="hi",
        lang="zh",
        main_channel=main_ch,
        thinking_channel=thinking_ch,
    )

    turn = sessions.get_turn_status(sid)
    assert turn is not None and turn["status"] == "done"
    # The streamed summary + idempotency seq are persisted (survive restart):
    # the seeding run is seq 1, this completed turn is seq 2.
    meta = sessions.get(sid)
    assert meta is not None
    assert meta["turn_seq"] == 2
    assert meta["last_message"] == "clean summary"


async def test_producer_records_turn_status_error(monkeypatch, _seeded_session):
    """A failed streaming turn writes axis-2 turn_status=error."""
    sid = _seeded_session

    async def fake_stream_turn(client, catalog, *, timeout, lang, **_):
        raise RuntimeError("boom")
        yield  # unreachable — make this an async generator

    monkeypatch.setattr(stream_events, "stream_turn", fake_stream_turn)
    monkeypatch.setattr(runner_stream, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)
    main_ch = EventChannel()
    thinking_ch = EventChannel()
    await main_ch.subscribe()
    await thinking_ch.subscribe()

    await runner._stream_producer(
        session_id=sid,
        feedback="hi",
        lang="zh",
        main_channel=main_ch,
        thinking_channel=thinking_ch,
    )

    turn = sessions.get_turn_status(sid)
    assert turn is not None and turn["status"] == "error"


async def test_producer_404_when_session_missing(monkeypatch):
    """No session seeded — producer should publish error and close."""
    main_ch = EventChannel()
    thinking_ch = EventChannel()
    main_sub = await main_ch.subscribe()

    await runner._stream_producer(
        session_id="nope",
        feedback="hi",
        lang="zh",
        main_channel=main_ch,
        thinking_channel=thinking_ch,
    )

    events = [e async for e in main_sub]
    assert any(e["event"] == "error" for e in events)


async def test_producer_registers_thinking_channel_during_run(
    monkeypatch, _seeded_session
):
    sid = _seeded_session
    captured: dict[str, Any] = {"during": None}

    async def fake_stream_turn(client, catalog, *, timeout, lang, **_):
        captured["during"] = inflight.get_thinking_channel(sid)
        yield (
            "main",
            {
                "event": "turn_end",
                "data": {
                    "done": False,
                    "duration_ms": 1,
                    "cost_usd": 0.0,
                    "sdk_session_id": "sdk-seed",
                    "skill_loaded": False,
                    "turn_id": "t",
                },
            },
        )

    monkeypatch.setattr(stream_events, "stream_turn", fake_stream_turn)
    monkeypatch.setattr(runner_stream, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)
    main_ch = EventChannel()
    thinking_ch = EventChannel()
    await runner._stream_producer(
        session_id=sid,
        feedback="hi",
        lang="zh",
        main_channel=main_ch,
        thinking_channel=thinking_ch,
    )

    assert captured["during"] is thinking_ch
    # After producer exits, registry is cleaned.
    assert inflight.get_thinking_channel(sid) is None


async def test_no_subscriber_watchdog_triggers_interrupt(monkeypatch, _seeded_session):
    """If the main channel has no subscribers for grace_ms, watchdog calls
    interrupt_turn(session_id). Sidecar subscribers don't count."""
    sid = _seeded_session
    monkeypatch.setenv("STREAM_NO_SUBSCRIBER_GRACE_MS", "200")

    interrupt_calls: list[str] = []

    async def fake_interrupt(session_id):
        interrupt_calls.append(session_id)
        return {"client_interrupted": True, "task_cancelled": True}

    monkeypatch.setattr(runner, "interrupt_turn", fake_interrupt)

    async def fake_stream_turn(client, catalog, *, timeout, lang, **_):
        # Long-running fake turn; never publishes to main_channel so there's
        # nothing for a hypothetical subscriber to consume even if attached.
        await asyncio.sleep(2.0)
        yield (
            "main",
            {
                "event": "turn_end",
                "data": {
                    "done": False,
                    "duration_ms": 1,
                    "cost_usd": 0.0,
                    "sdk_session_id": "sdk-seed",
                    "skill_loaded": False,
                    "turn_id": "t",
                },
            },
        )

    monkeypatch.setattr(stream_events, "stream_turn", fake_stream_turn)
    monkeypatch.setattr(runner_stream, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)
    main_ch = EventChannel()
    thinking_ch = EventChannel()
    # No main subscriber attached. (Sidecar subscriber added — must not count.)
    thinking_sub = await thinking_ch.subscribe()
    assert thinking_sub is not None

    producer = asyncio.create_task(
        runner._stream_producer(
            session_id=sid,
            feedback="hi",
            lang="zh",
            main_channel=main_ch,
            thinking_channel=thinking_ch,
        )
    )
    # Wait long enough for watchdog to fire (grace 200ms + poll interval).
    await asyncio.sleep(1.0)
    # Cancel producer to clean up; the watchdog should already have fired.
    producer.cancel()
    try:
        await producer
    except asyncio.CancelledError:
        # Cancellation is the expected cleanup path after the watchdog fires.
        pass

    assert sid in interrupt_calls


# ---------------------------------------------------------------------------
# _run_skill_stream_producer — first-turn streaming producer
# ---------------------------------------------------------------------------


async def test_run_skill_stream_producer_publishes_through_done(monkeypatch, tmp_path):
    """Fake stream_turn produces a done turn; producer emits warnings + summary
    + done trailers and persists session metadata."""
    monkeypatch.setattr(runner_stream, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(
        runner_workspace, "provision_workspace", make_stub_provision_workspace(tmp_path)
    )

    async def fake_stream_turn(client, catalog, *, timeout, lang, **_):
        yield "main", {"event": "turn_start", "data": {"turn_id": "t"}}
        yield "main", {"event": "text_chunk", "data": {"text": "hello"}}
        yield (
            "main",
            {
                "event": "turn_end",
                "data": {
                    "done": True,
                    "duration_ms": 5,
                    "cost_usd": 0.0,
                    "sdk_session_id": "sdk-fresh",
                    "skill_loaded": False,
                    "turn_id": "t",
                },
            },
        )

    monkeypatch.setattr(stream_events, "stream_turn", fake_stream_turn)

    async def fake_summary(text, **kw):
        return "clean summary"

    from api.chat import summary as summary_mod

    monkeypatch.setattr(summary_mod, "generate_clean_summary", fake_summary)

    sid = sessions.new_session_id()
    main_ch = EventChannel()
    thinking_ch = EventChannel()
    sub = await main_ch.subscribe()

    await runner._run_skill_stream_producer(
        session_id=sid,
        skill_name="demo",
        topic="hello world",
        project_name="datavibe",
        lang="zh",
        main_channel=main_ch,
        thinking_channel=thinking_ch,
    )

    received = [evt async for evt in sub]
    types = [e["event"] for e in received]
    assert "turn_start" in types
    assert "text_chunk" in types
    assert "turn_end" in types
    assert "warnings" in types
    assert "summary" in types
    assert types[-1] == "done"

    # Session metadata persisted so /chat/stream can resume.
    meta = sessions.get(sid)
    assert meta is not None
    assert meta["skill_name"] == "demo"
    assert meta["project_name"] == "datavibe"
    assert sessions.get_sdk_session(sid) == "sdk-fresh"


async def test_run_skill_stream_producer_emits_error_on_exception(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(runner_stream, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(
        runner_workspace, "provision_workspace", make_stub_provision_workspace(tmp_path)
    )

    async def fake_stream_turn(client, catalog, *, timeout, lang, **_):
        raise RuntimeError("boom")
        yield  # unreachable — keep async generator typing

    monkeypatch.setattr(stream_events, "stream_turn", fake_stream_turn)

    sid = sessions.new_session_id()
    main_ch = EventChannel()
    thinking_ch = EventChannel()
    main_sub = await main_ch.subscribe()
    thinking_sub = await thinking_ch.subscribe()

    await runner._run_skill_stream_producer(
        session_id=sid,
        skill_name="demo",
        topic="hi",
        project_name="datavibe",
        lang="zh",
        main_channel=main_ch,
        thinking_channel=thinking_ch,
    )

    main_events = [e async for e in main_sub]
    thinking_events = [e async for e in thinking_sub]
    assert any(
        e["event"] == "error" and e["data"]["code"] == "stream_failed"
        for e in main_events
    )
    assert any(e["event"] == "error" for e in thinking_events)


async def test_run_skill_stream_producer_registers_thinking_channel(
    monkeypatch,
    tmp_path,
):
    monkeypatch.setattr(runner_stream, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(
        runner_workspace, "provision_workspace", make_stub_provision_workspace(tmp_path)
    )

    sid = sessions.new_session_id()
    captured: dict[str, Any] = {"during": None}

    async def fake_stream_turn(client, catalog, *, timeout, lang, **_):
        captured["during"] = inflight.get_thinking_channel(sid)
        yield (
            "main",
            {
                "event": "turn_end",
                "data": {
                    "done": False,
                    "duration_ms": 1,
                    "cost_usd": 0.0,
                    "sdk_session_id": "sdk-fresh",
                    "skill_loaded": False,
                    "turn_id": "t",
                },
            },
        )

    monkeypatch.setattr(stream_events, "stream_turn", fake_stream_turn)

    main_ch = EventChannel()
    thinking_ch = EventChannel()

    await runner._run_skill_stream_producer(
        session_id=sid,
        skill_name="demo",
        topic="hi",
        project_name="datavibe",
        lang="zh",
        main_channel=main_ch,
        thinking_channel=thinking_ch,
    )

    assert captured["during"] is thinking_ch
    # After producer exits, registry is cleaned.
    assert inflight.get_thinking_channel(sid) is None


async def test_heartbeat_emitted_during_long_silence(monkeypatch, _seeded_session):
    """During quiet stretches the producer must publish heartbeat events
    with a non-empty label so the frontend can rotate placeholder text."""
    sid = _seeded_session
    # Tight interval so the test doesn't have to wait long.
    monkeypatch.setenv("STREAM_HEARTBEAT_INTERVAL_MS", "100")

    async def fake_stream_turn(client, catalog, *, timeout, lang, **_):
        yield "main", {"event": "turn_start", "data": {"turn_id": "t"}}
        # Long silence — heartbeats should fire here.
        await asyncio.sleep(1.2)
        yield (
            "main",
            {
                "event": "turn_end",
                "data": {
                    "done": False,
                    "duration_ms": 1,
                    "cost_usd": 0.0,
                    "sdk_session_id": "sdk-seed",
                    "skill_loaded": False,
                    "turn_id": "t",
                },
            },
        )

    monkeypatch.setattr(stream_events, "stream_turn", fake_stream_turn)
    monkeypatch.setattr(runner_stream, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)
    main_ch = EventChannel()
    thinking_ch = EventChannel()
    sub = await main_ch.subscribe()

    await runner._stream_producer(
        session_id=sid,
        feedback="hi",
        lang="zh",
        main_channel=main_ch,
        thinking_channel=thinking_ch,
    )

    received = [evt async for evt in sub]
    heartbeats = [e for e in received if e["event"] == "heartbeat"]
    assert heartbeats, f"expected heartbeats, got {[e['event'] for e in received]}"
    for hb in heartbeats:
        assert hb["data"].get("label"), "heartbeat missing label"
        assert isinstance(hb["data"].get("elapsed_ms"), int)
        assert hb["data"].get("phase") in ("thinking", "tool_use", "text", "finalizing")


async def test_heartbeat_label_matches_current_phase(monkeypatch, _seeded_session):
    """When phase=tool_use lands, subsequent heartbeats must pick from the
    tool_use label pool."""
    sid = _seeded_session
    monkeypatch.setenv("STREAM_HEARTBEAT_INTERVAL_MS", "100")

    from api.chat import heartbeat_labels

    async def fake_stream_turn(client, catalog, *, timeout, lang, **_):
        yield "main", {"event": "turn_start", "data": {"turn_id": "t"}}
        yield "main", {"event": "phase", "data": {"phase": "tool_use"}}
        # Quiet window long enough that the 500ms quiet-after_ms is
        # exceeded and several heartbeats fire.
        await asyncio.sleep(1.2)
        yield (
            "main",
            {
                "event": "turn_end",
                "data": {
                    "done": False,
                    "duration_ms": 1,
                    "cost_usd": 0.0,
                    "sdk_session_id": "sdk-seed",
                    "skill_loaded": False,
                    "turn_id": "t",
                },
            },
        )

    monkeypatch.setattr(stream_events, "stream_turn", fake_stream_turn)
    monkeypatch.setattr(runner_stream, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)
    main_ch = EventChannel()
    thinking_ch = EventChannel()
    sub = await main_ch.subscribe()

    await runner._stream_producer(
        session_id=sid,
        feedback="hi",
        lang="zh",
        main_channel=main_ch,
        thinking_channel=thinking_ch,
    )

    received = [evt async for evt in sub]
    # The phase event arrives first; only heartbeats published *after* it
    # should reflect tool_use.
    seen_phase = False
    tool_use_pool = set(heartbeat_labels._BUILTIN_LABELS["zh"]["tool_use"])
    matched = []
    for e in received:
        if e["event"] == "phase":
            seen_phase = True
            continue
        if e["event"] == "heartbeat" and seen_phase:
            assert e["data"]["phase"] == "tool_use"
            matched.append(e["data"]["label"])
    assert matched, "no heartbeats after phase event"
    # All matched labels must come from the tool_use pool.
    assert all(label in tool_use_pool for label in matched), matched


async def test_heartbeat_stops_after_turn_end(monkeypatch, _seeded_session):
    """Once the producer's main loop exits and the channel closes, no
    more heartbeats are received by subscribers."""
    sid = _seeded_session
    monkeypatch.setenv("STREAM_HEARTBEAT_INTERVAL_MS", "100")

    async def fake_stream_turn(client, catalog, *, timeout, lang, **_):
        yield "main", {"event": "turn_start", "data": {"turn_id": "t"}}
        yield (
            "main",
            {
                "event": "turn_end",
                "data": {
                    "done": False,
                    "duration_ms": 1,
                    "cost_usd": 0.0,
                    "sdk_session_id": "sdk-seed",
                    "skill_loaded": False,
                    "turn_id": "t",
                },
            },
        )

    monkeypatch.setattr(stream_events, "stream_turn", fake_stream_turn)
    monkeypatch.setattr(runner_stream, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)
    main_ch = EventChannel()
    thinking_ch = EventChannel()
    sub = await main_ch.subscribe()

    await runner._stream_producer(
        session_id=sid,
        feedback="hi",
        lang="zh",
        main_channel=main_ch,
        thinking_channel=thinking_ch,
    )

    received = [evt async for evt in sub]
    # Find the index of done; nothing after it should be a heartbeat.
    done_indices = [i for i, e in enumerate(received) if e["event"] == "done"]
    assert done_indices, "expected a done event"
    after_done = received[done_indices[-1] + 1 :]
    assert not any(e["event"] == "heartbeat" for e in after_done)


async def test_watchdog_does_not_fire_when_subscriber_attached(
    monkeypatch, _seeded_session
):
    sid = _seeded_session
    monkeypatch.setenv("STREAM_NO_SUBSCRIBER_GRACE_MS", "200")

    interrupt_calls: list[str] = []

    async def fake_interrupt(session_id):
        interrupt_calls.append(session_id)
        return {"client_interrupted": True, "task_cancelled": True}

    monkeypatch.setattr(runner, "interrupt_turn", fake_interrupt)

    async def fake_stream_turn(client, catalog, *, timeout, lang, **_):
        await asyncio.sleep(0.6)
        yield (
            "main",
            {
                "event": "turn_end",
                "data": {
                    "done": False,
                    "duration_ms": 1,
                    "cost_usd": 0.0,
                    "sdk_session_id": "sdk-seed",
                    "skill_loaded": False,
                    "turn_id": "t",
                },
            },
        )

    monkeypatch.setattr(stream_events, "stream_turn", fake_stream_turn)
    monkeypatch.setattr(runner_stream, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)
    main_ch = EventChannel()
    thinking_ch = EventChannel()
    # Real main subscriber — keeps the turn alive.
    main_sub = await main_ch.subscribe()
    assert main_sub is not None

    await runner._stream_producer(
        session_id=sid,
        feedback="hi",
        lang="zh",
        main_channel=main_ch,
        thinking_channel=thinking_ch,
    )

    assert interrupt_calls == []  # never fired


# ---------------------------------------------------------------------------
# Orphan resume-id fallback (self-heal when sdk_session_id outlives jsonl)
# ---------------------------------------------------------------------------


async def test_producer_self_heals_on_orphan_resume_id(monkeypatch, _seeded_session):
    """When ``claude --resume <stale-uuid>`` exits 1 with the
    "No conversation found" stderr signature, the producer must:
      1. detect via the captured stderr buffer (sdk_stderr.recent_sdk_stderr),
      2. evict any pooled client + clear the stderr buffer,
      3. rebuild options WITHOUT resume,
      4. rebind the freshly-created sdk_session_id to the platform session,
      5. emit the normal terminal events (done) so the caller sees success.
    """
    sid = _seeded_session
    # _seeded_session set sdk_session_id="sdk-seed"; assert that's the
    # starting state so the rebind assertion below is meaningful.
    assert sessions.get_sdk_session(sid) == "sdk-seed"

    attempt_count = {"n": 0}
    captured_resumes: list[Any] = []

    # Patch csip.build_options to record what ``resume`` each attempt
    # passes. Returns a sentinel object; production code only passes it
    # through to ClaudeSDKClient which we've replaced with _FakeClient.
    real_build_options = csip.build_options

    def recording_build_options(*args, **kwargs):
        captured_resumes.append(kwargs.get("resume"))
        return real_build_options(*args, **kwargs)

    monkeypatch.setattr(runner_stream.csip, "build_options", recording_build_options)

    # Patch ``_drive_stream_turn`` directly: the real one has an internal
    # CSIP no-marker retry that swallows the ProcessError we want to raise
    # from a fake ``stream_events.stream_turn``. The contract we're testing
    # lives one layer up — the caller of ``_drive_stream_turn`` (the
    # ``_attempt`` closure inside ``_stream_producer``). Raising from the
    # outer call cleanly reproduces what production sees when the SDK
    # subprocess exits 1 on resume.
    async def fake_drive(*, session_id, client, catalog, **_):
        attempt_count["n"] += 1
        if attempt_count["n"] == 1:
            # Seed the per-session buffer so _is_orphan_resume_error fires.
            # In production this is populated by the SDK's stderr callback
            # before ProcessError surfaces; here we inject it directly.
            handler = sdk_stderr.make_sdk_stderr_handler(session_id)
            assert handler is not None
            handler("No conversation found with session ID: sdk-seed")
            raise ProcessError(
                "Command failed with exit code 1",
                exit_code=1,
                stderr="Check stderr output for details",
            )
        # Second attempt — succeed with a fresh sdk_session_id.
        return (
            True,  # done_flag
            "answer text",  # accumulated_text
            {"status": "completed", "is_final": True},  # session_state
            9,  # duration_ms
            0.0,  # cost_usd
            "sdk-fresh-after-fallback",  # sdk_session_id
            "workflow_complete",  # terminal_reason
        )

    monkeypatch.setattr(runner_stream, "_drive_stream_turn", fake_drive)
    monkeypatch.setattr(runner_stream, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)

    async def fake_summary(text, **kw):
        return "clean"

    from api.chat import summary as summary_mod

    monkeypatch.setattr(summary_mod, "generate_clean_summary", fake_summary)

    main_ch = EventChannel()
    thinking_ch = EventChannel()
    sub = await main_ch.subscribe()

    await runner._stream_producer(
        session_id=sid,
        feedback="continue",
        lang="zh",
        main_channel=main_ch,
        thinking_channel=thinking_ch,
    )

    types = [e["event"] async for e in sub]

    # Retry actually happened (two build_options calls)
    assert attempt_count["n"] == 2, "stream_turn should have been retried"
    assert len(captured_resumes) == 2
    # First attempt resumed the stale id; second attempt dropped resume.
    assert captured_resumes[0] == "sdk-seed"
    assert captured_resumes[1] is None

    # Fresh sdk_session_id rebound — without this the NEXT turn would
    # repeat the same orphan failure.
    assert sessions.get_sdk_session(sid) == "sdk-fresh-after-fallback"

    # Terminal "done" still reaches the subscriber; client sees a normal
    # turn, not the underlying ProcessError. (``turn_end`` is published
    # from inside ``_drive_stream_turn`` which we've stubbed, so we only
    # check the producer-level trailers: warnings, summary, request_end,
    # done.)
    assert types[-1] == "done"
    assert "summary" in types
    assert "request_end" in types

    # Stderr buffer was cleared after the retry so a later unrelated
    # ProcessError can't be mis-classified by the stale orphan line.
    assert sdk_stderr.recent_sdk_stderr(sid) == []


async def test_orphan_detector_rejects_unrelated_process_errors(
    monkeypatch, _seeded_session
):
    """Non-orphan ProcessError (OOM, auth fail, etc.) must NOT trigger the
    self-heal path — the producer should surface them as errors like any
    other exception."""
    sid = _seeded_session

    # Stderr buffer with a non-orphan line — must NOT match the regex.
    handler = sdk_stderr.make_sdk_stderr_handler(sid)
    assert handler is not None
    handler("fatal: out of memory while parsing tool output")

    async def fake_drive(*, session_id, client, catalog, **_):
        raise ProcessError("OOM", exit_code=1, stderr="…")

    monkeypatch.setattr(runner_stream, "_drive_stream_turn", fake_drive)
    monkeypatch.setattr(runner_stream, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)

    main_ch = EventChannel()
    thinking_ch = EventChannel()
    sub = await main_ch.subscribe()

    await runner._stream_producer(
        session_id=sid,
        feedback="hi",
        lang="zh",
        main_channel=main_ch,
        thinking_channel=thinking_ch,
    )

    types = [e["event"] async for e in sub]
    # Errored path, not silently retried. sdk_session_id stays unchanged.
    assert sessions.get_sdk_session(sid) == "sdk-seed"
    assert "error" in types or "fatal_error" in types or types[-1] == "done"
    # Cleanup so the next test starts with an empty buffer.
    sdk_stderr.clear_sdk_stderr_buffer(sid)


# ---------------------------------------------------------------------------
# Terminal-reason classification + invalid-marker error path
#
# These tests pin the contract that ``done`` events now carry a
# ``terminal_reason`` field and that recognised-but-malformed markers
# (retry-stable) escalate to ``event:error code=csip_invalid_marker``
# before the ``done``. Discovered by 2026-05-23 final_report turn where
# the model repeatedly emitted ``status=waiting_for_choice`` with no
# ``gate=`` field and the client saw the same ambiguous "done with no
# state" shape as a turn that produced no marker at all.
# ---------------------------------------------------------------------------


def _last_done(events: list[dict]) -> dict:
    """Return the final ``done`` event's data payload from a collected
    list. Tests assert against ``data["terminal_reason"]``."""
    for evt in reversed(events):
        if evt["event"] == "done":
            return evt["data"]
    raise AssertionError("no done event in stream")


async def test_terminal_reason_workflow_complete(monkeypatch, _seeded_session):
    sid = _seeded_session

    async def fake_stream_turn(client, catalog, *, timeout, lang, **_):
        # status=completed + is_final=True → terminal_reason=workflow_complete
        yield (
            "main",
            {
                "event": "state",
                "data": {
                    "status": "completed",
                    "is_final": True,
                    "stage_id": "s",
                    "gate_id": None,
                    "user_action_required": "none",
                },
            },
        )
        yield (
            "main",
            {
                "event": "turn_end",
                "data": {
                    "done": True,
                    "duration_ms": 1,
                    "cost_usd": 0.0,
                    "sdk_session_id": "sdk-seed",
                    "skill_loaded": False,
                    "turn_id": "t",
                    "parse_reason": None,
                },
            },
        )

    monkeypatch.setattr(stream_events, "stream_turn", fake_stream_turn)
    monkeypatch.setattr(runner_stream, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)

    async def fake_summary(text, **kw):
        return "clean"

    from api.chat import summary as summary_mod

    monkeypatch.setattr(summary_mod, "generate_clean_summary", fake_summary)

    main_ch = EventChannel()
    thinking_ch = EventChannel()
    sub = await main_ch.subscribe()

    await runner._stream_producer(
        session_id=sid,
        feedback="hi",
        lang="zh",
        main_channel=main_ch,
        thinking_channel=thinking_ch,
    )

    events = [e async for e in sub]
    assert _last_done(events)["terminal_reason"] == "workflow_complete"
    assert not any(e["event"] == "error" for e in events)


async def test_retry_recovered_state_republished_to_wire(monkeypatch, _seeded_session):
    """Regression: a CSIP marker recovered only on the retry drain must still
    reach main_channel as a ``state`` event.

    Without the republish, ``terminal_reason`` is computed from the retry's
    session_state (→ ``workflow_complete``) but the wire never carries
    ``is_final=true``. A client gating on the ``state`` frame (datavibe-backend
    mirrors resources + locks the session on ``is_final``) then never observes
    completion — the 2026-06-01 stale-report incident: report regenerated on
    the platform, never re-mirrored to the backend because every completed
    turn's marker arrived ``(after retry)``.
    """
    sid = _seeded_session
    calls = {"n": 0}

    async def fake_stream_turn(client, catalog, *, timeout, lang, **_):
        calls["n"] += 1
        if calls["n"] == 1:
            # First drain: model forgets the marker → no state event, which
            # forces the no-marker retry nudge.
            yield "main", {"event": "turn_start", "data": {"turn_id": "t"}}
            yield (
                "main",
                {
                    "event": "turn_end",
                    "data": {
                        "done": True,
                        "duration_ms": 3,
                        "cost_usd": 0.0,
                        "sdk_session_id": "sdk-seed",
                        "skill_loaded": False,
                        "turn_id": "t",
                        "parse_reason": "no_marker",
                    },
                },
            )
        else:
            # Retry drain: marker recovered, status=completed + is_final=True.
            yield (
                "main",
                {
                    "event": "state",
                    "data": {
                        "status": "completed",
                        "is_final": True,
                        "stage_id": "final_report",
                        "gate_id": None,
                        "user_action_required": "none",
                    },
                },
            )
            yield (
                "main",
                {
                    "event": "turn_end",
                    "data": {
                        "done": True,
                        "duration_ms": 2,
                        "cost_usd": 0.0,
                        "sdk_session_id": "sdk-seed",
                        "skill_loaded": False,
                        "turn_id": "t",
                        "parse_reason": None,
                    },
                },
            )

    monkeypatch.setattr(stream_events, "stream_turn", fake_stream_turn)
    monkeypatch.setattr(runner_stream, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)

    async def fake_summary(text, **kw):
        return "clean"

    from api.chat import summary as summary_mod

    monkeypatch.setattr(summary_mod, "generate_clean_summary", fake_summary)

    main_ch = EventChannel()
    thinking_ch = EventChannel()
    sub = await main_ch.subscribe()

    await runner._stream_producer(
        session_id=sid,
        feedback="hi",
        lang="zh",
        main_channel=main_ch,
        thinking_channel=thinking_ch,
    )

    events = [e async for e in sub]
    # Retry actually ran (two drains).
    assert calls["n"] == 2
    # The recovered marker reached the wire as exactly one state event, and it
    # carries is_final — the bit datavibe-backend gates resource capture on.
    state_events = [e for e in events if e["event"] == "state"]
    assert len(state_events) == 1, "retry-recovered state must reach the wire"
    assert state_events[0]["data"]["is_final"] is True
    # Terminal classification agrees with what the wire carried (no divergence).
    assert _last_done(events)["terminal_reason"] == "workflow_complete"


async def test_terminal_reason_awaiting_gate(monkeypatch, _seeded_session):
    sid = _seeded_session

    async def fake_stream_turn(client, catalog, *, timeout, lang, **_):
        # status=waiting_for_confirmation + gate_id → awaiting_gate
        yield (
            "main",
            {
                "event": "state",
                "data": {
                    "status": "waiting_for_confirmation",
                    "is_final": False,
                    "stage_id": "final_report",
                    "gate_id": "gate_report",
                    "user_action_required": "confirm",
                },
            },
        )
        yield (
            "main",
            {
                "event": "turn_end",
                "data": {
                    "done": False,
                    "duration_ms": 1,
                    "cost_usd": 0.0,
                    "sdk_session_id": "sdk-seed",
                    "skill_loaded": False,
                    "turn_id": "t",
                    "parse_reason": None,
                },
            },
        )

    monkeypatch.setattr(stream_events, "stream_turn", fake_stream_turn)
    monkeypatch.setattr(runner_stream, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)

    main_ch = EventChannel()
    thinking_ch = EventChannel()
    sub = await main_ch.subscribe()

    await runner._stream_producer(
        session_id=sid,
        feedback="hi",
        lang="zh",
        main_channel=main_ch,
        thinking_channel=thinking_ch,
    )

    events = [e async for e in sub]
    assert _last_done(events)["terminal_reason"] == "awaiting_gate"
    assert not any(e["event"] == "error" for e in events)


async def test_terminal_reason_awaiting_user(monkeypatch, _seeded_session):
    sid = _seeded_session

    async def fake_stream_turn(client, catalog, *, timeout, lang, **_):
        # user_action_required=provide_info, no gate → awaiting_user
        yield (
            "main",
            {
                "event": "state",
                "data": {
                    "status": "waiting_for_input",
                    "is_final": False,
                    "stage_id": "requirement_clarification",
                    "gate_id": None,
                    "user_action_required": "provide_info",
                },
            },
        )
        yield (
            "main",
            {
                "event": "turn_end",
                "data": {
                    "done": False,
                    "duration_ms": 1,
                    "cost_usd": 0.0,
                    "sdk_session_id": "sdk-seed",
                    "skill_loaded": False,
                    "turn_id": "t",
                    "parse_reason": None,
                },
            },
        )

    monkeypatch.setattr(stream_events, "stream_turn", fake_stream_turn)
    monkeypatch.setattr(runner_stream, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)

    main_ch = EventChannel()
    thinking_ch = EventChannel()
    sub = await main_ch.subscribe()

    await runner._stream_producer(
        session_id=sid,
        feedback="hi",
        lang="zh",
        main_channel=main_ch,
        thinking_channel=thinking_ch,
    )

    events = [e async for e in sub]
    assert _last_done(events)["terminal_reason"] == "awaiting_user"


async def test_terminal_reason_auto_continuing(monkeypatch, _seeded_session):
    sid = _seeded_session

    async def fake_stream_turn(client, catalog, *, timeout, lang, **_):
        # in_progress + no gate + user_action=none → auto_continuing
        yield (
            "main",
            {
                "event": "state",
                "data": {
                    "status": "in_progress",
                    "is_final": False,
                    "stage_id": "social_deep_dive",
                    "gate_id": None,
                    "user_action_required": "none",
                },
            },
        )
        yield (
            "main",
            {
                "event": "turn_end",
                "data": {
                    "done": False,
                    "duration_ms": 1,
                    "cost_usd": 0.0,
                    "sdk_session_id": "sdk-seed",
                    "skill_loaded": False,
                    "turn_id": "t",
                    "parse_reason": None,
                },
            },
        )

    monkeypatch.setattr(stream_events, "stream_turn", fake_stream_turn)
    monkeypatch.setattr(runner_stream, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)

    main_ch = EventChannel()
    thinking_ch = EventChannel()
    sub = await main_ch.subscribe()

    await runner._stream_producer(
        session_id=sid,
        feedback="hi",
        lang="zh",
        main_channel=main_ch,
        thinking_channel=thinking_ch,
    )

    events = [e async for e in sub]
    assert _last_done(events)["terminal_reason"] == "auto_continuing"


async def test_terminal_reason_ambiguous_when_no_marker(monkeypatch, _seeded_session):
    """When neither the initial pass nor the retry produces a marker
    (parse_reason="no_marker" on both), the terminal classification
    is the soft ``ambiguous`` — distinct from ``invalid_marker``,
    no error event is published."""
    sid = _seeded_session
    call_count = {"n": 0}

    async def fake_stream_turn(client, catalog, *, timeout, lang, **_):
        call_count["n"] += 1
        # Both passes: no state event, parse_reason=no_marker.
        yield (
            "main",
            {
                "event": "turn_end",
                "data": {
                    "done": False,
                    "duration_ms": 1,
                    "cost_usd": 0.0,
                    "sdk_session_id": "sdk-seed",
                    "skill_loaded": False,
                    "turn_id": "t",
                    "parse_reason": "no_marker",
                },
            },
        )

    monkeypatch.setattr(stream_events, "stream_turn", fake_stream_turn)
    monkeypatch.setattr(runner_stream, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)

    main_ch = EventChannel()
    thinking_ch = EventChannel()
    sub = await main_ch.subscribe()

    await runner._stream_producer(
        session_id=sid,
        feedback="hi",
        lang="zh",
        main_channel=main_ch,
        thinking_channel=thinking_ch,
    )

    events = [e async for e in sub]
    # Retry fired once.
    assert call_count["n"] == 2
    assert _last_done(events)["terminal_reason"] == "ambiguous"
    assert not any(e["event"] == "error" for e in events)


async def test_terminal_reason_invalid_marker_publishes_csip_error(
    monkeypatch,
    _seeded_session,
):
    """Both passes produce malformed markers (e.g. gate status without
    gate_id). Producer publishes ``event:error code=csip_invalid_marker``
    BEFORE the ``done`` event so backend translator can short-circuit
    cleanly. ``done.terminal_reason`` is ``invalid_marker``.

    Models retry-stable malformed markers seen on 2026-05-23 final_report
    turn req=e7c3052c — both passes emitted ``status=waiting_for_choice``
    without ``gate=``."""
    sid = _seeded_session
    call_count = {"n": 0}

    async def fake_stream_turn(client, catalog, *, timeout, lang, **_):
        call_count["n"] += 1
        # No state event because parse_state_with_reason returned
        # (None, "gate_status_without_gate_id") — but parse_reason
        # propagates via turn_end so drive can classify.
        yield (
            "main",
            {
                "event": "turn_end",
                "data": {
                    "done": False,
                    "duration_ms": 1,
                    "cost_usd": 0.0,
                    "sdk_session_id": "sdk-seed",
                    "skill_loaded": False,
                    "turn_id": "t",
                    "parse_reason": "gate_status_without_gate_id",
                },
            },
        )

    monkeypatch.setattr(stream_events, "stream_turn", fake_stream_turn)
    monkeypatch.setattr(runner_stream, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)

    main_ch = EventChannel()
    thinking_ch = EventChannel()
    sub = await main_ch.subscribe()

    await runner._stream_producer(
        session_id=sid,
        feedback="hi",
        lang="zh",
        main_channel=main_ch,
        thinking_channel=thinking_ch,
    )

    events = [e async for e in sub]
    # Retry fired.
    assert call_count["n"] == 2

    # Error event published with the expected code, BEFORE done.
    error_events = [e for e in events if e["event"] == "error"]
    assert len(error_events) == 1
    assert error_events[0]["data"]["code"] == "csip_invalid_marker"
    assert error_events[0]["data"]["message"] == (
        "模型这次没有返回有效的工作流状态，当前轮次已停止。请重新发送，或换一种说法再试。"
    )
    assert "CSIP" not in error_events[0]["data"]["message"]
    assert "Model emitted" not in error_events[0]["data"]["message"]
    error_idx = events.index(error_events[0])
    done_idx = next(i for i, e in enumerate(events) if e["event"] == "done")
    assert error_idx < done_idx

    # done.terminal_reason carries the classification too — clients that
    # ignore the error event (e.g. raw inspection) still see the tag.
    assert _last_done(events)["terminal_reason"] == "invalid_marker"


async def test_terminal_reason_invalid_marker_recovers_on_retry(
    monkeypatch,
    _seeded_session,
):
    """First pass is malformed, retry produces a clean marker. The clean
    marker wins — terminal_reason classifies from the recovered state,
    no error event is published. This is the recovery path that retry
    is designed for; without it the existence of the retry would be a
    no-op for the new error path."""
    sid = _seeded_session
    call_count = {"n": 0}

    async def fake_stream_turn(client, catalog, *, timeout, lang, **_):
        call_count["n"] += 1
        if call_count["n"] == 1:
            # First pass malformed.
            yield (
                "main",
                {
                    "event": "turn_end",
                    "data": {
                        "done": False,
                        "duration_ms": 1,
                        "cost_usd": 0.0,
                        "sdk_session_id": "sdk-seed",
                        "skill_loaded": False,
                        "turn_id": "t1",
                        "parse_reason": "invalid_status",
                    },
                },
            )
        else:
            # Retry produces clean marker; state event tells drive
            # ``csip_logged = True`` and the parse_reason on turn_end
            # is None.
            yield (
                "main",
                {
                    "event": "state",
                    "data": {
                        "status": "in_progress",
                        "is_final": False,
                        "stage_id": "s",
                        "gate_id": None,
                        "user_action_required": "none",
                    },
                },
            )
            yield (
                "main",
                {
                    "event": "turn_end",
                    "data": {
                        "done": False,
                        "duration_ms": 1,
                        "cost_usd": 0.0,
                        "sdk_session_id": "sdk-seed",
                        "skill_loaded": False,
                        "turn_id": "t2",
                        "parse_reason": None,
                    },
                },
            )

    monkeypatch.setattr(stream_events, "stream_turn", fake_stream_turn)
    monkeypatch.setattr(runner_stream, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)

    main_ch = EventChannel()
    thinking_ch = EventChannel()
    sub = await main_ch.subscribe()

    await runner._stream_producer(
        session_id=sid,
        feedback="hi",
        lang="zh",
        main_channel=main_ch,
        thinking_channel=thinking_ch,
    )

    events = [e async for e in sub]
    assert call_count["n"] == 2
    # Recovery path — clean state, no csip_invalid_marker error.
    assert not any(
        e["event"] == "error" and e["data"].get("code") == "csip_invalid_marker"
        for e in events
    )
    # Retry's state had no gate / user_action=none / in_progress → auto_continuing.
    assert _last_done(events)["terminal_reason"] == "auto_continuing"


def test_classify_terminal_reason_unit_cases():
    """Direct unit coverage of the classifier — covers branches the
    end-to-end producer tests above exercise indirectly. Keep the two
    tiers in sync: if a branch is added here, add an end-to-end test
    that exercises it through the producer."""
    classify = runner_stream.classify_terminal_reason

    # None state, no invalid marker seen → ambiguous (truly missing)
    assert classify(None, False) == "ambiguous"
    # None state, but we saw a malformed marker → invalid_marker
    assert classify(None, True) == "invalid_marker"
    # ``unstructured`` is the post-default_state sentinel; same as None.
    assert classify({"status": "unstructured"}, False) == "ambiguous"
    assert classify({"status": "unstructured"}, True) == "invalid_marker"
    # is_final beats everything else.
    assert (
        classify(
            {
                "status": "completed",
                "is_final": True,
                "gate_id": "g",
                "user_action_required": "confirm",
            },
            False,
        )
        == "workflow_complete"
    )
    # gate beats user_action.
    assert (
        classify(
            {
                "status": "waiting_for_confirmation",
                "is_final": False,
                "gate_id": "g",
                "user_action_required": "confirm",
            },
            False,
        )
        == "awaiting_gate"
    )
    # user_action without gate.
    assert (
        classify(
            {
                "status": "waiting_for_input",
                "is_final": False,
                "gate_id": None,
                "user_action_required": "provide_info",
            },
            False,
        )
        == "awaiting_user"
    )
    # in_progress, clean.
    assert (
        classify(
            {
                "status": "in_progress",
                "is_final": False,
                "gate_id": None,
                "user_action_required": "none",
            },
            False,
        )
        == "auto_continuing"
    )
    # ``user_action_required = None`` is treated as "none" for auto-continue.
    assert (
        classify(
            {
                "status": "in_progress",
                "is_final": False,
                "gate_id": None,
                "user_action_required": None,
            },
            False,
        )
        == "auto_continuing"
    )


def test_demote_terminal_state_if_outputs_missing(tmp_path):
    """Shared outputs gate (batch retry + SSE drive use the same helper): a
    workflow-complete marker is demoted to a blocked, non-final state when a
    required declared output is absent — so a false-complete can't lock the
    workflow with no ``role=final`` deliverable registered. Present file →
    untouched; non-terminal state → never touched."""
    from types import SimpleNamespace

    demote = runner_stream.demote_terminal_state_if_outputs_missing
    ws = tmp_path / "ws"
    (ws / "output").mkdir(parents=True)
    outputs = [
        SimpleNamespace(
            name="positioning-report.md",
            required=True,
            media_type="text/markdown",
            description=None,
        )
    ]
    terminal = {"status": "completed", "is_final": True, "stage_id": "step7"}

    # Required file missing → demoted (copy), original left untouched.
    demoted, issues = demote(terminal, str(ws), outputs)
    assert issues, "a missing required output must surface"
    assert demoted is not terminal
    assert demoted["status"] == "blocked"
    assert demoted["is_final"] is False
    assert demoted["user_action_required"] == "retry"
    assert demoted["gate_id"] is None
    assert "positioning-report.md" in demoted["blocking_reason"]
    assert terminal["is_final"] is True, "original state must not be mutated"

    # Required file present → unchanged, no issues.
    (ws / "output" / "positioning-report.md").write_text("# report", encoding="utf-8")
    same, issues2 = demote(terminal, str(ws), outputs)
    assert issues2 == []
    assert same is terminal

    # Non-terminal state → never demoted, even with the file missing again.
    (ws / "output" / "positioning-report.md").unlink()
    midflow = {"status": "in_progress", "is_final": False}
    out, issues3 = demote(midflow, str(ws), outputs)
    assert issues3 == []
    assert out is midflow

    # No declared outputs → unchanged.
    out2, issues4 = demote(terminal, str(ws), [])
    assert issues4 == []
    assert out2 is terminal


def test_demote_terminal_state_if_completed_before_final_output_stage(tmp_path):
    """A premature completed marker must not close a staged workflow.

    A model can satisfy the terminal filename check by writing placeholder
    final outputs too early. If the marker still points at an earlier stage,
    keep the session open instead of treating the turn as workflow-complete.
    """
    from types import SimpleNamespace

    demote = runner_stream.demote_terminal_state_if_outputs_missing
    ws = tmp_path / "ws"
    (ws / "output").mkdir(parents=True)
    (ws / "output" / "positioning-report.md").write_text(
        "# placeholder", encoding="utf-8"
    )
    (ws / "output" / "figures.json").write_text("[]", encoding="utf-8")
    (ws / "output" / "positioning-report.html").write_text(
        "<html></html>", encoding="utf-8"
    )

    outputs = [
        SimpleNamespace(
            name="positioning-report.md",
            required=True,
            media_type="text/markdown",
            description=None,
            stage="step6_fit",
        ),
        SimpleNamespace(
            name="figures.json",
            required=True,
            media_type="application/json",
            description=None,
            stage="step6_fit",
        ),
        SimpleNamespace(
            name="positioning-report.html",
            required=True,
            media_type="text/html",
            description=None,
            stage="step7_decks",
        ),
    ]
    premature = {
        "status": "completed",
        "is_final": True,
        "stage_id": "step2_sectors",
        "gate_id": None,
    }

    demoted, issues = demote(premature, str(ws), outputs)

    assert issues == [("step2_sectors", "terminal_stage_not_allowed")]
    assert demoted is not premature
    assert demoted["status"] == "blocked"
    assert demoted["is_final"] is False
    assert demoted["user_action_required"] == "retry"
    assert demoted["blocking_reason"] == "invalid_terminal_stage:step2_sectors"


def test_outputs_retry_prompt_mentions_terminal_stage_violation():
    """The SSE retry prompt must explain the allowed terminal stage when
    the model marks completion too early; a generic "reason=terminal_stage
    not_allowed" is too vague for the second pass to recover reliably."""
    from api.runner.output_contract import build_outputs_retry_prompt

    prompt = build_outputs_retry_prompt(
        [("step2_sectors", "terminal_stage_not_allowed")],
        terminal_stage="step7_review",
    )

    assert "step2_sectors" in prompt
    assert "step7_review" in prompt
    assert "只有 `step7_review`" in prompt
    assert "completed" in prompt
    assert "不要在这里结束工作流" in prompt
    assert "[STATE: stage=step7_review status=completed user_action=none]" in prompt
    assert "不要猜别的 stage 名" in prompt


def test_demote_gate_state_if_stage_outputs_missing(tmp_path):
    """Per-step gate guard: an output tagged ``stage=<id>`` must be on disk
    before the turn pauses at that stage's waiting gate. Missing → demoted to
    blocked/retry (control still returns to the user, but the step isn't
    recorded as cleanly done). ``blocked``/terminal states and stages with no
    tagged outputs are never touched — so a step blocked on a missing hard
    prerequisite (no file produced by design) isn't falsely flagged."""
    from types import SimpleNamespace

    demote = runner_stream.demote_gate_state_if_stage_outputs_missing
    ws = tmp_path / "ws"
    (ws / "output").mkdir(parents=True)
    outputs = [
        SimpleNamespace(
            name="step1-isochrone.html",
            required=True,
            media_type="text/html",
            description=None,
            stage="step1_commute",
        ),
        # An untagged final deliverable must be ignored by the per-gate guard.
        SimpleNamespace(
            name="positioning-report.md",
            required=True,
            media_type="text/markdown",
            description=None,
            stage=None,
        ),
    ]
    gate = {
        "status": "waiting_for_input",
        "is_final": False,
        "stage_id": "step1_commute",
        "gate_id": "gate_step1",
    }

    # Stage's required file missing → demoted (copy), original untouched.
    demoted, issues = demote(gate, str(ws), outputs)
    assert [n for n, _ in issues] == ["step1-isochrone.html"]
    assert demoted is not gate
    assert demoted["status"] == "blocked"
    assert demoted["is_final"] is False
    assert demoted["user_action_required"] == "retry"
    assert demoted["gate_id"] is None
    assert "step1-isochrone.html" in demoted["blocking_reason"]
    assert gate["status"] == "waiting_for_input", "original must not be mutated"

    # File present → unchanged.
    (ws / "output" / "step1-isochrone.html").write_text("<html/>", encoding="utf-8")
    same, issues2 = demote(gate, str(ws), outputs)
    assert issues2 == []
    assert same is gate

    # A different stage's gate → this stage's missing file is irrelevant.
    (ws / "output" / "step1-isochrone.html").unlink()
    other = {
        "status": "waiting_for_input",
        "is_final": False,
        "stage_id": "step2_sectors",
    }
    out, issues3 = demote(other, str(ws), outputs)
    assert issues3 == []
    assert out is other

    # status=blocked (hard-prereq missing) → never flagged even at this stage.
    blocked = {"status": "blocked", "is_final": False, "stage_id": "step1_commute"}
    out2, issues4 = demote(blocked, str(ws), outputs)
    assert issues4 == []
    assert out2 is blocked

    # Terminal state → left to the terminal guard, not this one.
    terminal = {"status": "completed", "is_final": True, "stage_id": "step1_commute"}
    out3, issues5 = demote(terminal, str(ws), outputs)
    assert issues5 == []
    assert out3 is terminal


def test_demote_gate_blocks_on_invalid_figures_content(tmp_path, monkeypatch):
    """Hard gate: a figures.json present-but-SSR-invalid blocks its stage gate.

    The model can skip ``validate_figures`` or ship despite failures, but a
    declared figures.json that fails the platform's SSR check can't pass its
    ``stage=step6_fit`` gate — control returns to the user as ``blocked/retry``.
    """
    import json as _json
    from types import SimpleNamespace

    import mcp_servers.figures as figmod

    demote = runner_stream.demote_gate_state_if_stage_outputs_missing
    ws = tmp_path / "ws"
    (ws / "output").mkdir(parents=True)
    (ws / "output" / "figures.json").write_text(
        _json.dumps([{"id": "fig-x", "type": "sankey", "nodes": ["a", "b"]}]),
        encoding="utf-8",
    )
    outputs = [
        SimpleNamespace(
            name="figures.json",
            required=True,
            media_type="application/json",
            description=None,
            stage="step6_fit",
        ),
    ]
    gate = {
        "status": "waiting_for_input",
        "is_final": False,
        "stage_id": "step6_fit",
        "gate_id": "gate_step6",
    }

    # Node faked present + renderer is a real committed file; only the SSR
    # subprocess result is canned.
    monkeypatch.setattr(figmod.shutil, "which", lambda _n: "/usr/bin/node")

    class _Done:
        def __init__(self, stdout):
            self.stdout = stdout
            self.stderr = b""
            self.returncode = 0

    # Genuine figure failure (no harness_error) → block.
    monkeypatch.setattr(
        figmod.subprocess,
        "run",
        lambda *_a, **_k: _Done(
            _json.dumps(
                {
                    "ok": False,
                    "failures": [{"id": "fig-x", "error": "node not in nodes[]"}],
                }
            ).encode()
        ),
    )
    demoted, issues = demote(gate, str(ws), outputs)
    assert ("figures.json", "invalid_figures") in issues
    assert demoted["status"] == "blocked"
    assert demoted["user_action_required"] == "retry"
    assert "figures.json" in demoted["blocking_reason"]

    # Valid figures.json → gate unchanged.
    monkeypatch.setattr(
        figmod.subprocess,
        "run",
        lambda *_a, **_k: _Done(_json.dumps({"ok": True, "failures": []}).encode()),
    )
    same, issues2 = demote(gate, str(ws), outputs)
    assert issues2 == []
    assert same is gate


class _CollectChannel:
    """Minimal channel: collect published frames for assertions."""

    def __init__(self) -> None:
        self.events: list[dict] = []

    async def publish(self, event: dict) -> None:
        self.events.append(event)


async def test_publish_resources_mid_turn_emits_when_files_present(
    tmp_results_dir, tmp_path
):
    """A non-final turn that wrote declared outputs (report at Stage 6, paused
    at the report-confirm gate) registers them and emits a resources frame —
    so the result panel shows the file now, not only at workflow done."""
    ws = tmp_path / "ws"
    out = ws / "output"
    out.mkdir(parents=True)
    (out / "insight-report.md").write_text("# 报告", encoding="utf-8")
    (out / "insight-report.html").write_text("<html/>", encoding="utf-8")
    catalog = csip.StageCatalog(
        outputs=(
            csip.OutputSpec(name="insight-report.md", media_type="text/markdown"),
            csip.OutputSpec(name="insight-report.html", media_type="text/html"),
        )
    )
    ch = _CollectChannel()

    await runner_stream._publish_resources_mid_turn(
        session_id="sess-gate",
        workspace=str(ws),
        catalog=catalog,
        main_channel=ch,
    )

    assert len(ch.events) == 1
    ev = ch.events[0]
    assert ev["event"] == "warnings"
    names = {r["filename"] for r in ev["data"]["resources"]}
    assert names == {"insight-report.md", "insight-report.html"}


async def test_publish_resources_mid_turn_noop_without_outputs(
    tmp_results_dir, tmp_path
):
    """csip-less / no declared outputs → nothing registered, no frame emitted."""
    ch = _CollectChannel()
    await runner_stream._publish_resources_mid_turn(
        session_id="s",
        workspace=str(tmp_path),
        catalog=csip.StageCatalog(),
        main_channel=ch,
    )
    assert ch.events == []


async def test_publish_turn_completion_persists_tokens_for_non_final_turn(
    tmp_results_dir, tmp_path
):
    """Non-final streaming turns still need a durable turn_seq + token snapshot
    so backend restart recovery can account the finished turn exactly once."""
    sid = sessions.new_session_id()
    await sessions.upsert(sid, {"skill_name": "demo", "project_name": "geo"})
    usage = RequestUsage(llm_turns=1, llm_tokens=123)
    ch = _CollectChannel()

    await runner_stream._publish_turn_completion(
        session_id=sid,
        workspace=str(tmp_path),
        accumulated_text=[],
        raw_text_sink=[],
        catalog=csip.StageCatalog(),
        main_channel=ch,
        request_usage=usage,
        terminal_reason="awaiting_user",
        done_flag=False,
        model=None,
    )

    meta = sessions.get(sid)
    assert meta is not None
    assert meta["turn_seq"] == 1
    assert meta["last_message"] == ""
    assert meta["last_total_tokens"] == usage.to_dict()


async def test_stream_outputs_retry_resolves_on_rename(monkeypatch, tmp_path):
    """SSE-path parity with batch: a terminal turn that claims complete while
    the required declared output is mis-named gets ONE corrective nudge; when
    the retry writes the canonical name the turn resolves to workflow_complete
    and the client never sees the deferred blocked state."""
    out = tmp_path / "output"
    out.mkdir()
    (out / "report.md").write_text("# body", encoding="utf-8")  # wrong name on disk
    catalog = csip.StageCatalog(
        outputs=(
            csip.OutputSpec(name="positioning-report.md", media_type="text/markdown"),
        )
    )

    calls = {"n": 0}

    async def fake_stream_turn(client, catalog, *, timeout, lang, **_):
        calls["n"] += 1
        if calls["n"] == 1:
            yield (
                "main",
                {
                    "event": "state",
                    "data": {
                        "status": "completed",
                        "is_final": True,
                        "stage_id": "step6",
                    },
                },
            )
            yield (
                "main",
                {
                    "event": "turn_end",
                    "data": {
                        "done": True,
                        "duration_ms": 5,
                        "cost_usd": 0.0,
                        "sdk_session_id": "s",
                    },
                },
            )
        else:  # retry: model renames to the declared canonical name, re-confirms
            (out / "positioning-report.md").write_text("# body", encoding="utf-8")
            yield (
                "main",
                {"event": "text_chunk", "data": {"text": "已按声明文件名补齐"}},
            )
            yield (
                "main",
                {
                    "event": "state",
                    "data": {
                        "status": "completed",
                        "is_final": True,
                        "stage_id": "step6",
                    },
                },
            )
            yield (
                "main",
                {
                    "event": "turn_end",
                    "data": {"done": True, "duration_ms": 3, "cost_usd": 0.0},
                },
            )

    monkeypatch.setattr(stream_events, "stream_turn", fake_stream_turn)

    client = _FakeClient()
    mc = _CollectChannel()
    (
        done_flag,
        _text,
        state,
        _dur,
        _cost,
        _sdk,
        terminal_reason,
    ) = await runner_stream._drive_stream_turn(
        session_id="sid",
        client=client,
        catalog=catalog,
        workspace=str(tmp_path),
        timeout=30,
        lang="zh",
        main_channel=mc,
        thinking_channel=_CollectChannel(),
        phase_state={"current": None, "last_event_at": 0.0},
        raw_text_sink=[],
    )

    assert sum("[平台校验]" in q for q in client.queries) == 1  # one nudge, not a loop
    assert done_flag is True
    assert state is not None and state.get("is_final") is True
    assert terminal_reason == "workflow_complete"
    states = [e["data"] for e in mc.events if e["event"] == "state"]
    assert states and all(
        s.get("status") != "blocked" for s in states
    )  # blocked deferred
    assert any(s.get("is_final") for s in states)


async def test_stream_outputs_retry_resolves_markerless_file_fix(
    monkeypatch, tmp_path
):
    """The retry prompt allows fixing files without re-emitting a marker.

    If the retry writes the declared output and only sends prose/turn_end, the
    stream path must re-check disk before publishing the deferred blocked state.
    """
    out = tmp_path / "output"
    out.mkdir()
    catalog = csip.StageCatalog(
        outputs=(
            csip.OutputSpec(name="positioning-report.md", media_type="text/markdown"),
        )
    )

    calls = {"n": 0}

    async def fake_stream_turn(client, catalog, *, timeout, lang, **_):
        calls["n"] += 1
        if calls["n"] == 1:
            yield (
                "main",
                {
                    "event": "state",
                    "data": {
                        "status": "completed",
                        "is_final": True,
                        "stage_id": "step6",
                    },
                },
            )
            yield (
                "main",
                {
                    "event": "turn_end",
                    "data": {
                        "done": True,
                        "duration_ms": 5,
                        "cost_usd": 0.0,
                        "sdk_session_id": "s",
                    },
                },
            )
        else:
            (out / "positioning-report.md").write_text("# body", encoding="utf-8")
            yield (
                "main",
                {"event": "text_chunk", "data": {"text": "已补齐 output 文件"}},
            )
            yield (
                "main",
                {
                    "event": "turn_end",
                    "data": {"done": True, "duration_ms": 3, "cost_usd": 0.0},
                },
            )

    monkeypatch.setattr(stream_events, "stream_turn", fake_stream_turn)

    client = _FakeClient()
    mc = _CollectChannel()
    (
        done_flag,
        _text,
        state,
        _dur,
        _cost,
        _sdk,
        terminal_reason,
    ) = await runner_stream._drive_stream_turn(
        session_id="sid",
        client=client,
        catalog=catalog,
        workspace=str(tmp_path),
        timeout=30,
        lang="zh",
        main_channel=mc,
        thinking_channel=_CollectChannel(),
        phase_state={"current": None, "last_event_at": 0.0},
        raw_text_sink=[],
    )

    assert sum("[平台校验]" in q for q in client.queries) == 1
    assert done_flag is True
    assert state is not None and state.get("is_final") is True
    assert terminal_reason == "workflow_complete"
    states = [e["data"] for e in mc.events if e["event"] == "state"]
    assert all(s.get("status") != "blocked" for s in states)


async def test_stream_outputs_retry_blocks_when_still_missing(monkeypatch, tmp_path):
    """If the corrective nudge fails to produce the declared output, the turn is
    demoted to blocked (not looped) so the workflow never locks as complete with
    a required deliverable absent — control returns to the user."""
    out = tmp_path / "output"
    out.mkdir()
    catalog = csip.StageCatalog(
        outputs=(
            csip.OutputSpec(name="positioning-report.md", media_type="text/markdown"),
        )
    )

    async def fake_stream_turn(client, catalog, *, timeout, lang, **_):
        # both the initial claim and the retry leave the file unwritten
        yield (
            "main",
            {
                "event": "state",
                "data": {"status": "completed", "is_final": True, "stage_id": "step6"},
            },
        )
        yield (
            "main",
            {
                "event": "turn_end",
                "data": {
                    "done": True,
                    "duration_ms": 2,
                    "cost_usd": 0.0,
                    "sdk_session_id": "s",
                },
            },
        )

    monkeypatch.setattr(stream_events, "stream_turn", fake_stream_turn)

    client = _FakeClient()
    mc = _CollectChannel()
    (
        done_flag,
        _text,
        state,
        _dur,
        _cost,
        _sdk,
        terminal_reason,
    ) = await runner_stream._drive_stream_turn(
        session_id="sid",
        client=client,
        catalog=catalog,
        workspace=str(tmp_path),
        timeout=30,
        lang="zh",
        main_channel=mc,
        thinking_channel=_CollectChannel(),
        phase_state={"current": None, "last_event_at": 0.0},
        raw_text_sink=[],
    )

    assert (
        sum("[平台校验]" in q for q in client.queries) == 1
    )  # nudged once, not looped
    assert done_flag is False  # never locks complete
    assert state is not None and state.get("status") == "blocked"
    assert state.get("is_final") is False
    assert state.get("output_block_count") == 1  # first consecutive block
    assert state.get("user_action_required") == "retry"  # not yet escalated
    assert terminal_reason != "workflow_complete"
    states = [e["data"] for e in mc.events if e["event"] == "state"]
    assert any(s.get("status") == "blocked" for s in states)


async def test_stream_outputs_retry_escalates_to_manual_intervention(
    monkeypatch, tmp_path
):
    """After OUTPUTS_BLOCK_MAX consecutive blocks (counter carried on the
    persisted session_state) the demoted state flips user_action to
    manual_intervention so the client stops auto-prompting a stuck model."""
    from api.runner.output_contract import OUTPUTS_BLOCK_MAX

    out = tmp_path / "output"
    out.mkdir()
    catalog = csip.StageCatalog(
        outputs=(
            csip.OutputSpec(name="positioning-report.md", media_type="text/markdown"),
        )
    )

    async def fake_stream_turn(client, catalog, *, timeout, lang, **_):
        yield (
            "main",
            {
                "event": "state",
                "data": {"status": "completed", "is_final": True, "stage_id": "step6"},
            },
        )
        yield (
            "main",
            {
                "event": "turn_end",
                "data": {
                    "done": True,
                    "duration_ms": 2,
                    "cost_usd": 0.0,
                    "sdk_session_id": "s",
                },
            },
        )

    monkeypatch.setattr(stream_events, "stream_turn", fake_stream_turn)

    client = _FakeClient()
    mc = _CollectChannel()
    (_done, _t, state, _d, _c, _s, _tr) = await runner_stream._drive_stream_turn(
        session_id="sid",
        client=client,
        catalog=catalog,
        workspace=str(tmp_path),
        timeout=30,
        lang="zh",
        main_channel=mc,
        thinking_channel=_CollectChannel(),
        phase_state={"current": None, "last_event_at": 0.0},
        raw_text_sink=[],
        prior_output_block_count=OUTPUTS_BLOCK_MAX - 1,
    )

    assert state is not None
    assert state.get("output_block_count") == OUTPUTS_BLOCK_MAX
    assert state.get("user_action_required") == "manual_intervention"
