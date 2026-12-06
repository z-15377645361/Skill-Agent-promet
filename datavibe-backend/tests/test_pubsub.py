"""Tests for the in-process SSE pubsub.

Covers the bounded-queue invariant added in B6.1: a stalled subscriber
that never drains can't make the producer block — events past the cap
are dropped and other subscribers keep flowing.
"""

from __future__ import annotations

import asyncio

import pytest

from src import (
    pubsub,
)


@pytest.fixture(autouse=True)
def _isolate_subscribers():
    """Each test gets a fresh subscriber dict so cross-test leakage doesn't
    poison the next case."""
    saved = pubsub._subscribers
    pubsub._subscribers = {}
    try:
        yield
    finally:
        pubsub._subscribers = saved


async def test_subscribe_returns_queue_with_configured_max():
    q = pubsub.subscribe("s-1")
    assert q.maxsize == pubsub.SUBSCRIBER_QUEUE_MAX


async def test_broadcast_drops_when_one_subscriber_full_others_continue():
    """The bounded queue's job: one stalled subscriber CAN'T starve the
    producer, only itself."""
    slow = pubsub.subscribe("s-2")
    fast = pubsub.subscribe("s-2")

    # Fill the slow consumer to capacity without ever draining it.
    for i in range(pubsub.SUBSCRIBER_QUEUE_MAX):
        slow.put_nowait({"event": "filler", "data": i})

    # One more broadcast — slow drops, fast still receives.
    pubsub.broadcast("s-2", {"event": "ping", "data": "hi"})

    # fast got the event
    assert fast.qsize() == 1
    received = fast.get_nowait()
    assert received["event"] == "ping"

    # slow stayed at the cap (event was dropped, not appended)
    assert slow.qsize() == pubsub.SUBSCRIBER_QUEUE_MAX


async def test_broadcast_does_not_block_the_producer():
    """Use asyncio.wait_for to prove _broadcast returns synchronously even
    when a subscriber is full (no implicit await on QueueFull path)."""
    slow = pubsub.subscribe("s-3")
    for i in range(pubsub.SUBSCRIBER_QUEUE_MAX):
        slow.put_nowait({"event": "filler", "data": i})

    # If _broadcast tried to await put() instead of put_nowait, this
    # would hang indefinitely. wait_for at 0.1s would then trigger.
    await asyncio.wait_for(
        asyncio.to_thread(pubsub.broadcast, "s-3", {"event": "x", "data": 1}),
        timeout=0.1,
    )


async def test_unsubscribe_removes_queue_and_cleans_session_key():
    q = pubsub.subscribe("s-4")
    assert "s-4" in pubsub._subscribers
    pubsub.unsubscribe("s-4", q)
    # Last subscriber gone → key removed entirely (so empty buckets don't accumulate).
    assert "s-4" not in pubsub._subscribers
