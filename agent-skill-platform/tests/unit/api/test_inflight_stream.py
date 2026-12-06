"""Streaming variants of the inflight registry."""

from __future__ import annotations

import asyncio

import pytest

from api import inflight
from api.chat.channel import EventChannel


@pytest.fixture(autouse=True)
def _reset():
    inflight.reset_for_tests()
    yield
    inflight.reset_for_tests()


async def test_acquire_stream_new_registers_channel():
    ch = EventChannel()
    verdict, entry = await inflight.acquire_stream(
        "sess-1", inflight.fingerprint("hi"), lambda: ch,
    )
    assert verdict == "new"
    assert entry is not None
    assert entry.channel is ch
    assert entry.prompt_fingerprint == inflight.fingerprint("hi")
    assert inflight.get_stream("sess-1") is entry


async def test_acquire_stream_attach_returns_existing_channel():
    ch1 = EventChannel()
    ch2 = EventChannel()
    fp = inflight.fingerprint("hi")
    _, _entry1 = await inflight.acquire_stream("sess-2", fp, lambda: ch1)
    verdict, entry2 = await inflight.acquire_stream("sess-2", fp, lambda: ch2)
    assert verdict == "attach"
    assert entry2 is not None
    assert entry2.channel is ch1


async def test_acquire_stream_conflict_on_different_prompt():
    await inflight.acquire_stream(
        "sess-3", inflight.fingerprint("a"), EventChannel,
    )
    verdict, _ = await inflight.acquire_stream(
        "sess-3", inflight.fingerprint("b"), EventChannel,
    )
    assert verdict == "conflict"


async def test_batch_acquire_conflicts_with_inflight_stream():
    """A streaming turn owns the session → a /chat (batch) acquire is rejected
    with ('conflict', None), and its task factory never runs. Without this
    cross-type guard the batch turn would cold-connect a SECOND SDK client on
    the same resume jsonl."""
    await inflight.acquire_stream(
        "sess-x", inflight.fingerprint("topic"), EventChannel,
    )
    verdict, entry = await inflight.acquire(
        "sess-x", inflight.fingerprint("topic"),
        lambda: pytest.fail("batch factory must NOT run while a stream is in flight"),
    )
    assert verdict == "conflict"
    assert entry is None  # cross-type: no batch entry to hand back


async def test_stream_acquire_conflicts_with_inflight_batch():
    """A batch turn (e.g. a restart auto-resume) owns the session → a
    /chat/stream acquire is rejected with ('conflict', None), factory unran."""
    blocker = asyncio.Event()

    async def _work():
        await blocker.wait()

    await inflight.acquire(
        "sess-y", inflight.fingerprint("feedback"),
        lambda: asyncio.create_task(_work()),
    )
    verdict, entry = await inflight.acquire_stream(
        "sess-y", inflight.fingerprint("feedback"),
        lambda: pytest.fail("stream factory must NOT run while a batch turn is in flight"),
    )
    assert verdict == "conflict"
    assert entry is None

    blocker.set()
    batch_entry = inflight.get("sess-y")
    if batch_entry is not None:
        await batch_entry.task


async def test_release_stream_clears_entry():
    await inflight.acquire_stream(
        "sess-4", inflight.fingerprint("hi"), EventChannel,
    )
    assert inflight.get_stream("sess-4") is not None
    await inflight.release_stream("sess-4")
    assert inflight.get_stream("sess-4") is None


async def test_thinking_channel_lifecycle():
    ch = EventChannel()
    inflight.register_thinking_channel("sess-th", ch)
    assert inflight.get_thinking_channel("sess-th") is ch
    inflight.unregister_thinking_channel("sess-th")
    assert inflight.get_thinking_channel("sess-th") is None


async def test_reset_for_tests_clears_streams_and_thinking_channels():
    await inflight.acquire_stream(
        "sess-r", inflight.fingerprint("x"), EventChannel,
    )
    inflight.register_thinking_channel("sess-r", EventChannel())
    assert inflight.get_stream("sess-r") is not None
    assert inflight.get_thinking_channel("sess-r") is not None
    inflight.reset_for_tests()
    assert inflight.get_stream("sess-r") is None
    assert inflight.get_thinking_channel("sess-r") is None


# ---------------------------------------------------------------------------
# await_thinking_channel — bridges the POST /chat/stream + GET /thinking/stream
# race so callers don't need 20× retry loops on attempt-1 404s. Tests pin the
# two behavioural axes: (a) fast-path when already registered, (b) wakes on
# register before timeout, (c) returns None past timeout without registration.
# ---------------------------------------------------------------------------


async def test_await_thinking_channel_fast_path_when_already_registered():
    """Channel already registered → return immediately without sleeping.
    Pins the no-op cost on every successful caller (currently all of
    them after the race is bridged)."""
    ch = EventChannel()
    inflight.register_thinking_channel("sess-fast", ch)
    got = await inflight.await_thinking_channel("sess-fast", timeout=0.1)
    assert got is ch


async def test_await_thinking_channel_wakes_when_register_arrives_mid_wait():
    """Reproduces the production race: GET hits before POST registers
    the channel. ``await_thinking_channel`` should block on the event
    until ``register_thinking_channel`` is called, then return the
    channel — no 404, no retry loop."""
    ch = EventChannel()

    async def _register_late():
        # Simulate the POST handler racing in slightly after the GET.
        await asyncio.sleep(0.05)
        inflight.register_thinking_channel("sess-race", ch)

    asyncio.create_task(_register_late())
    got = await inflight.await_thinking_channel("sess-race", timeout=1.0)
    assert got is ch


async def test_await_thinking_channel_returns_none_past_timeout():
    """Genuinely no in-flight turn → caller times out cleanly so the
    endpoint can still emit a 404. Don't hang forever on a session that
    will never be registered."""
    got = await inflight.await_thinking_channel("sess-absent", timeout=0.05)
    assert got is None


async def test_await_thinking_channel_resets_between_turns():
    """Lifecycle pin: after ``unregister_thinking_channel``, a subsequent
    ``await_thinking_channel`` for the same session id starts fresh —
    the previous turn's event signal is not reused, and the new wait
    blocks on a new event. Prevents "second turn auto-succeeds because
    first turn's event is still set" bug."""
    ch1 = EventChannel()
    inflight.register_thinking_channel("sess-cycle", ch1)
    got_existing = await inflight.await_thinking_channel("sess-cycle", timeout=0.1)
    assert got_existing is ch1
    inflight.unregister_thinking_channel("sess-cycle")

    # Now: no channel, no event. await should time out cleanly.
    got = await inflight.await_thinking_channel("sess-cycle", timeout=0.05)
    assert got is None

    # And a fresh register should still wake a fresh await.
    ch2 = EventChannel()

    async def _re_register():
        await asyncio.sleep(0.02)
        inflight.register_thinking_channel("sess-cycle", ch2)

    asyncio.create_task(_re_register())
    got = await inflight.await_thinking_channel("sess-cycle", timeout=0.5)
    assert got is ch2
