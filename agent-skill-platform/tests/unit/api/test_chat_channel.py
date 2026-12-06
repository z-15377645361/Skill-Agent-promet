"""EventChannel — pub/sub for streaming SSE events with fan-out."""

from __future__ import annotations

import pytest

from api.chat.channel import ChannelClosedError, EventChannel


async def test_subscriber_receives_published_event():
    ch = EventChannel()
    sub = await ch.subscribe()
    await ch.publish({"event": "text_chunk", "data": {"text": "hi"}})
    await ch.close()
    received = [evt async for evt in sub]
    assert len(received) == 1
    assert received[0]["data"]["text"] == "hi"


async def test_subscriber_added_after_publish_misses_history():
    ch = EventChannel()
    await ch.publish({"event": "missed", "data": {}})
    sub = await ch.subscribe()
    await ch.publish({"event": "seen", "data": {}})
    await ch.close()
    received = [evt async for evt in sub]
    assert [e["event"] for e in received] == ["seen"]


async def test_two_subscribers_both_receive_event():
    ch = EventChannel()
    sub_a = await ch.subscribe()
    sub_b = await ch.subscribe()
    await ch.publish({"event": "fan_out", "data": {}})
    await ch.close()
    a = [evt async for evt in sub_a]
    b = [evt async for evt in sub_b]
    assert len(a) == 1 and len(b) == 1
    assert a[0]["event"] == "fan_out"


async def test_subscribe_after_close_raises():
    ch = EventChannel()
    await ch.close()
    with pytest.raises(ChannelClosedError):
        await ch.subscribe()


async def test_iter_terminates_after_close_with_no_events():
    ch = EventChannel()
    sub = await ch.subscribe()
    await ch.close()
    received = [evt async for evt in sub]
    assert received == []


async def test_subscriber_count_reflects_active_subs():
    ch = EventChannel()
    assert ch.subscriber_count == 0
    await ch.subscribe()
    assert ch.subscriber_count == 1
    await ch.subscribe()
    assert ch.subscriber_count == 2


async def test_subscriber_removed_when_iterator_is_closed():
    ch = EventChannel()
    sub = await ch.subscribe()
    assert ch.subscriber_count == 1

    await sub.aclose()

    assert ch.subscriber_count == 0


async def test_subscriber_removed_after_channel_close_is_consumed():
    ch = EventChannel()
    sub = await ch.subscribe()
    await ch.close()

    received = [evt async for evt in sub]

    assert received == []
    assert ch.subscriber_count == 0


async def test_publish_after_close_is_silently_ignored():
    ch = EventChannel()
    sub = await ch.subscribe()
    await ch.close()
    # Should not raise
    await ch.publish({"event": "late", "data": {}})
    received = [evt async for evt in sub]
    assert received == []


async def test_close_is_idempotent():
    ch = EventChannel()
    sub = await ch.subscribe()
    await ch.close()
    await ch.close()  # second close shouldn't raise or double-sentinel
    received = [evt async for evt in sub]
    assert received == []
