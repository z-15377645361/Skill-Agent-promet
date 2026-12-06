"""HTTP integration tests for /chat/stream and /thinking/stream."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from api import inflight, runner, sessions
from api.chat.channel import EventChannel
from api.main import app
from api.runner import batch as runner_batch
from api.runner import outputs_retry as runner_outputs_retry
from api.runner import stream as runner_stream
from api.runner import workspace as runner_workspace
from tests.unit.api.conftest import make_stub_provision_workspace

# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class _FakeClient:
    instances: list[_FakeClient] = []

    def __init__(self, options: Any = None):
        self.options = options
        _FakeClient.instances.append(self)

    async def connect(self):
        pass

    async def disconnect(self):
        pass

    async def query(self, prompt: str):
        pass

    async def interrupt(self):
        pass

    def receive_response(self):
        raise NotImplementedError


def _parse_sse(raw: str) -> list[dict]:
    events: list[dict] = []
    cur: dict = {}
    for line in raw.splitlines():
        if not line:
            if cur:
                events.append(cur)
                cur = {}
            continue
        if line.startswith("event: "):
            cur["event"] = line[len("event: ") :]
        elif line.startswith("data: "):
            cur["data"] = json.loads(line[len("data: ") :])
        elif line.startswith("id: "):
            cur["id"] = line[len("id: ") :]
    if cur:
        events.append(cur)
    return events


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
async def seeded_session(monkeypatch, tmp_path):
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


@pytest.fixture(autouse=True)
def _enable_endpoints(monkeypatch):
    monkeypatch.setenv("STREAM_ENDPOINT_ENABLED", "true")
    monkeypatch.setenv("STREAM_THINKING_SIDECAR_ENABLED", "true")
    yield


# ---------------------------------------------------------------------------
# /chat/stream
# ---------------------------------------------------------------------------


async def test_chat_stream_404_when_endpoint_disabled(monkeypatch):
    monkeypatch.setenv("STREAM_ENDPOINT_ENABLED", "false")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as ac:
        resp = await ac.post(
            "/api/v1/sessions/whatever/chat/stream",
            json={"feedback": "hi"},
        )
    assert resp.status_code == 404


async def test_chat_stream_404_when_session_unknown():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as ac:
        resp = await ac.post(
            "/api/v1/sessions/does-not-exist/chat/stream",
            json={"feedback": "hi"},
        )
    assert resp.status_code == 404


async def test_chat_stream_happy_path_yields_sse(monkeypatch, seeded_session):
    sid = seeded_session

    async def fake_producer(
        *, session_id, feedback, lang, main_channel, thinking_channel
    ):
        await main_channel.publish(
            {
                "event": "turn_start",
                "data": {"turn_id": "t", "started_at": "2026-05-09T00:00:00+00:00"},
            }
        )
        await main_channel.publish(
            {
                "event": "text_chunk",
                "data": {"text": "hello"},
            }
        )
        await main_channel.publish(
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
            }
        )
        await main_channel.publish({"event": "done", "data": {}})
        await main_channel.close()
        await thinking_channel.close()
        await inflight.release_stream(session_id)

    monkeypatch.setattr(runner, "_stream_producer", fake_producer)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as ac:
        resp = await ac.post(
            f"/api/v1/sessions/{sid}/chat/stream",
            json={"feedback": "hi"},
        )
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    events = _parse_sse(resp.text)
    types = [e["event"] for e in events]
    assert "turn_start" in types
    assert "text_chunk" in types
    assert "turn_end" in types
    assert types[-1] == "done"


async def test_chat_stream_409_on_inflight_conflict(seeded_session):
    sid = seeded_session
    await inflight.acquire_stream(
        sid,
        inflight.fingerprint("other prompt"),
        EventChannel,
    )
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://t"
        ) as ac:
            resp = await ac.post(
                f"/api/v1/sessions/{sid}/chat/stream",
                json={"feedback": "hi"},
            )
        assert resp.status_code == 409
    finally:
        await inflight.release_stream(sid)


# ---------------------------------------------------------------------------
# /thinking/stream
# ---------------------------------------------------------------------------


async def test_thinking_stream_404_when_disabled(monkeypatch):
    monkeypatch.setenv("STREAM_THINKING_SIDECAR_ENABLED", "false")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as ac:
        resp = await ac.get("/api/v1/sessions/whatever/thinking/stream")
    assert resp.status_code == 404


async def test_thinking_stream_404_when_session_unknown():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as ac:
        resp = await ac.get("/api/v1/sessions/does-not-exist/thinking/stream")
    assert resp.status_code == 404


async def test_thinking_stream_404_when_no_inflight_turn(seeded_session):
    sid = seeded_session
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as ac:
        resp = await ac.get(f"/api/v1/sessions/{sid}/thinking/stream")
    assert resp.status_code == 404


async def test_chat_stream_fan_out_two_subscribers_share_one_producer(
    monkeypatch,
    seeded_session,
):
    """Same session + same prompt → second connection attaches to the live
    channel; both clients see the same events; producer runs exactly once."""
    sid = seeded_session
    producer_calls: list[str] = []

    async def fake_producer(
        *, session_id, feedback, lang, main_channel, thinking_channel
    ):
        producer_calls.append(session_id)
        # Slow start so both connections subscribe before any publish.
        await asyncio.sleep(0.05)
        await main_channel.publish(
            {
                "event": "text_chunk",
                "data": {"text": "shared event"},
            }
        )
        await main_channel.publish({"event": "done", "data": {}})
        await main_channel.close()
        await thinking_channel.close()
        await inflight.release_stream(session_id)

    monkeypatch.setattr(runner, "_stream_producer", fake_producer)

    async def _hit():
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://t", timeout=5
        ) as ac:
            return await ac.post(
                f"/api/v1/sessions/{sid}/chat/stream",
                json={"feedback": "shared-prompt"},
            )

    r1, r2 = await asyncio.gather(_hit(), _hit())
    assert r1.status_code == 200
    assert r2.status_code == 200
    e1 = _parse_sse(r1.text)
    e2 = _parse_sse(r2.text)
    assert any(e["event"] == "text_chunk" for e in e1)
    assert any(e["event"] == "text_chunk" for e in e2)
    # Producer ran exactly once — fan-out, not duplicated work.
    assert len(producer_calls) == 1


async def test_chat_stream_interrupt_emits_error_to_main_and_sidecar(
    monkeypatch,
    seeded_session,
):
    """When the producer is cancelled mid-stream, both main and sidecar
    subscribers receive event: error before the streams close."""
    sid = seeded_session

    from api.chat import stream_events

    async def fake_stream_turn(client, catalog, *, timeout, lang, **_):
        # Yield once so the producer emits turn_start, then hang so we can
        # cancel the producer mid-flight.
        yield "main", {"event": "turn_start", "data": {"turn_id": "t"}}
        await asyncio.sleep(5)

    monkeypatch.setattr(stream_events, "stream_turn", fake_stream_turn)
    monkeypatch.setattr(runner_stream, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)
    main_ch = EventChannel()
    thinking_ch = EventChannel()
    main_sub = await main_ch.subscribe()
    thinking_sub = await thinking_ch.subscribe()

    producer_task = asyncio.create_task(
        runner._stream_producer(
            session_id=sid,
            feedback="hi",
            lang="zh",
            main_channel=main_ch,
            thinking_channel=thinking_ch,
        )
    )
    # Let producer kick off + emit turn_start.
    await asyncio.sleep(0.05)
    producer_task.cancel()
    try:
        await producer_task
    except asyncio.CancelledError:
        # Cancellation is the expected cleanup path after collecting events.
        pass

    main_events = [e async for e in main_sub]
    thinking_events = [e async for e in thinking_sub]
    assert any(
        e["event"] == "error" and e["data"]["code"] == "interrupted"
        for e in main_events
    )
    assert any(
        e["event"] == "error" and e["data"]["code"] == "interrupted"
        for e in thinking_events
    )


# ---------------------------------------------------------------------------
# /conversations/{skill}/start/stream
# ---------------------------------------------------------------------------


async def test_start_stream_404_when_endpoint_disabled(monkeypatch):
    monkeypatch.setenv("STREAM_ENDPOINT_ENABLED", "false")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as ac:
        resp = await ac.post(
            "/api/v1/projects/datavibe/conversations/datavibe/start/stream",
            json={"topic": "hi"},
        )
    assert resp.status_code == 404


async def test_start_stream_happy_path_yields_sse(monkeypatch):
    """Fake _run_skill_stream_producer publishes a few events; the route's
    leading session_id frame is the first event the client sees."""
    captured_sid: dict[str, str] = {}

    async def fake_producer(
        *,
        session_id,
        skill_name,
        topic,
        project_name,
        lang,
        main_channel,
        thinking_channel,
        upstream=None,
        attachments=None,
    ):
        captured_sid["sid"] = session_id
        await main_channel.publish(
            {
                "event": "turn_start",
                "data": {"turn_id": "t", "started_at": "2026-05-09T00:00:00+00:00"},
            }
        )
        await main_channel.publish(
            {
                "event": "text_chunk",
                "data": {"text": "hello"},
            }
        )
        await main_channel.publish(
            {
                "event": "turn_end",
                "data": {
                    "done": True,
                    "duration_ms": 5,
                    "cost_usd": 0.0,
                    "sdk_session_id": "sdk-new",
                    "skill_loaded": False,
                    "turn_id": "t",
                },
            }
        )
        await main_channel.publish({"event": "done", "data": {}})
        await main_channel.close()
        await thinking_channel.close()
        await inflight.release_stream(session_id)

    monkeypatch.setattr(runner, "_run_skill_stream_producer", fake_producer)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as ac:
        resp = await ac.post(
            "/api/v1/projects/datavibe/conversations/datavibe/start/stream",
            json={"topic": "hello world"},
        )
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    events = _parse_sse(resp.text)
    types = [e["event"] for e in events]
    # Synthetic session_id frame is first so clients learn the sid up-front.
    assert types[0] == "session_id"
    assert events[0]["data"]["session_id"] == captured_sid["sid"]
    assert "turn_start" in types
    assert "text_chunk" in types
    assert "turn_end" in types
    assert types[-1] == "done"


async def test_start_stream_creates_new_session_in_db(monkeypatch, tmp_path):
    """After the producer runs, sessions.get(sid) should return metadata."""
    monkeypatch.setattr(runner_stream, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(
        runner_workspace,
        "provision_workspace",
        make_stub_provision_workspace(tmp_path, skill_name="datavibe"),
    )

    from api.chat import stream_events
    from api.chat import summary as summary_mod

    async def fake_stream_turn(client, catalog, *, timeout, lang, **_):
        yield "main", {"event": "turn_start", "data": {"turn_id": "t"}}
        yield "main", {"event": "text_chunk", "data": {"text": "ok"}}
        yield (
            "main",
            {
                "event": "turn_end",
                "data": {
                    "done": True,
                    "duration_ms": 5,
                    "cost_usd": 0.0,
                    "sdk_session_id": "sdk-new",
                    "skill_loaded": False,
                    "turn_id": "t",
                },
            },
        )

    async def fake_summary(text, **kw):
        return "clean summary"

    monkeypatch.setattr(stream_events, "stream_turn", fake_stream_turn)
    monkeypatch.setattr(summary_mod, "generate_clean_summary", fake_summary)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as ac:
        resp = await ac.post(
            "/api/v1/projects/datavibe/conversations/datavibe/start/stream",
            json={"topic": "boot a session"},
        )
    assert resp.status_code == 200
    events = _parse_sse(resp.text)
    sid_events = [e for e in events if e["event"] == "session_id"]
    assert sid_events, "expected a session_id frame"
    sid = sid_events[0]["data"]["session_id"]

    meta = sessions.get(sid)
    assert meta is not None
    assert meta["skill_name"] == "datavibe"
    assert meta["project_name"] == "datavibe"
    assert sessions.get_sdk_session(sid) == "sdk-new"


async def test_thinking_stream_yields_thinking_chunks(seeded_session):
    sid = seeded_session
    thinking_ch = EventChannel()
    inflight.register_thinking_channel(sid, thinking_ch)

    async def _emit():
        # Small delay so the SSE consumer has subscribed before publish.
        await asyncio.sleep(0.05)
        await thinking_ch.publish(
            {
                "event": "thinking_chunk",
                "data": {"text": "deep thoughts"},
            }
        )
        await thinking_ch.close()

    try:
        emit_task = asyncio.create_task(_emit())
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://t", timeout=5
        ) as ac:
            resp = await ac.get(f"/api/v1/sessions/{sid}/thinking/stream")
        emit_result = await emit_task
        assert emit_result is None
        assert resp.status_code == 200
        events = _parse_sse(resp.text)
        types = [e["event"] for e in events]
        assert "thinking_chunk" in types
        assert types[-1] == "done"
    finally:
        inflight.unregister_thinking_channel(sid)
