"""In-flight registry semantics + /chat and /continue endpoint concurrency.

Covers:
- Atomic ``new``/``attach``/``conflict`` verdicts.
- Self-cleanup via task done callback.
- HTTP 409 on different-prompt collision.
- HTTP 200 + same result body when /chat retries with the same prompt
  while the original turn is still in-flight (idempotent retry path).
"""

from __future__ import annotations

import asyncio

import pytest

from api import inflight, runner
from api import sessions as sessions_mod

# ---------------------------------------------------------------------------
# Registry primitives
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_acquire_new_when_empty():
    async def _work():
        return {"ok": True}

    verdict, entry = await inflight.acquire(
        "sid-1",
        "fp-1",
        lambda: asyncio.create_task(_work()),
    )
    assert verdict == "new"
    assert entry.prompt_fingerprint == "fp-1"
    assert inflight.get("sid-1") is entry
    await entry.task  # drain so the cleanup callback fires
    await asyncio.sleep(0)  # let the callback run
    assert inflight.get("sid-1") is None


@pytest.mark.asyncio
async def test_acquire_attach_returns_same_entry_for_matching_prompt():
    started = asyncio.Event()
    blocker = asyncio.Event()

    async def _work():
        started.set()
        await blocker.wait()
        return {"ok": True}

    verdict_a, entry_a = await inflight.acquire(
        "sid-2",
        "fp-same",
        lambda: asyncio.create_task(_work()),
    )
    assert verdict_a == "new"
    await started.wait()  # ensure the inner task is past creation

    verdict_b, entry_b = await inflight.acquire(
        "sid-2",
        "fp-same",
        lambda: pytest.fail("factory must NOT run on attach"),
    )
    assert verdict_b == "attach"
    assert entry_b is entry_a, "attach must return the live entry, not a copy"

    blocker.set()
    await entry_a.task
    await asyncio.sleep(0)
    assert inflight.get("sid-2") is None


@pytest.mark.asyncio
async def test_acquire_conflict_returns_existing_entry_without_running_factory():
    blocker = asyncio.Event()

    async def _work():
        await blocker.wait()
        return {"ok": True}

    verdict_a, entry_a = await inflight.acquire(
        "sid-3",
        "fp-A",
        lambda: asyncio.create_task(_work()),
    )
    assert verdict_a == "new"

    verdict_b, entry_b = await inflight.acquire(
        "sid-3",
        "fp-B",
        lambda: pytest.fail("factory must NOT run on conflict"),
    )
    assert verdict_b == "conflict"
    assert entry_b is entry_a

    blocker.set()
    await entry_a.task
    await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_registry_cleans_up_after_task_failure():
    async def _boom():
        raise RuntimeError("turn died")

    _verdict, entry = await inflight.acquire(
        "sid-4",
        "fp",
        lambda: asyncio.create_task(_boom()),
    )
    with pytest.raises(RuntimeError, match="turn died"):
        await entry.task
    await asyncio.sleep(0)
    assert inflight.get("sid-4") is None, "failed task must still trigger cleanup"


@pytest.mark.asyncio
async def test_registry_cleans_up_after_task_cancellation():
    async def _wait_forever():
        await asyncio.Event().wait()

    _verdict, entry = await inflight.acquire(
        "sid-5",
        "fp",
        lambda: asyncio.create_task(_wait_forever()),
    )
    entry.task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await entry.task
    await asyncio.sleep(0)
    assert inflight.get("sid-5") is None


def test_fingerprint_is_stable_and_distinct():
    a = inflight.fingerprint("hello")
    b = inflight.fingerprint("hello")
    c = inflight.fingerprint("HELLO")
    assert a == b
    assert a != c
    assert len(a) == 40  # SHA-1 hex


# ---------------------------------------------------------------------------
# /chat endpoint integration with the registry
# ---------------------------------------------------------------------------


def _ok_chat_result(session_id: str = "sid-chat") -> dict:
    return {
        "session_id": session_id,
        "message": "ok",
        "skill_loaded": False,
        "done": False,
        "session_state": {
            "stage_id": "s1",
            "stage_label": "First",
            "gate_id": None,
            "gate_label": None,
            "status": "in_progress",
            "user_action_required": "none",
            "blocking_reason": None,
            "summary": None,
            "is_final": False,
        },
        "artifacts": [],
        "resources": [],
        "duration_ms": 5,
        "cost_usd": 0.0,
    }


def test_chat_409_when_in_flight_with_different_prompt(client, monkeypatch):
    # Pre-populate the registry with a fake in-flight turn.
    blocker = asyncio.Event()

    async def _slow_chat(**kwargs):
        await blocker.wait()
        return _ok_chat_result(kwargs["session_id"])

    monkeypatch.setattr(runner, "chat", _slow_chat)

    # Kick off a /chat in a real task by calling /chat with TestClient first?
    # Simpler: directly seed the registry with a hanging task.
    async def _seed():
        async def _work():
            await blocker.wait()
            return _ok_chat_result()

        await inflight.acquire(
            "sid-chat-409",
            "fp-original",
            lambda: asyncio.create_task(_work()),
        )

    # TestClient isn't async-friendly; use a separate asyncio loop helper.
    import asyncio as _aio

    loop = _aio.new_event_loop()
    try:
        loop.run_until_complete(_seed())

        # Different prompt → 409
        resp = client.post(
            "/api/v1/sessions/sid-chat-409/chat",
            json={"feedback": "DIFFERENT prompt"},
        )
        assert resp.status_code == 409
        assert "in-flight" in resp.json()["detail"]

        # Release the seeded task so cleanup can run.
        loop.run_until_complete(_release(blocker))
    finally:
        loop.close()


async def _release(event: asyncio.Event):
    event.set()
    # Yield so the seeded task observes the event and completes.
    for _ in range(5):
        await asyncio.sleep(0)


def test_chat_attaches_when_same_prompt_during_in_flight(client, monkeypatch):
    """Same-prompt retry while in-flight: both requests get the same body.

    The runner is called once; the second /chat should observe the SAME
    AsyncMock invocation and the SAME response body.
    """
    call_count = {"n": 0}

    async def _runner_chat(*, session_id, feedback):
        call_count["n"] += 1
        # tiny await to let a second request register before we resolve
        await asyncio.sleep(0.05)
        return _ok_chat_result(session_id)

    monkeypatch.setattr(runner, "chat", _runner_chat)

    # Seed the session so chat() doesn't 404.
    import asyncio as _aio

    loop = _aio.new_event_loop()
    try:

        async def _seed_session():
            await sessions_mod.upsert(
                "sid-attach",
                {
                    "skill_name": "demo",
                    "project_name": "datavibe",
                    "model": None,
                    "workspace_dir": "/tmp/x",
                },
            )
            await sessions_mod.bind_sdk_session("sid-attach", "sdk-attach")

        loop.run_until_complete(_seed_session())

        # Two concurrent /chat requests with identical feedback. TestClient is
        # synchronous, so we drive both through the loop manually.
        async def _drive():
            from httpx import ASGITransport, AsyncClient

            from api.main import app

            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as ac:
                a = ac.post(
                    "/api/v1/sessions/sid-attach/chat", json={"feedback": "same prompt"}
                )
                b = ac.post(
                    "/api/v1/sessions/sid-attach/chat", json={"feedback": "same prompt"}
                )
                return await asyncio.gather(a, b)

        resp_a, resp_b = loop.run_until_complete(_drive())
        assert resp_a.status_code == 200
        assert resp_b.status_code == 200
        # Both got the same body — runner.chat ran ONCE.
        assert resp_a.json() == resp_b.json()
        assert call_count["n"] == 1, (
            f"runner.chat ran {call_count['n']} times; expected 1 (the second "
            f"request should have attached to the in-flight task)"
        )
    finally:
        loop.close()


def test_chat_404_session_not_found_passes_through(client, monkeypatch):
    """Existing 404 behavior preserved when session doesn't exist."""

    async def _missing(**kwargs):
        raise ValueError(f"Session not found: {kwargs['session_id']}")

    monkeypatch.setattr(runner, "chat", _missing)
    resp = client.post(
        "/api/v1/sessions/nonexistent/chat",
        json={"feedback": "hi"},
    )
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# /continue endpoint integration
# ---------------------------------------------------------------------------


def test_continue_404_when_session_missing(client):
    resp = client.post(
        "/api/v1/sessions/missing/continue",
        json={"feedback": "hi"},
    )
    assert resp.status_code == 404


def test_continue_409_when_in_flight_with_different_prompt(client):
    """Seed an in-flight registry entry, then a different-prompt /continue
    must be rejected with 409."""
    import asyncio as _aio

    loop = _aio.new_event_loop()
    try:

        async def _seed():
            await sessions_mod.upsert(
                "sid-cont-409",
                {
                    "skill_name": "demo",
                    "project_name": "datavibe",
                    "model": None,
                    "workspace_dir": "/tmp/x",
                },
            )

            async def _work():
                await asyncio.Event().wait()  # never completes

            await inflight.acquire(
                "sid-cont-409",
                "fp-original",
                lambda: asyncio.create_task(_work()),
            )

        loop.run_until_complete(_seed())

        resp = client.post(
            "/api/v1/sessions/sid-cont-409/continue",
            json={"feedback": "OTHER prompt"},
        )
        assert resp.status_code == 409
    finally:
        # Cancel the never-finishing seeded task so the loop can close.
        entry = inflight.get("sid-cont-409")
        if entry is not None:
            entry.task.cancel()
            try:
                loop.run_until_complete(entry.task)
            except asyncio.CancelledError:
                # Cancellation is expected while closing the helper loop.
                pass
        loop.close()


def test_continue_idempotent_for_same_prompt(client, monkeypatch):
    """Two /continue with the same prompt while in-flight: both 202, but the
    underlying runner.continue_async runs ONCE."""
    call_count = {"n": 0}

    async def _stub_continue(*, session_id, feedback):
        call_count["n"] += 1

        async def _work():
            # finish quickly; we just want to verify dedupe at the registry
            return None

        return asyncio.create_task(_work())

    monkeypatch.setattr(runner, "continue_async", _stub_continue)

    import asyncio as _aio

    loop = _aio.new_event_loop()
    try:

        async def _seed_session():
            await sessions_mod.upsert(
                "sid-cont-dedup",
                {
                    "skill_name": "demo",
                    "project_name": "datavibe",
                    "model": None,
                    "workspace_dir": "/tmp/x",
                },
            )

        loop.run_until_complete(_seed_session())

        async def _drive():
            from httpx import ASGITransport, AsyncClient

            from api.main import app

            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as ac:
                a = ac.post(
                    "/api/v1/sessions/sid-cont-dedup/continue",
                    json={"feedback": "same prompt"},
                )
                b = ac.post(
                    "/api/v1/sessions/sid-cont-dedup/continue",
                    json={"feedback": "same prompt"},
                )
                return await asyncio.gather(a, b)

        resp_a, resp_b = loop.run_until_complete(_drive())
        assert resp_a.status_code == 202
        assert resp_b.status_code == 202
        assert resp_a.json()["session_id"] == resp_b.json()["session_id"]
        assert call_count["n"] == 1, (
            f"runner.continue_async ran {call_count['n']} times; expected 1"
        )
    finally:
        loop.close()
