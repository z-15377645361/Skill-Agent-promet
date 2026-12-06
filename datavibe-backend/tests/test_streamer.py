"""Tests for the SSE streaming bridge introduced to replace the poller.

Coverage:
- ``agent.stream_chat`` parses platform SSE frames into dicts
- ``streaming.run_streamer`` translates platform events to backend→frontend
  events per ``STREAMING-CONTRACT.md`` and persists the final assistant
  message exactly once
- ``GET /api/sessions/{id}/thinking`` forwards ``thinking_chunk`` as
  ``thinking_delta`` and closes on ``done``

All HTTP I/O is mocked via ``httpx.MockTransport``; no network calls.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
from unittest.mock import patch

import httpx
import pytest
from colab_sso.core.oauth2 import OAuth2AccessToken
from httpx import ASGITransport

from src import (
    agent,
    auth,
    main,
    pubsub,
    sessions,
    streaming,
)
from src.api import stream as api_stream

# DB path + auth-bypass override come from tests/conftest.py so multiple
# test files share one temp DB and the bypass stays off across the whole
# session.
from tests.conftest import TMP_DB_PATH

_TMP_DB_NAME = TMP_DB_PATH


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

# All sessions created in tests are owned by this user_id. The auth
# dependency override below pins the same value, so endpoint tests see
# their fixtures-created sessions instead of a 404 cross-user response.
_TEST_USER_ID = 1


def _fake_current_user() -> OAuth2AccessToken:
    return OAuth2AccessToken(
        tenant_id=1,
        user_id=_TEST_USER_ID,
        exp=2_000_000_000,
        scopes=[],
        expires_in=3600,
    )


@pytest.fixture(autouse=True)
async def _init_db():
    """Reset the DB + install fake auth before each test."""
    # Wipe and recreate
    if os.path.exists(_TMP_DB_NAME):
        os.unlink(_TMP_DB_NAME)
    await sessions.init_db()
    main.app.dependency_overrides[auth.current_user] = _fake_current_user
    yield
    main.app.dependency_overrides.pop(auth.current_user, None)


def _sse_payload(events: list[tuple[str, dict]]) -> str:
    """Encode a list of (event, data) tuples as an SSE payload."""
    out = []
    for i, (name, data) in enumerate(events, start=1):
        out.append(f"event: {name}\nid: {i}\ndata: {json.dumps(data)}\n\n")
    return "".join(out)


def _mock_stream_transport(
    events: list[tuple[str, dict]], status: int = 200
) -> httpx.MockTransport:
    """Build a MockTransport that returns an SSE response."""
    body = _sse_payload(events).encode("utf-8")

    def handler(request: httpx.Request) -> httpx.Response:
        if status != 200:
            return httpx.Response(status, content=b"")
        return httpx.Response(
            status,
            content=body,
            headers={"content-type": "text/event-stream"},
        )

    return httpx.MockTransport(handler)


# ---------------------------------------------------------------------------
# agent.stream_chat — parses platform SSE
# ---------------------------------------------------------------------------


async def test_stream_chat_parses_sse_frames():
    """stream_chat should yield dicts with parsed JSON data."""
    events = [
        ("turn_start", {"turn_id": "abc", "started_at": "2026-05-09T00:00:00Z"}),
        ("text_chunk", {"text": "Hello "}),
        ("text_chunk", {"text": "world"}),
        ("done", {}),
    ]
    transport = _mock_stream_transport(events)

    real_client = httpx.AsyncClient

    def fake_client(*args, **kwargs):
        kwargs["transport"] = transport
        return real_client(*args, **kwargs)

    with patch.object(agent.httpx, "AsyncClient", fake_client):
        out = []
        async for frame in agent.stream_chat("run-1", "feedback"):
            out.append(frame)

    assert [f["event"] for f in out] == ["turn_start", "text_chunk", "text_chunk", "done"]
    assert out[1]["data"] == {"text": "Hello "}
    assert out[3]["data"] == {}


async def test_stream_chat_404_raises_streaming_disabled():
    """A 404 response means the platform's STREAM_ENDPOINT_ENABLED is off."""
    transport = _mock_stream_transport([], status=404)

    real_client = httpx.AsyncClient

    def fake_client(*args, **kwargs):
        kwargs["transport"] = transport
        return real_client(*args, **kwargs)

    with patch.object(agent.httpx, "AsyncClient", fake_client):
        with pytest.raises(agent.StreamingDisabledError):
            async for _ in agent.stream_chat("run-1", "feedback"):
                pass


def test_parse_sse_buffer_handles_split_frames():
    """Frames spanning two reads should be reassembled in the leftover buffer."""
    # First chunk: complete frame + partial header of next frame
    chunk_a = 'event: text_chunk\ndata: {"text": "hi"}\n\nevent: don'
    frames, leftover = agent._parse_sse_buffer(chunk_a)
    assert len(frames) == 1
    assert frames[0]["event"] == "text_chunk"
    assert leftover == "event: don"

    # Append the rest and reparse
    chunk_b = leftover + "e\ndata: {}\n\n"
    frames, leftover = agent._parse_sse_buffer(chunk_b)
    assert len(frames) == 1
    assert frames[0]["event"] == "done"
    assert leftover == ""


def test_parse_sse_buffer_handles_non_json_data():
    """Non-JSON data fields should be returned as raw strings, not crash."""
    buf = "event: weird\ndata: not-json\n\n"
    frames, _ = agent._parse_sse_buffer(buf)
    assert frames[0]["data"] == "not-json"


# ---------------------------------------------------------------------------
# _run_streamer — translates platform events to frontend events
# ---------------------------------------------------------------------------


async def _drain_subscriber(
    queue: asyncio.Queue, until_event: str = "done", timeout: float = 2.0
) -> list[dict]:
    """Pull events off a subscriber queue until we see ``until_event``."""
    out: list[dict] = []
    deadline = asyncio.get_event_loop().time() + timeout
    while True:
        remaining = deadline - asyncio.get_event_loop().time()
        if remaining <= 0:
            raise AssertionError(f"Timed out waiting for {until_event!r}; got {out!r}")
        evt = await asyncio.wait_for(queue.get(), timeout=remaining)
        out.append(evt)
        if evt.get("event") == until_event:
            return out


async def test_run_streamer_translates_events_and_persists_summary():
    """Full happy-path: text deltas accumulate, summary replaces, message persists."""
    session = await sessions.create_session(
        user_id=_TEST_USER_ID,
        topic="topic",
        project_name="datavibe",
        skill_name="datavibe",
    )
    await sessions.update_session(session.id, platform_session_id="platform-run-1")

    platform_events = [
        ("turn_start", {"turn_id": "t1"}),
        ("phase", {"phase": "thinking"}),
        ("phase", {"phase": "tool_use"}),
        ("tool_use", {"name": "Read", "input_preview": "foo"}),
        ("tool_result", {"name": "Read", "len": 12, "is_error": False}),
        ("phase", {"phase": "text"}),
        ("text_chunk", {"text": "draft "}),
        ("text_chunk", {"text": "answer"}),
        (
            "state",
            {
                "stage_id": "s1",
                "stage_label": "Stage 1",
                "gate_id": "g1",
                "gate_label": "Gate 1",
                "status": "completed",
                "user_action_required": "none",
                "is_final": True,
            },
        ),
        (
            "warnings",
            {
                "warnings": [],
                "resources": [
                    {
                        "resource_id": "r1",
                        "filename": "out.md",
                        "media_type": "text/markdown",
                        "role": "primary",
                    },
                ],
            },
        ),
        ("summary", {"summary": "FINAL clean summary."}),
        ("turn_end", {"turn_id": "t1", "done": True}),
        ("done", {}),
    ]
    call_args: dict[str, str] = {}

    async def fake_stream_chat(run_id: str, feedback: str, lang: str = "zh"):
        call_args["run_id"] = run_id
        call_args["feedback"] = feedback
        call_args["lang"] = lang
        for evt in platform_events:
            yield {"event": evt[0], "data": evt[1]}

    queue = pubsub.subscribe(session.id)
    try:
        with patch.object(streaming, "stream_chat", fake_stream_chat):
            task = streaming.spawn_continued_turn(session.id, "platform-run-1", "go")
            received = await _drain_subscriber(queue, until_event="done")
            assert await task is None
    finally:
        pubsub.unsubscribe(session.id, queue)

    assert call_args == {"run_id": "platform-run-1", "feedback": "go", "lang": "zh"}

    names = [e["event"] for e in received]
    # Contract event names — translated, not the platform names.
    # tool_use / tool_result are intentionally NOT translated — tool
    # invocations are hidden from the frontend, see _translate_platform_frame.
    assert "phase" in names
    assert "tool_call" not in names
    assert "tool_result" not in names
    assert names.count("text_delta") == 2  # one per text_chunk
    assert "session_state" in names
    assert "resources" in names
    assert "message" in names
    assert names[-1] == "done"

    # Verify text_delta payload shape
    text_deltas = [json.loads(e["data"]) for e in received if e["event"] == "text_delta"]
    assert text_deltas == [{"delta": "draft "}, {"delta": "answer"}]

    # Verify the persisted message uses the SUMMARY, not the accumulated deltas
    msgs = await sessions.get_messages(session.id)
    assistant_msgs = [m for m in msgs if m.role == "assistant"]
    assert len(assistant_msgs) == 1
    assert assistant_msgs[0].content == "FINAL clean summary."

    # session_state event payload mirrors SessionState fields
    state_evt = json.loads(next(e["data"] for e in received if e["event"] == "session_state"))
    assert state_evt["stage_id"] == "s1"
    assert state_evt["is_final"] is True

    # resources event has download_url annotated using the DATAVIBE session_id
    # (not the platform run_id) so the browser stays inside our auth boundary.
    res_evt = json.loads(next(e["data"] for e in received if e["event"] == "resources"))
    assert res_evt["resources"][0]["download_url"] == f"/api/sessions/{session.id}/resources/r1"


async def test_run_streamer_falls_back_to_accumulated_text_when_no_summary():
    """If the platform never emits `summary`, we persist the joined text_chunks."""
    session = await sessions.create_session(
        user_id=_TEST_USER_ID,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    await sessions.update_session(session.id, platform_session_id="run-2")

    platform_events = [
        ("text_chunk", {"text": "raw "}),
        ("text_chunk", {"text": "fallback"}),
        ("done", {}),
    ]
    observed_langs: list[str] = []

    async def fake_stream_chat(run_id: str, feedback: str, lang: str = "zh"):
        observed_langs.append(lang)
        for evt in platform_events:
            yield {"event": evt[0], "data": evt[1]}

    queue = pubsub.subscribe(session.id)
    try:
        with patch.object(streaming, "stream_chat", fake_stream_chat):
            task = streaming.spawn_continued_turn(session.id, "run-2", "go")
            await _drain_subscriber(queue, until_event="done")
            assert await task is None
    finally:
        pubsub.unsubscribe(session.id, queue)

    msgs = await sessions.get_messages(session.id)
    assistants = [m for m in msgs if m.role == "assistant"]
    assert assistants[0].content == "raw fallback"
    assert observed_langs == ["zh"]


async def test_run_streamer_publishes_error_on_platform_error_event():
    """Platform error event should map to frontend `error` and stop the stream."""
    session = await sessions.create_session(
        user_id=_TEST_USER_ID,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    await sessions.update_session(session.id, platform_session_id="run-3")

    async def fake_stream_chat(run_id: str, feedback: str, lang: str = "zh"):
        yield {"event": "error", "data": {"code": "stream_failed", "message": "boom"}}
        yield {"event": "done", "data": {}}  # should not be reached

    queue = pubsub.subscribe(session.id)
    try:
        with patch.object(streaming, "stream_chat", fake_stream_chat):
            task = streaming.spawn_continued_turn(session.id, "run-3", "go")
            received = await _drain_subscriber(queue, until_event="error")
            assert await task is None
    finally:
        pubsub.unsubscribe(session.id, queue)

    assert received[-1]["event"] == "error"
    payload = json.loads(received[-1]["data"])
    assert payload["error"] == "boom"
    assert payload["code"] == "stream_failed"


async def test_run_streamer_publishes_error_on_streaming_disabled():
    """StreamingDisabledError surfaces as a clear `error` event."""
    session = await sessions.create_session(
        user_id=_TEST_USER_ID,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    await sessions.update_session(session.id, platform_session_id="run-4")

    async def fake_stream_chat(run_id: str, feedback: str, lang: str = "zh"):
        raise agent.StreamingDisabledError("disabled")
        yield  # pragma: no cover — make this an async gen

    queue = pubsub.subscribe(session.id)
    try:
        with patch.object(streaming, "stream_chat", fake_stream_chat):
            task = streaming.spawn_continued_turn(session.id, "run-4", "go")
            await asyncio.wait_for(task, timeout=2.0)
            # Drain whatever was broadcast
            evts = []
            while not queue.empty():
                evts.append(queue.get_nowait())
    finally:
        pubsub.unsubscribe(session.id, queue)

    assert any(e["event"] == "error" for e in evts)
    payload = json.loads(next(e["data"] for e in evts if e["event"] == "error"))
    assert payload["code"] == "stream_disabled"


async def test_run_streamer_recovers_via_poll_when_platform_stream_breaks():
    """Platform restart mid-turn: the SSE connection breaks, but the platform
    auto-resumes the turn. The producer must poll until done and deliver the
    persisted result (message + resources), NOT fail the turn to the user."""
    from src import agent
    from src.streaming import recovery

    session = await sessions.create_session(
        user_id=_TEST_USER_ID,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    await sessions.update_session(session.id, platform_session_id="run-recover")

    async def fake_stream_chat(run_id: str, feedback: str, lang: str = "zh"):
        yield {"event": "text_chunk", "data": {"text": "partial "}}
        raise httpx.ConnectError("platform restarting")

    calls = {"n": 0}

    async def fake_poll_run(run_id: str):
        calls["n"] += 1
        # First poll: still resuming (interrupted_resumable). Then done with
        # the platform's persisted clean summary + the final workflow state.
        if calls["n"] < 2:
            return {"status": "interrupted_resumable", "message": None}
        return {
            "status": "done",
            "message": "recovered final answer",
            "turn_seq": 3,
            "session_state": {
                "stage_id": "final",
                "stage_label": "Final",
                "gate_id": None,
                "gate_label": None,
                "status": "completed",
                "user_action_required": "none",
                "is_final": True,
            },
        }

    async def fake_get_run_resources(run_id: str):
        return {
            "resources": [
                {
                    "resource_id": "r9",
                    "filename": "out.md",
                    "media_type": "text/markdown",
                    "role": "primary",
                },
            ]
        }

    queue = pubsub.subscribe(session.id)
    try:
        with (
            patch.object(streaming, "stream_chat", fake_stream_chat),
            patch.object(agent, "poll_run", fake_poll_run),
            patch.object(agent, "get_run_resources", fake_get_run_resources),
            patch.object(recovery, "_RECOVERY_POLL_INTERVAL_S", 0.01),
        ):
            task = streaming.spawn_continued_turn(session.id, "run-recover", "go")
            received = await _drain_subscriber(queue, until_event="done")
            assert await task is None
    finally:
        pubsub.unsubscribe(session.id, queue)

    names = [e["event"] for e in received]
    assert "error" not in names  # recovered, not failed
    assert "message" in names
    assert names[-1] == "done"

    # Final message is the platform's persisted clean summary (survives restart).
    msgs = await sessions.get_messages(session.id)
    assistants = [m for m in msgs if m.role == "assistant"]
    assert len(assistants) == 1
    assert assistants[-1].content == "recovered final answer"

    # Resources delivered, annotated with our same-origin download URL.
    res = json.loads(next(e["data"] for e in received if e["event"] == "resources"))
    assert res["resources"][0]["download_url"] == f"/api/sessions/{session.id}/resources/r9"

    # Recovered workflow state was applied + persisted (so a later refresh and
    # the auto-continue decision both see the real final stage).
    refreshed = await sessions.get_session(session.id)
    assert refreshed.session_state is not None
    assert refreshed.session_state.is_final is True
    done_payload = json.loads(next(e["data"] for e in received if e["event"] == "done"))
    assert done_payload["auto_continue"] is False  # final → no auto-continue


async def test_run_streamer_errors_when_recovery_finds_terminal_error():
    """If the platform turn ended in error (not resumable), recovery polling
    sees ``error`` and the producer surfaces a normal error event."""
    from src import agent
    from src.streaming import recovery

    session = await sessions.create_session(
        user_id=_TEST_USER_ID,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    await sessions.update_session(session.id, platform_session_id="run-recover-err")

    async def fake_stream_chat(run_id: str, feedback: str, lang: str = "zh"):
        raise httpx.ConnectError("platform restarting")
        yield  # pragma: no cover — make this an async gen

    async def fake_poll_run(run_id: str):
        return {"status": "error", "message": None, "error": "interrupted_by_restart"}

    queue = pubsub.subscribe(session.id)
    try:
        with (
            patch.object(streaming, "stream_chat", fake_stream_chat),
            patch.object(agent, "poll_run", fake_poll_run),
            patch.object(recovery, "_RECOVERY_POLL_INTERVAL_S", 0.01),
        ):
            task = streaming.spawn_continued_turn(session.id, "run-recover-err", "go")
            received = await _drain_subscriber(queue, until_event="error")
            assert await task is None
    finally:
        pubsub.unsubscribe(session.id, queue)

    assert any(e["event"] == "error" for e in received)


async def test_run_streamer_recovers_on_idle_timeout():
    """A platform restart mid-turn stops the per-second heartbeats, so the
    stream goes IDLE (asyncio.TimeoutError) rather than raising a connect
    error. The producer must still recover (poll the auto-resumed turn),
    not broadcast stream_idle_timeout."""

    from src import agent
    from src.streaming import recovery

    session = await sessions.create_session(
        user_id=_TEST_USER_ID,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    await sessions.update_session(session.id, platform_session_id="run-idle")

    async def fake_stream_chat(run_id: str, feedback: str, lang: str = "zh"):
        yield {"event": "text_chunk", "data": {"text": "partial "}}
        raise TimeoutError()  # idle timeout (platform went away)

    async def fake_poll_run(run_id: str):
        return {"status": "done", "message": "recovered after idle", "turn_seq": 5}

    async def fake_get_run_resources(run_id: str):
        return {"resources": []}

    queue = pubsub.subscribe(session.id)
    try:
        with (
            patch.object(streaming, "stream_chat", fake_stream_chat),
            patch.object(agent, "poll_run", fake_poll_run),
            patch.object(agent, "get_run_resources", fake_get_run_resources),
            patch.object(recovery, "_RECOVERY_POLL_INTERVAL_S", 0.01),
        ):
            task = streaming.spawn_continued_turn(session.id, "run-idle", "go")
            received = await _drain_subscriber(queue, until_event="done")
            assert await task is None
    finally:
        pubsub.unsubscribe(session.id, queue)

    names = [e["event"] for e in received]
    assert "error" not in names
    assert "message" in names
    assert names[-1] == "done"
    msgs = await sessions.get_messages(session.id)
    assert [m.content for m in msgs if m.role == "assistant"] == ["recovered after idle"]


async def test_run_streamer_done_carries_auto_continue_false_at_gate():
    """`done` payload carries `auto_continue=false` when the workflow needs
    user input next (e.g. status=waiting_for_confirmation with a gate).
    Frontend uses the flag to decide whether to keep the SSE open or tear
    down its in-flight UI."""
    session = await sessions.create_session(
        user_id=_TEST_USER_ID,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    await sessions.update_session(session.id, platform_session_id="run-gate")

    platform_events = [
        ("text_chunk", {"text": "hi"}),
        (
            "state",
            {
                "stage_id": "s1",
                "stage_label": "Stage 1",
                "gate_id": "g1",
                "gate_label": "Gate 1",
                "status": "waiting_for_confirmation",
                "user_action_required": "confirm",
                "is_final": False,
            },
        ),
        ("done", {}),
    ]

    async def fake_stream_chat(run_id: str, feedback: str, lang: str = "zh"):
        for evt in platform_events:
            yield {"event": evt[0], "data": evt[1]}

    queue = pubsub.subscribe(session.id)
    try:
        with patch.object(streaming, "stream_chat", fake_stream_chat):
            task = streaming.spawn_continued_turn(session.id, "run-gate", "go")
            received = await _drain_subscriber(queue, until_event="done")
            assert await task is None
    finally:
        pubsub.unsubscribe(session.id, queue)

    done_evt = next(e for e in received if e["event"] == "done")
    payload = json.loads(done_evt["data"])
    assert payload["done"] is True
    assert payload["auto_continue"] is False
    # The turn streamed "hi" → a message was persisted → its id rides the done
    # frame so the client can detect a dropped ``message`` by id.
    assert isinstance(payload["final_message_id"], str)


async def test_run_streamer_done_omits_final_message_id_on_empty_prose_terminal():
    """A marker-only turn (no text_chunk → no persisted message) must NOT carry
    ``final_message_id`` on its done frame, so the client never trips reply
    recovery on a turn that legitimately produced no reply."""
    session = await sessions.create_session(
        user_id=_TEST_USER_ID,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    await sessions.update_session(session.id, platform_session_id="run-empty")

    platform_events = [
        (
            "state",
            {
                "stage_id": "s1",
                "stage_label": "Stage 1",
                "gate_id": "g1",
                "gate_label": "Gate 1",
                "status": "waiting_for_confirmation",
                "user_action_required": "confirm",
                "is_final": False,
            },
        ),
        ("done", {}),
    ]

    async def fake_stream_chat(run_id: str, feedback: str, lang: str = "zh"):
        for evt in platform_events:
            yield {"event": evt[0], "data": evt[1]}

    queue = pubsub.subscribe(session.id)
    try:
        with patch.object(streaming, "stream_chat", fake_stream_chat):
            task = streaming.spawn_continued_turn(session.id, "run-empty", "go")
            received = await _drain_subscriber(queue, until_event="done")
            assert await task is None
    finally:
        pubsub.unsubscribe(session.id, queue)

    payload = json.loads(next(e for e in received if e["event"] == "done")["data"])
    assert payload["auto_continue"] is False
    assert "final_message_id" not in payload


async def test_run_streamer_done_carries_auto_continue_true_mid_auto_stage():
    """When the platform ends a turn mid-auto-stage (status=in_progress, no
    gate, user_action=none), backend auto-spawns the next turn AND surfaces
    `auto_continue=true` on the `done` payload. Frontend keeps the SSE open
    so the spawned turn's events still reach it — pre-2026-05-20 it had to
    refresh to see the next stage."""
    session = await sessions.create_session(
        user_id=_TEST_USER_ID,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    await sessions.update_session(session.id, platform_session_id="run-auto")

    # First fake turn: ends mid-auto-stage. Second fake turn: gate (so we
    # don't recurse forever in the test).
    turn1 = [
        ("text_chunk", {"text": "stage 4 work"}),
        (
            "state",
            {
                "stage_id": "s4",
                "stage_label": "Stage 4",
                "gate_id": None,
                "gate_label": None,
                "status": "in_progress",
                "user_action_required": "none",
                "is_final": False,
            },
        ),
        ("done", {}),
    ]
    turn2 = [
        ("text_chunk", {"text": "stage 5 work"}),
        (
            "state",
            {
                "stage_id": "s5",
                "stage_label": "Stage 5",
                "gate_id": "g5",
                "gate_label": "Gate 5",
                "status": "waiting_for_confirmation",
                "user_action_required": "confirm",
                "is_final": False,
            },
        ),
        ("done", {}),
    ]

    call_idx = {"n": 0}

    async def fake_stream_chat(run_id: str, feedback: str, lang: str = "zh"):
        events = turn1 if call_idx["n"] == 0 else turn2
        call_idx["n"] += 1
        for evt in events:
            yield {"event": evt[0], "data": evt[1]}

    queue = pubsub.subscribe(session.id)
    try:
        with patch.object(streaming, "stream_chat", fake_stream_chat):
            # spawn_continued_turn returns the first turn's Task; the
            # auto-continue spawn inside its ``finally`` registers a NEW
            # producer task, which cancels the first task as part of the
            # register-replace contract (see pubsub.register_producer).
            # That's expected for the running app; for the test we just
            # don't ``await`` the returned task (it'll be cancelled mid-
            # finally).
            streaming.spawn_continued_turn(session.id, "run-auto", "go")
            # Drain to the SECOND `done` — the first carries auto_continue=true,
            # the second (from auto-spawned turn) carries auto_continue=false.
            received: list[dict] = []
            deadline = asyncio.get_event_loop().time() + 2.0
            done_count = 0
            while done_count < 2:
                remaining = deadline - asyncio.get_event_loop().time()
                if remaining <= 0:
                    raise AssertionError(f"Timed out waiting for second done; got {received!r}")
                evt = await asyncio.wait_for(queue.get(), timeout=remaining)
                received.append(evt)
                if evt.get("event") == "done":
                    done_count += 1
    finally:
        pubsub.unsubscribe(session.id, queue)

    done_payloads = [json.loads(e["data"]) for e in received if e["event"] == "done"]
    # Both turns streamed text → both carry a final_message_id (dynamic id);
    # assert the stable flags and that the id rides each frame.
    assert [(p["done"], p["auto_continue"]) for p in done_payloads] == [
        (True, True),
        (True, False),
    ]
    assert all(isinstance(p["final_message_id"], str) for p in done_payloads)
    # The auto-spawned turn must have actually invoked stream_chat twice.
    assert call_idx["n"] == 2
    # Both turns persisted text deltas on the frontend wire.
    text_deltas = [json.loads(e["data"])["delta"] for e in received if e["event"] == "text_delta"]
    assert text_deltas == ["stage 4 work", "stage 5 work"]


async def test_auto_continued_turn_inherits_started_at_ms():
    """An auto-continued turn must REUSE the chain's first ``started_at_ms``,
    not re-stamp it. Otherwise ``turn_resume``'s ``elapsed_ms`` (computed as
    ``now - inflight.started_at_ms``) would reflect only the current
    auto-stage, so a frontend refresh landing just after an auto-stage
    boundary snaps the "已思考 Ns" counter back to ~0 — while live mode keeps
    the cumulative clock. Regression for that mismatch (geo 2026-06-09)."""
    session = await sessions.create_session(
        user_id=_TEST_USER_ID,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    await sessions.update_session(session.id, platform_session_id="run-inherit")

    # turn1 ends mid-auto-stage (→ auto-continue); turn2 hits a gate (→ stop).
    turn1 = [
        ("text_chunk", {"text": "s4"}),
        (
            "state",
            {
                "stage_id": "s4",
                "stage_label": "Stage 4",
                "gate_id": None,
                "gate_label": None,
                "status": "in_progress",
                "user_action_required": "none",
                "is_final": False,
            },
        ),
        ("done", {}),
    ]
    turn2 = [
        ("text_chunk", {"text": "s5"}),
        (
            "state",
            {
                "stage_id": "s5",
                "stage_label": "Stage 5",
                "gate_id": "g5",
                "gate_label": "Gate 5",
                "status": "waiting_for_confirmation",
                "user_action_required": "confirm",
                "is_final": False,
            },
        ),
        ("done", {}),
    ]

    call_idx = {"n": 0}

    async def fake_stream_chat(run_id: str, feedback: str, lang: str = "zh"):
        events = turn1 if call_idx["n"] == 0 else turn2
        call_idx["n"] += 1
        for evt in events:
            yield {"event": evt[0], "data": evt[1]}

    # Record every _TurnState the producer layer constructs so we can compare
    # the first turn's epoch against the auto-spawned one.
    created: list = []
    real_turnstate = streaming.producers._TurnState

    def recording_turnstate(*a, **kw):
        inst = real_turnstate(*a, **kw)
        created.append(inst)
        return inst

    queue = pubsub.subscribe(session.id)
    try:
        with (
            patch.object(streaming, "stream_chat", fake_stream_chat),
            patch.object(streaming.producers, "_TurnState", recording_turnstate),
        ):
            streaming.spawn_continued_turn(session.id, "run-inherit", "go")
            deadline = asyncio.get_event_loop().time() + 2.0
            done_count = 0
            while done_count < 2:
                remaining = deadline - asyncio.get_event_loop().time()
                if remaining <= 0:
                    raise AssertionError("Timed out waiting for second done")
                evt = await asyncio.wait_for(queue.get(), timeout=remaining)
                if evt.get("event") == "done":
                    done_count += 1
    finally:
        pubsub.unsubscribe(session.id, queue)

    assert call_idx["n"] == 2
    assert len(created) == 2, f"expected 2 turns, got {len(created)}"
    assert created[1].started_at_ms == created[0].started_at_ms


# ---------------------------------------------------------------------------
# terminal_reason forwarding
#
# Platform v0.x+ emits ``done.data.terminal_reason`` (workflow_complete /
# awaiting_gate / awaiting_user / auto_continuing / invalid_marker /
# ambiguous). Translator captures it on the ``_TurnState`` and producer
# rides it onto the frontend ``done`` broadcast so the SPA can branch
# UI directly. Field omitted when the platform doesn't send it — keeps
# old shape for backward-compat.
# ---------------------------------------------------------------------------


async def test_run_streamer_done_forwards_terminal_reason_when_platform_sends_it():
    """When platform's ``done`` frame carries ``terminal_reason``, the
    backend's ``done`` broadcast includes it alongside ``auto_continue``.
    Tests against the awaiting_gate shape (status=waiting_for_confirmation
    + gate_id) — see the platform's ``_classify_terminal_reason``."""
    session = await sessions.create_session(
        user_id=_TEST_USER_ID,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    await sessions.update_session(session.id, platform_session_id="run-tr-gate")

    platform_events = [
        (
            "state",
            {
                "stage_id": "final_report",
                "stage_label": "Final Report",
                "gate_id": "gate_report",
                "gate_label": "Report Gate",
                "status": "waiting_for_confirmation",
                "user_action_required": "confirm",
                "is_final": False,
            },
        ),
        ("done", {"terminal_reason": "awaiting_gate"}),
    ]

    async def fake_stream_chat(run_id: str, feedback: str, lang: str = "zh"):
        for evt in platform_events:
            yield {"event": evt[0], "data": evt[1]}

    queue = pubsub.subscribe(session.id)
    try:
        with patch.object(streaming, "stream_chat", fake_stream_chat):
            task = streaming.spawn_continued_turn(session.id, "run-tr-gate", "go")
            received = await _drain_subscriber(queue, until_event="done")
            assert await task is None
    finally:
        pubsub.unsubscribe(session.id, queue)

    done_evt = next(e for e in received if e["event"] == "done")
    payload = json.loads(done_evt["data"])
    assert payload == {
        "done": True,
        "auto_continue": False,
        "terminal_reason": "awaiting_gate",
    }


async def test_run_streamer_done_omits_terminal_reason_when_platform_does_not_send_it():
    """Legacy platform versions don't emit the field — backend must keep
    the old shape so old frontend clients that key off ``Object.keys`` or
    similar don't break."""
    session = await sessions.create_session(
        user_id=_TEST_USER_ID,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    await sessions.update_session(session.id, platform_session_id="run-tr-legacy")

    platform_events = [
        (
            "state",
            {
                "stage_id": "s1",
                "stage_label": "S1",
                "gate_id": "g1",
                "gate_label": "G1",
                "status": "waiting_for_confirmation",
                "user_action_required": "confirm",
                "is_final": False,
            },
        ),
        ("done", {}),  # No terminal_reason — legacy platform.
    ]

    async def fake_stream_chat(run_id: str, feedback: str, lang: str = "zh"):
        for evt in platform_events:
            yield {"event": evt[0], "data": evt[1]}

    queue = pubsub.subscribe(session.id)
    try:
        with patch.object(streaming, "stream_chat", fake_stream_chat):
            task = streaming.spawn_continued_turn(session.id, "run-tr-legacy", "go")
            received = await _drain_subscriber(queue, until_event="done")
            assert await task is None
    finally:
        pubsub.unsubscribe(session.id, queue)

    done_evt = next(e for e in received if e["event"] == "done")
    payload = json.loads(done_evt["data"])
    # Field absent — old shape preserved.
    assert "terminal_reason" not in payload
    assert payload == {"done": True, "auto_continue": False}


@pytest.mark.parametrize(
    "reason,expected_auto",
    [
        ("workflow_complete", False),
        ("awaiting_gate", False),
        ("awaiting_user", False),
        ("auto_continuing", True),
        ("invalid_marker", False),
        ("ambiguous", False),
    ],
)
async def test_run_streamer_done_terminal_reason_all_categories(reason, expected_auto):
    """Every terminal_reason platform can emit makes it onto the wire
    unchanged. ``auto_continue`` independently reflects backend's local
    decision — they're correlated but separate fields, so we pin both
    together as the contract frontend will see."""
    session = await sessions.create_session(
        user_id=_TEST_USER_ID,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    await sessions.update_session(session.id, platform_session_id=f"run-tr-{reason}")

    # Synthesize a state event matching the terminal_reason so
    # ``_should_auto_continue`` lands on ``expected_auto``. The platform
    # always emits ``state`` before ``done`` for non-malformed turns;
    # invalid_marker / ambiguous have no state event and produce
    # ``auto_continue=False``.
    state_event = None
    if reason == "workflow_complete":
        state_event = {
            "stage_id": "final",
            "stage_label": "F",
            "gate_id": None,
            "gate_label": None,
            "status": "completed",
            "user_action_required": "none",
            "is_final": True,
        }
    elif reason == "awaiting_gate":
        state_event = {
            "stage_id": "s",
            "stage_label": "S",
            "gate_id": "g",
            "gate_label": "G",
            "status": "waiting_for_confirmation",
            "user_action_required": "confirm",
            "is_final": False,
        }
    elif reason == "awaiting_user":
        state_event = {
            "stage_id": "s",
            "stage_label": "S",
            "gate_id": None,
            "gate_label": None,
            "status": "waiting_for_input",
            "user_action_required": "provide_info",
            "is_final": False,
        }
    elif reason == "auto_continuing":
        state_event = {
            "stage_id": "s",
            "stage_label": "S",
            "gate_id": None,
            "gate_label": None,
            "status": "in_progress",
            "user_action_required": "none",
            "is_final": False,
        }
    # invalid_marker / ambiguous: no state event.

    platform_events: list[tuple[str, dict]] = []
    if state_event is not None:
        platform_events.append(("state", state_event))
    platform_events.append(("done", {"terminal_reason": reason}))

    async def fake_stream_chat(run_id: str, feedback: str, lang: str = "zh"):
        for evt in platform_events:
            yield {"event": evt[0], "data": evt[1]}

    queue = pubsub.subscribe(session.id)
    try:
        with patch.object(streaming, "stream_chat", fake_stream_chat):
            # auto_continuing path auto-spawns another producer; we don't
            # await the returned task to avoid coupling the test to the
            # second turn. The first ``done`` arrives synchronously.
            streaming.spawn_continued_turn(
                session.id,
                f"run-tr-{reason}",
                "go",
            )
            # Only drain to the FIRST done; auto-continuing reason spawns a
            # second producer whose own ``done`` we don't care about here.
            received: list[dict] = []
            deadline = asyncio.get_event_loop().time() + 2.0
            while True:
                remaining = deadline - asyncio.get_event_loop().time()
                if remaining <= 0:
                    raise AssertionError(f"Timed out waiting for done; got {received!r}")
                evt = await asyncio.wait_for(queue.get(), timeout=remaining)
                received.append(evt)
                if evt.get("event") == "done":
                    break
    finally:
        pubsub.unsubscribe(session.id, queue)

    done_payloads = [json.loads(e["data"]) for e in received if e["event"] == "done"]
    assert done_payloads[0] == {
        "done": True,
        "auto_continue": expected_auto,
        "terminal_reason": reason,
    }


# ---------------------------------------------------------------------------
# /api/sessions/{id}/thinking — forwards thinking_chunk → thinking_delta
# ---------------------------------------------------------------------------


async def test_thinking_endpoint_replays_buffer_and_forwards_live():
    """Buffered chunks from ``_consume_thinking`` should land first, then
    any live events broadcast to the pubsub topic during the subscription
    are forwarded too. Pinned 2026-05-11 — covers the refresh-mid-turn
    case where the sidecar reconnects and needs to recover reasoning
    that was streamed before its subscription."""
    session = await sessions.create_session(
        user_id=_TEST_USER_ID,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )

    # Stand up an in-flight turn state with pre-buffered reasoning.
    # ``_register_inflight`` is the bare API the producers use; here we
    # call it directly to skip spinning up the platform consumer task.
    state = streaming._TurnState()
    state.thinking_buffer.extend(["musing... ", "more"])
    state.thinking_chars = sum(len(c) for c in state.thinking_buffer)
    streaming._register_inflight(session.id, state)

    topic = streaming.thinking_topic(session.id)

    # Background task: 50 ms after the SSE opens, broadcast a live
    # thinking_delta and a done so the subscriber's loop exits cleanly.
    async def emit_live():
        await asyncio.sleep(0.05)
        pubsub.broadcast(
            topic,
            pubsub.sse_event(
                "thinking_delta",
                {"delta": "live-after-replay"},
            ),
        )
        await asyncio.sleep(0.01)
        pubsub.broadcast(topic, pubsub.sse_event("done", {}))

    try:
        live_task = asyncio.create_task(emit_live())
        transport = ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            async with client.stream(
                "GET",
                f"/api/sessions/{session.id}/thinking",
            ) as resp:
                assert resp.status_code == 200
                body = ""
                async for chunk in resp.aiter_text():
                    body += chunk
        assert await live_task is None
    finally:
        streaming._unregister_inflight(session.id, state)

    # The buffered chunks are coalesced into a single ``thinking_full`` so
    # the frontend REPLACES (instead of appending each chunk on every SSE
    # reconnect — which would duplicate text when React state survives).
    assert "event: thinking_full" in body
    assert '"text": "musing... more"' in body
    assert '"delta": "live-after-replay"' in body
    assert "event: done" in body
    # Order matters — replay precedes live events.
    full_idx = body.index("event: thinking_full")
    live_idx = body.index('"delta": "live-after-replay"')
    assert full_idx < live_idx


async def test_thinking_endpoint_returns_done_when_no_inflight():
    """No active turn → 200 SSE with an immediate ``done`` event (was 404).

    Returning 404 here lit up devtools red on every page refresh / sidecar
    auto-mount even though the session exists and the request is fine — there
    was just nothing to stream. The new behavior keeps the same semantics
    (frontend dispatcher treats ``done`` as sidecar terminal) without the
    misleading error code.

    Cross-user / nonexistent session still 404s elsewhere — that's a real
    authorization error, see ``test_thinking_stream_404_for_cross_user``.

    Test takes ~1s because of the in-flight grace-poll window before
    fallthrough to the empty-stream branch."""
    session = await sessions.create_session(
        user_id=_TEST_USER_ID,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    transport = ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async with client.stream(
            "GET",
            f"/api/sessions/{session.id}/thinking",
            timeout=5.0,
        ) as resp:
            assert resp.status_code == 200
            body = ""
            async for chunk in resp.aiter_text():
                body += chunk
    assert "event: done" in body


# ---------------------------------------------------------------------------
# agent.start_stream — first-turn streaming counterpart of start_run
# ---------------------------------------------------------------------------


async def test_start_stream_parses_session_id_first():
    """start_stream should yield the platform-allocated session_id frame first."""
    events = [
        ("session_id", {"session_id": "platform-sess-42"}),
        ("turn_start", {"turn_id": "t1"}),
        ("text_chunk", {"text": "hello"}),
        ("done", {}),
    ]
    transport = _mock_stream_transport(events)

    real_client = httpx.AsyncClient

    def fake_client(*args, **kwargs):
        kwargs["transport"] = transport
        return real_client(*args, **kwargs)

    with patch.object(agent.httpx, "AsyncClient", fake_client):
        out = []
        async for frame in agent.start_stream("datavibe", "topic", "datavibe"):
            out.append(frame)

    assert out[0]["event"] == "session_id"
    assert out[0]["data"] == {"session_id": "platform-sess-42"}
    assert [f["event"] for f in out] == ["session_id", "turn_start", "text_chunk", "done"]


async def test_start_stream_handles_404_as_disabled():
    """Platform 404 on /start/stream → StreamingDisabledError, same as /chat/stream."""
    transport = _mock_stream_transport([], status=404)

    real_client = httpx.AsyncClient

    def fake_client(*args, **kwargs):
        kwargs["transport"] = transport
        return real_client(*args, **kwargs)

    with patch.object(agent.httpx, "AsyncClient", fake_client):
        with pytest.raises(agent.StreamingDisabledError):
            async for _ in agent.start_stream("datavibe", "topic", "datavibe"):
                pass


# ---------------------------------------------------------------------------
# _run_skill_streamer — first-turn producer
# ---------------------------------------------------------------------------


async def test_run_skill_streamer_persists_run_id_after_first_event():
    """The session_id frame must be persisted as run_id before later frames."""
    session = await sessions.create_session(
        user_id=_TEST_USER_ID,
        topic="topic",
        project_name="datavibe",
        skill_name="datavibe",
    )
    # Pre-condition: brand new session has no run_id
    assert (await sessions.get_session(session.id)).platform_session_id is None

    platform_events = [
        ("session_id", {"session_id": "platform-allocated-99"}),
        ("phase", {"phase": "thinking"}),
        ("text_chunk", {"text": "hi"}),
        ("summary", {"summary": "FINAL"}),
        ("done", {}),
    ]

    async def fake_start_stream(skill_name, topic, project_name, lang="zh"):
        for evt in platform_events:
            yield {"event": evt[0], "data": evt[1]}

    queue = pubsub.subscribe(session.id)
    try:
        with patch.object(streaming, "start_stream", fake_start_stream):
            task = streaming.spawn_first_turn(
                session_id=session.id,
                skill_name="datavibe",
                topic="topic",
                project_name="datavibe",
            )
            await _drain_subscriber(queue, until_event="done")
            assert await task is None
    finally:
        pubsub.unsubscribe(session.id, queue)

    # run_id captured + persisted
    refreshed = await sessions.get_session(session.id)
    assert refreshed.platform_session_id == "platform-allocated-99"


async def test_run_skill_streamer_translates_events_per_contract():
    """First-turn streamer must use the same event translation as _run_streamer."""
    session = await sessions.create_session(
        user_id=_TEST_USER_ID,
        topic="topic",
        project_name="datavibe",
        skill_name="datavibe",
    )

    platform_events = [
        ("session_id", {"session_id": "platform-7"}),
        ("phase", {"phase": "thinking"}),
        ("tool_use", {"name": "Read", "input_preview": "foo"}),
        ("tool_result", {"name": "Read", "len": 5, "is_error": False}),
        ("text_chunk", {"text": "draft "}),
        ("text_chunk", {"text": "answer"}),
        (
            "state",
            {
                "stage_id": "s1",
                "stage_label": "Stage 1",
                "gate_id": "g1",
                "gate_label": "Gate 1",
                "status": "completed",
                "user_action_required": "none",
                "is_final": False,
            },
        ),
        (
            "warnings",
            {
                "warnings": [],
                "resources": [
                    {
                        "resource_id": "r1",
                        "filename": "out.md",
                        "media_type": "text/markdown",
                        "role": "primary",
                    },
                ],
            },
        ),
        ("summary", {"summary": "FINAL clean."}),
        ("done", {}),
    ]

    async def fake_start_stream(skill_name, topic, project_name, lang="zh"):
        for evt in platform_events:
            yield {"event": evt[0], "data": evt[1]}

    queue = pubsub.subscribe(session.id)
    try:
        with patch.object(streaming, "start_stream", fake_start_stream):
            task = streaming.spawn_first_turn(
                session_id=session.id,
                skill_name="datavibe",
                topic="topic",
                project_name="datavibe",
            )
            received = await _drain_subscriber(queue, until_event="done")
            assert await task is None
    finally:
        pubsub.unsubscribe(session.id, queue)

    names = [e["event"] for e in received]
    # G5: the run_id event used to be broadcast first as a back-channel
    # for the platform id; dropped because the frontend never read it.
    # The first wire event is now whatever the platform first emits
    # (typically a phase/heartbeat/state event).
    assert "run_id" not in names

    # Same contract translations as _run_streamer
    # tool_use / tool_result are intentionally hidden — see _translate_platform_frame.
    assert "phase" in names
    assert "tool_call" not in names
    assert "tool_result" not in names
    assert names.count("text_delta") == 2
    assert "session_state" in names
    assert "resources" in names
    assert "message" in names
    assert names[-1] == "done"

    # text_delta payload shape
    text_deltas = [json.loads(e["data"]) for e in received if e["event"] == "text_delta"]
    assert text_deltas == [{"delta": "draft "}, {"delta": "answer"}]

    # Final assistant message uses the clean summary
    msgs = await sessions.get_messages(session.id)
    assistant_msgs = [m for m in msgs if m.role == "assistant"]
    assert len(assistant_msgs) == 1
    assert assistant_msgs[0].content == "FINAL clean."

    # resources have download_url annotated using the DATAVIBE session_id
    # (the platform-run_id captured from the first frame is held internally
    # for fetches; the browser only sees our same-origin path).
    res_evt = json.loads(next(e["data"] for e in received if e["event"] == "resources"))
    assert res_evt["resources"][0]["download_url"] == f"/api/sessions/{session.id}/resources/r1"


async def test_run_skill_streamer_recovers_when_break_after_run_id_bound():
    """First-turn stream breaks AFTER the session_id frame (so run_id is bound
    and the platform can auto-resume the first turn). The producer must recover
    via poll, not fail the turn — mirrors the continued-turn recovery."""

    from src import agent
    from src.streaming import recovery

    session = await sessions.create_session(
        user_id=_TEST_USER_ID,
        topic="topic",
        project_name="datavibe",
        skill_name="datavibe",
    )

    async def fake_start_stream(skill_name, topic, project_name, lang="zh"):
        yield {"event": "session_id", "data": {"session_id": "first-recover"}}
        yield {"event": "text_chunk", "data": {"text": "partial "}}
        raise TimeoutError()  # platform went away mid-first-turn

    async def fake_poll_run(run_id: str):
        return {"status": "done", "message": "recovered first turn", "turn_seq": 1}

    async def fake_get_run_resources(run_id: str):
        return {"resources": []}

    queue = pubsub.subscribe(session.id)
    try:
        with (
            patch.object(streaming, "start_stream", fake_start_stream),
            patch.object(agent, "poll_run", fake_poll_run),
            patch.object(agent, "get_run_resources", fake_get_run_resources),
            patch.object(recovery, "_RECOVERY_POLL_INTERVAL_S", 0.01),
        ):
            task = streaming.spawn_first_turn(
                session_id=session.id,
                skill_name="datavibe",
                topic="topic",
                project_name="datavibe",
            )
            received = await _drain_subscriber(queue, until_event="done")
            assert await task is None
    finally:
        pubsub.unsubscribe(session.id, queue)

    names = [e["event"] for e in received]
    assert "error" not in names  # recovered, not failed
    assert "message" in names
    assert names[-1] == "done"
    msgs = await sessions.get_messages(session.id)
    assert [m.content for m in msgs if m.role == "assistant"] == ["recovered first turn"]


async def test_run_skill_streamer_errors_when_break_before_run_id_bound():
    """First-turn stream breaks BEFORE the session_id frame: no run_id, so the
    platform has nothing to resume (first turn never bound sdk_session_id).
    The producer must fail to the frontend, not hang polling a None run_id."""

    from src import agent
    from src.streaming import recovery

    session = await sessions.create_session(
        user_id=_TEST_USER_ID,
        topic="topic",
        project_name="datavibe",
        skill_name="datavibe",
    )

    async def fake_start_stream(skill_name, topic, project_name, lang="zh"):
        raise TimeoutError()  # died before emitting session_id
        yield  # pragma: no cover — makes this an async generator

    poll_called = False

    async def fake_poll_run(run_id: str):
        nonlocal poll_called
        poll_called = True
        return {"status": "done", "message": "should-not-be-used"}

    queue = pubsub.subscribe(session.id)
    try:
        with (
            patch.object(streaming, "start_stream", fake_start_stream),
            patch.object(agent, "poll_run", fake_poll_run),
            patch.object(recovery, "_RECOVERY_POLL_INTERVAL_S", 0.01),
        ):
            task = streaming.spawn_first_turn(
                session_id=session.id,
                skill_name="datavibe",
                topic="topic",
                project_name="datavibe",
            )
            received = await _drain_subscriber(queue, until_event="done")
            assert await task is None
    finally:
        pubsub.unsubscribe(session.id, queue)

    names = [e["event"] for e in received]
    assert "error" in names  # no run_id → no recovery → fail
    assert poll_called is False  # must not poll a None run_id


async def test_run_skill_streamer_publishes_error_on_streaming_disabled():
    """If platform /start/stream returns 404, surface a clean error event."""
    session = await sessions.create_session(
        user_id=_TEST_USER_ID,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )

    async def fake_start_stream(skill_name, topic, project_name, lang="zh"):
        raise agent.StreamingDisabledError("disabled")
        yield  # pragma: no cover — make this an async gen

    queue = pubsub.subscribe(session.id)
    try:
        with patch.object(streaming, "start_stream", fake_start_stream):
            task = streaming.spawn_first_turn(
                session_id=session.id,
                skill_name="datavibe",
                topic="t",
                project_name="datavibe",
            )
            await asyncio.wait_for(task, timeout=2.0)
            evts = []
            while not queue.empty():
                evts.append(queue.get_nowait())
    finally:
        pubsub.unsubscribe(session.id, queue)

    assert any(e["event"] == "error" for e in evts)
    payload = json.loads(next(e["data"] for e in evts if e["event"] == "error"))
    assert payload["code"] == "stream_disabled"


# ---------------------------------------------------------------------------
# _translate_platform_frame — shared helper, exercised in isolation
# ---------------------------------------------------------------------------


async def test_translate_platform_frame_text_chunk_emits_text_delta():
    session = await sessions.create_session(
        user_id=_TEST_USER_ID,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    state = streaming._TurnState()
    queue = pubsub.subscribe(session.id)
    try:
        result = await streaming.translate_platform_frame(
            {"event": "text_chunk", "data": {"text": "hello"}},
            session.id,
            "run-x",
            state,
        )
    finally:
        pubsub.unsubscribe(session.id, queue)
    assert result is None
    assert state.accumulated_text == ["hello"]
    evt = queue.get_nowait()
    assert evt["event"] == "text_delta"
    assert json.loads(evt["data"]) == {"delta": "hello"}


async def test_translate_platform_frame_done_persists_summary_and_returns_done():
    session = await sessions.create_session(
        user_id=_TEST_USER_ID,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    state = streaming._TurnState()
    state.summary_text = "the summary"
    queue = pubsub.subscribe(session.id)
    try:
        result = await streaming.translate_platform_frame(
            {"event": "done", "data": {}},
            session.id,
            "run-x",
            state,
        )
    finally:
        pubsub.unsubscribe(session.id, queue)
    assert result == "done"
    msgs = await sessions.get_messages(session.id)
    assert [m.content for m in msgs if m.role == "assistant"] == ["the summary"]


async def test_translate_platform_frame_error_emits_error_and_returns_done():
    session = await sessions.create_session(
        user_id=_TEST_USER_ID,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    state = streaming._TurnState()
    queue = pubsub.subscribe(session.id)
    try:
        result = await streaming.translate_platform_frame(
            {"event": "error", "data": {"code": "boom", "message": "kaboom"}},
            session.id,
            "run-x",
            state,
        )
    finally:
        pubsub.unsubscribe(session.id, queue)
    assert result == "done"
    evt = queue.get_nowait()
    assert evt["event"] == "error"
    payload = json.loads(evt["data"])
    assert payload == {"error": "kaboom", "code": "boom"}


async def test_translate_platform_frame_heartbeat_forwarded_unchanged():
    """Platform heartbeat must be forwarded as a backend `heartbeat` event
    with elapsed_ms / phase / label preserved so the frontend can rotate
    placeholder text in the in-flight bubble."""
    session = await sessions.create_session(
        user_id=_TEST_USER_ID,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    state = streaming._TurnState()
    queue = pubsub.subscribe(session.id)
    try:
        result = await streaming.translate_platform_frame(
            {
                "event": "heartbeat",
                "data": {
                    "elapsed_ms": 1234,
                    "phase": "thinking",
                    "label": "正在沉思",
                },
            },
            session.id,
            "run-x",
            state,
        )
    finally:
        pubsub.unsubscribe(session.id, queue)
    assert result is None
    evt = queue.get_nowait()
    assert evt["event"] == "heartbeat"
    payload = json.loads(evt["data"])
    assert payload == {"elapsed_ms": 1234, "phase": "thinking", "label": "正在沉思"}


# ---------------------------------------------------------------------------
# tool_progress / tool_progress_done — whitelisted forwarding
# ---------------------------------------------------------------------------
#
# Pinned 2026-05-10 — the Stage 4+ "5-minute generic 调用工具 placeholder"
# UX issue. Platform emits a sanitized live-status event for whitelisted
# long-running tools; backend forwards it iff the kind is on the allowlist
# AND the payload shape checks out (defensive against platform regressions).


async def test_translate_platform_frame_tool_progress_kb_query_forwarded():
    session = await sessions.create_session(
        user_id=_TEST_USER_ID,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    state = streaming._TurnState()
    queue = pubsub.subscribe(session.id)
    try:
        result = await streaming.translate_platform_frame(
            {
                "event": "tool_progress",
                "data": {
                    "kind": "kb_query",
                    "tool_use_id": "kb-1",
                    "label": "知识库查询：海淀学区抗跌的真实证据",
                },
            },
            session.id,
            "run-x",
            state,
        )
    finally:
        pubsub.unsubscribe(session.id, queue)
    assert result is None
    evt = queue.get_nowait()
    assert evt["event"] == "tool_progress"
    payload = json.loads(evt["data"])
    assert payload["kind"] == "kb_query"
    assert payload["tool_use_id"] == "kb-1"
    assert "海淀学区" in payload["label"]
    # Wire contract: live tool_progress carries ``elapsed_ms=0`` (just
    # started in backend wall-clock space). The SPA anchors via
    # ``Date.now() - elapsed_ms`` so the timer is clock-skew-immune.
    # No absolute ``started_at`` field on the wire — see translator.py.
    assert payload["elapsed_ms"] == 0
    assert "started_at" not in payload
    # The in-memory row caches the backend's wall-clock anchor so the
    # api/stream.py refresh-replay path can compute a fresh elapsed_ms.
    assert isinstance(state.active_tool_rows["kb-1"]["started_at_ms"], int)


async def test_translate_platform_frame_tool_progress_done_forwarded():
    session = await sessions.create_session(
        user_id=_TEST_USER_ID,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    state = streaming._TurnState()
    queue = pubsub.subscribe(session.id)
    try:
        await streaming.translate_platform_frame(
            {
                "event": "tool_progress_done",
                "data": {
                    "tool_use_id": "kb-1",
                    "ok": False,
                },
            },
            session.id,
            "run-x",
            state,
        )
    finally:
        pubsub.unsubscribe(session.id, queue)
    evt = queue.get_nowait()
    assert evt["event"] == "tool_progress_done"
    payload = json.loads(evt["data"])
    assert payload == {"tool_use_id": "kb-1", "ok": False}


async def test_translate_platform_frame_tool_progress_unknown_kind_dropped():
    """Defense-in-depth: a platform regression that emits ``kind=secret_dump``
    must be rejected at the backend, not blindly forwarded to the SPA."""
    session = await sessions.create_session(
        user_id=_TEST_USER_ID,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    state = streaming._TurnState()
    queue = pubsub.subscribe(session.id)
    try:
        await streaming.translate_platform_frame(
            {
                "event": "tool_progress",
                "data": {
                    "kind": "secret_dump",
                    "tool_use_id": "x",
                    "label": "/Users/.../private",
                },
            },
            session.id,
            "run-x",
            state,
        )
    finally:
        pubsub.unsubscribe(session.id, queue)
    assert queue.empty()


async def test_translate_platform_frame_tool_progress_bad_shape_dropped():
    """Missing tool_use_id (or wrong type) → drop the event quietly."""
    session = await sessions.create_session(
        user_id=_TEST_USER_ID,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    state = streaming._TurnState()
    queue = pubsub.subscribe(session.id)
    try:
        await streaming.translate_platform_frame(
            {
                "event": "tool_progress",
                "data": {
                    "kind": "kb_query",
                    "label": "x",  # missing tool_use_id
                },
            },
            session.id,
            "run-x",
            state,
        )
    finally:
        pubsub.unsubscribe(session.id, queue)
    assert queue.empty()


async def test_thinking_endpoint_emits_error_on_pubsub_error():
    """An ``error`` event broadcast to the thinking pubsub topic (e.g.
    ``_consume_thinking`` caught a platform 5xx) must close the
    subscriber stream with the error event intact."""
    session = await sessions.create_session(
        user_id=_TEST_USER_ID,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    state = streaming._TurnState()
    streaming._register_inflight(session.id, state)
    topic = streaming.thinking_topic(session.id)

    async def emit_error():
        await asyncio.sleep(0.05)
        pubsub.broadcast(
            topic,
            pubsub.sse_event(
                "error",
                {
                    "error": "halted",
                    "code": "interrupted",
                },
            ),
        )

    try:
        err_task = asyncio.create_task(emit_error())
        transport = ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            async with client.stream(
                "GET",
                f"/api/sessions/{session.id}/thinking",
            ) as resp:
                body = ""
                async for chunk in resp.aiter_text():
                    body += chunk
        assert await err_task is None
    finally:
        streaming._unregister_inflight(session.id, state)

    assert "event: error" in body
    assert '"error": "halted"' in body
    assert '"code": "interrupted"' in body


# ---------------------------------------------------------------------------
# turn_resume — SSE snapshot for mid-turn refresh
# ---------------------------------------------------------------------------
#
# Pinned 2026-05-11. A page refresh that lands while the producer is
# still running used to lose all visible progress: the SSE re-subscribe
# only replayed ``session_state`` from DB, never the accumulated text /
# turn timestamp held in the producer's in-memory ``_TurnState``. The
# fix exposes ``streaming.get_inflight()`` and ``api/stream`` emits a
# ``turn_resume`` event right after the ``session_state`` replay.


async def test_get_inflight_returns_none_when_no_producer_active():
    """No producer running for a session → get_inflight returns None.
    Drives the api/stream branch that *skips* turn_resume emission."""
    assert streaming.get_inflight("nonexistent-session-id") is None


async def test_inflight_registry_lifecycle_pairs_register_unregister():
    """A _TurnState registers itself for the session_id at producer start
    and clears the slot on producer end. Simulate the lifecycle directly
    via the internal helpers — the run_streamer integration is exercised
    by other tests."""
    sid = "test-inflight-lifecycle"
    state = streaming._TurnState()

    # Before register: empty.
    assert streaming.get_inflight(sid) is None

    streaming._register_inflight(sid, state)
    assert streaming.get_inflight(sid) is state

    streaming._unregister_inflight(sid, state)
    assert streaming.get_inflight(sid) is None


async def test_inflight_unregister_keeps_newer_state_in_place():
    """If a newer producer replaces the older one (cancellation race),
    the older producer's finally-block unregister must NOT drop the
    newer state. Otherwise a fresh subscribe right after the swap would
    miss the turn_resume emission."""
    sid = "test-inflight-swap"
    older = streaming._TurnState()
    newer = streaming._TurnState()

    streaming._register_inflight(sid, older)
    streaming._register_inflight(sid, newer)  # newer producer takes over

    # Older producer's finally fires now — must NOT clobber newer.
    streaming._unregister_inflight(sid, older)
    assert streaming.get_inflight(sid) is newer


async def _collect_initial_sse_frames(session_id: str, settle_seconds: float = 0.5) -> list[dict]:
    """Drive ``api/stream.api_stream_events.event_generator`` directly and
    return the synchronously-yielded frames (session_state + turn_resume
    if applicable). Bypassing ASGITransport keeps the test fast and
    avoids the 30s ping wait that EventSourceResponse triggers when the
    producer queue is empty.

    The generator's tail loop blocks indefinitely on ``queue.get()`` once
    the initial frames are drained — we cap each ``__anext__`` with
    ``asyncio.wait_for`` and stop after ``settle_seconds`` of silence."""
    from unittest.mock import AsyncMock, MagicMock

    from src.api import stream as api_stream

    # Build a stand-in Request that reports never-disconnected so the
    # generator's ``while True`` doesn't bail before it should.
    request = MagicMock()
    request.is_disconnected = AsyncMock(return_value=False)

    # Fetch session for the generator (it would otherwise do it inside,
    # but we want to control the user dep too).
    session = await sessions.get_session(session_id, user_id=_TEST_USER_ID)
    assert session is not None

    user = OAuth2AccessToken(
        tenant_id=1,
        user_id=_TEST_USER_ID,
        exp=2_000_000_000,
        scopes=[],
        expires_in=3600,
    )
    response = await api_stream.api_stream(
        session_id=session_id,
        request=request,
        user=user,
    )

    frames: list[dict] = []
    gen = response.body_iterator  # sse_starlette exposes the async gen here
    while True:
        try:
            evt = await asyncio.wait_for(gen.__anext__(), timeout=settle_seconds)
        except (TimeoutError, StopAsyncIteration):
            break
        if isinstance(evt, dict):
            frames.append(evt)
        elif isinstance(evt, bytes):
            frames.append({"raw": evt.decode("utf-8", errors="replace")})
        else:
            frames.append({"raw": str(evt)})
    # Best-effort cleanup so the underlying queue.get loop doesn't leak.
    with contextlib.suppress(Exception):
        await gen.aclose()
    return frames


async def test_sse_subscribe_emits_turn_resume_when_inflight():
    """Integration: producer is registered + has accumulated text →
    SSE GET /api/sessions/{id}/stream emits a ``turn_resume`` event
    right after ``session_state``."""
    session = await sessions.create_session(
        user_id=_TEST_USER_ID,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )

    state = streaming._TurnState()
    state.accumulated_text = ["这是已经", "生成的部分"]
    # Backdate the anchor so elapsed_ms is large enough to assert on
    # without flakiness from sub-millisecond scheduling jitter.
    state.started_at_ms -= 1234
    streaming._register_inflight(session.id, state)

    try:
        frames = await _collect_initial_sse_frames(session.id)
    finally:
        streaming._unregister_inflight(session.id, state)

    events = [f.get("event") for f in frames]
    assert "turn_resume" in events
    resume = next(f for f in frames if f.get("event") == "turn_resume")
    payload = json.loads(resume["data"])
    assert payload["accumulated_text"] == "这是已经生成的部分"
    # Wire contract: turn_resume carries ``elapsed_ms`` (a same-clock delta
    # in backend wall-clock space), never an absolute epoch. The SPA
    # rebases via ``Date.now() - elapsed_ms`` so its elapsed counter is
    # immune to browser/container clock skew. See api/stream.py.
    assert "started_at_ms" not in payload
    assert isinstance(payload["elapsed_ms"], int)
    assert payload["elapsed_ms"] >= 1234


async def test_sse_subscribe_skips_turn_resume_when_no_inflight():
    """No active producer → no turn_resume event. The replayed
    session_state is the only thing the new subscriber should see
    before live events."""
    session = await sessions.create_session(
        user_id=_TEST_USER_ID,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )

    from src.models import SessionState

    await sessions.update_session(
        session.id,
        session_state=SessionState(
            stage_id="s1",
            status="in_progress",
            user_action_required="none",
            is_final=False,
        ),
    )

    frames = await _collect_initial_sse_frames(session.id)
    events = [f.get("event") for f in frames]
    assert "session_state" in events
    assert "turn_resume" not in events


# ---------------------------------------------------------------------------
# Progress-observable mirror — phase / heartbeat / tool_progress replay
# ---------------------------------------------------------------------------
#
# Pinned 2026-05-11. ``translate_platform_frame`` now mirrors these emit-
# point payloads into ``_TurnState`` so a mid-turn SSE re-subscribe can
# recover the user-visible context (phase pill, tool rows). Tests assert
# both the mirror AND the replay-on-subscribe wire-up.


async def test_translate_frame_mirrors_phase_into_state():
    """``phase`` events must update ``state.phase`` so the SSE replay
    can re-emit them on a mid-turn refresh."""
    session = await sessions.create_session(
        user_id=_TEST_USER_ID,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    state = streaming._TurnState()
    await streaming.translate_platform_frame(
        {"event": "phase", "data": {"phase": "tool_use", "label": "调用工具"}},
        session.id,
        "run-x",
        state,
    )
    assert state.phase == {"phase": "tool_use", "label": "调用工具"}


async def test_translate_frame_tool_progress_lifecycle_in_state():
    """tool_progress adds a row keyed by tool_use_id; tool_progress_done
    pops it. Without this the replay would either miss live rows or
    re-emit ones the platform has already closed."""
    session = await sessions.create_session(
        user_id=_TEST_USER_ID,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    state = streaming._TurnState()

    await streaming.translate_platform_frame(
        {
            "event": "tool_progress",
            "data": {
                "kind": "web_fetch",
                "tool_use_id": "T1",
                "label": "fetching example.com",
            },
        },
        session.id,
        "run-x",
        state,
    )
    await streaming.translate_platform_frame(
        {
            "event": "tool_progress",
            "data": {
                "kind": "kb_query",
                "tool_use_id": "T2",
                "label": "searching KB",
            },
        },
        session.id,
        "run-x",
        state,
    )
    assert set(state.active_tool_rows.keys()) == {"T1", "T2"}
    assert state.active_tool_rows["T1"]["kind"] == "web_fetch"

    await streaming.translate_platform_frame(
        {"event": "tool_progress_done", "data": {"tool_use_id": "T1", "ok": True}},
        session.id,
        "run-x",
        state,
    )
    assert set(state.active_tool_rows.keys()) == {"T2"}


async def test_sse_subscribe_replays_phase_and_tool_progress():
    """When a producer is inflight with phase + active tool rows,
    the SSE re-subscribe emits them after turn_resume so the refreshed
    page rebuilds the in-flight UI (phase pill + tool chips) without
    waiting for the next live event."""
    session = await sessions.create_session(
        user_id=_TEST_USER_ID,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    state = streaming._TurnState()
    state.phase = {"phase": "text", "label": "撰写回复"}
    state.heartbeat_label = {
        "elapsed_ms": 1234,
        "phase": "text",
        "label": "正在润色…",
    }
    state.active_tool_rows = {
        "tool-abc": {"kind": "web_fetch", "label": "抓取 example.com"},
    }
    streaming._register_inflight(session.id, state)

    try:
        frames = await _collect_initial_sse_frames(session.id)
    finally:
        streaming._unregister_inflight(session.id, state)

    events = [f.get("event") for f in frames]
    # Order: session_state → turn_resume → phase → heartbeat → tool_progress
    assert events.index("turn_resume") < events.index("phase")
    assert events.index("phase") < events.index("tool_progress")
    phase = next(f for f in frames if f.get("event") == "phase")
    assert json.loads(phase["data"])["label"] == "撰写回复"
    tp = next(f for f in frames if f.get("event") == "tool_progress")
    tp_payload = json.loads(tp["data"])
    assert tp_payload["tool_use_id"] == "tool-abc"
    assert tp_payload["label"] == "抓取 example.com"


async def test_thinking_buffer_evicts_oldest_at_cap():
    """When the running total of buffered thinking chars exceeds the
    soft cap, the oldest chunks are dropped. This bounds memory while
    keeping the most recent reasoning available for replay."""
    cap = streaming._THINKING_BUFFER_CHAR_CAP

    # Drive ``_consume_thinking`` against a synthetic frame source that
    # pushes one chunk well over the cap, then a small tail chunk.
    big_chunk = "x" * (cap - 5)
    second = "y" * 10  # would overflow → must evict the first

    async def fake_stream(run_id: str, lang: str = "zh"):
        yield {"event": "thinking_delta", "data": {"delta": big_chunk}}
        yield {"event": "thinking_delta", "data": {"delta": second}}
        yield {"event": "done", "data": {}}

    session = await sessions.create_session(
        user_id=_TEST_USER_ID,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    state = streaming._TurnState()
    streaming._register_inflight(session.id, state)
    try:
        with patch.object(streaming, "stream_thinking", fake_stream):
            await streaming._consume_thinking(session.id, state, "run-x")
    finally:
        streaming._unregister_inflight(session.id, state)

    # After eviction: only the second chunk remains. Compare via list()
    # because ``thinking_buffer`` is a deque now (O(1) head pop on
    # eviction), and deque == list compares as False in Python regardless
    # of element equality.
    assert list(state.thinking_buffer) == [second]
    assert state.thinking_chars == len(second)


# ---------------------------------------------------------------------------
# Main SSE stream: close-decision + late-subscriber message replay
#
# Bug (realestate single-site-positioning-workflow): the result rendered by
# the live SSE was lost whenever the subscriber wasn't connected at the exact
# `message` broadcast instant — most often across an auto_continue boundary,
# where the backend force-closed the stream on the `done` frame, the native
# EventSource silently reconnected, and the connect-replay only carried
# session_state (never the assistant message). Refresh (GET, reads DB) was
# the only recovery. Fix A: keep the stream open on auto_continue=true `done`.
# Fix B: replay the trailing assistant message to a late subscriber.
# ---------------------------------------------------------------------------


def test_should_close_after_keeps_stream_open_on_auto_continue_done():
    # auto_continue=true → the backend spawned the next turn; its events must
    # keep flowing on THIS connection, so the stream must NOT close.
    ev = pubsub.sse_event("done", {"done": True, "auto_continue": True})
    assert api_stream._should_close_after(ev) is False


def test_should_close_after_closes_on_terminal_done():
    # auto_continue=false (e.g. awaiting_gate / workflow_complete) → terminal.
    ev = pubsub.sse_event("done", {"done": True, "auto_continue": False})
    assert api_stream._should_close_after(ev) is True


def test_should_close_after_closes_on_legacy_done_without_flag():
    # Older producer/platform omits auto_continue → treat as terminal.
    ev = pubsub.sse_event("done", {"done": True})
    assert api_stream._should_close_after(ev) is True


def test_should_close_after_closes_on_error_and_unparseable_done():
    assert api_stream._should_close_after(pubsub.sse_event("error", {"code": "x"})) is True
    # Defensive: a `done` whose data isn't JSON must still close, not wedge.
    assert api_stream._should_close_after({"event": "done", "data": "not-json"}) is True


def test_should_close_after_keeps_stream_open_on_non_terminal_events():
    assert api_stream._should_close_after(pubsub.sse_event("text_delta", {"delta": "hi"})) is False
    assert api_stream._should_close_after(pubsub.sse_event("phase", {"phase": "text"})) is False


async def test_final_assistant_message_event_replays_trailing_assistant():
    session = await sessions.create_session(
        user_id=_TEST_USER_ID,
        topic="t",
        project_name="realestate",
        skill_name="x",
    )
    await sessions.add_message(session.id, "user", "选址分析")
    msg = await sessions.add_message(session.id, "assistant", "这是分析结果")

    ev = await api_stream._final_assistant_message_event(session.id)
    assert ev is not None
    assert ev["event"] == "message"
    payload = json.loads(ev["data"])
    assert payload == {"id": msg.id, "role": "assistant", "content": "这是分析结果"}


async def test_final_assistant_message_event_none_when_tail_is_user():
    # Tail is a user message (e.g. a turn was just dispatched) — nothing
    # completed to recover; replaying an older assistant reply would be wrong.
    session = await sessions.create_session(
        user_id=_TEST_USER_ID,
        topic="t",
        project_name="realestate",
        skill_name="x",
    )
    await sessions.add_message(session.id, "assistant", "上一轮结果")
    await sessions.add_message(session.id, "user", "下一个问题")
    assert await api_stream._final_assistant_message_event(session.id) is None


async def test_final_assistant_message_event_none_when_empty():
    session = await sessions.create_session(
        user_id=_TEST_USER_ID,
        topic="t",
        project_name="realestate",
        skill_name="x",
    )
    assert await api_stream._final_assistant_message_event(session.id) is None


async def test_sse_subscribe_replays_trailing_message_even_when_inflight():
    """Regression (the ``inflight`` window): the completed assistant reply must
    be replayed on connect EVEN while a producer is still registered.

    ``run_streamer``'s finally broadcasts the final ``message`` (and persists
    it) while ``inflight`` is STILL set, then awaits the thinking-sidecar
    cancellation before unregistering inflight + broadcasting ``done``. A
    reconnect landing in that window used to take the ``inflight is not None``
    branch — turn_resume only, no trailing-message replay — then receive
    ``done`` and wipe the in-flight bubble, leaving the reply persisted in the
    DB but never rendered until a manual page refresh."""
    session = await sessions.create_session(
        user_id=_TEST_USER_ID,
        topic="t",
        project_name="realestate",
        skill_name="x",
    )
    await sessions.add_message(session.id, "user", "选址分析")
    msg = await sessions.add_message(session.id, "assistant", "这是已经落库的回复")

    # Simulate the window: producer still registered, with the just-finished
    # turn's accumulated text mirrored in _TurnState (drives turn_resume).
    state = streaming._TurnState()
    state.accumulated_text = ["这是已经落库的回复"]
    streaming._register_inflight(session.id, state)

    try:
        frames = await _collect_initial_sse_frames(session.id)
    finally:
        streaming._unregister_inflight(session.id, state)

    events = [f.get("event") for f in frames]
    # Both must appear: the recovered completed reply AND the in-flight snapshot.
    assert "message" in events
    assert "turn_resume" in events
    # Ordering: the completed reply lands in the transcript BEFORE the in-flight
    # bubble rebuilds on top of it.
    assert events.index("message") < events.index("turn_resume")

    message_frame = next(f for f in frames if f.get("event") == "message")
    payload = json.loads(message_frame["data"])
    assert payload == {"id": msg.id, "role": "assistant", "content": "这是已经落库的回复"}
