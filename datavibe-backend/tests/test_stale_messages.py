"""POST /api/sessions/{id}/messages — optimistic-concurrency (stale-view) guard.

When the client sends ``expected_last_message_id`` that no longer matches the
session's tail message, the send is rejected with 409 ``stale_messages``
carrying the current transcript — the client missed a reply (typically a
dropped SSE ``message`` event; a page reload surfaces it) and must review it
before its message is processed. ``None`` opts out (first message).
"""

from __future__ import annotations

from unittest.mock import patch

import httpx
import pytest
from httpx import ASGITransport

from src import main, sessions, streaming
from src.config import resolve_business
from tests.conftest import TMP_DB_PATH  # noqa: F401  -- import-order side effect
from tests.conftest import override_current_user as _override_as

_USER = 1


async def _create_session(user_id: int) -> str:
    project, skill = resolve_business(None)
    s = await sessions.create_session(
        user_id=user_id,
        topic="hello",
        project_name=project,
        skill_name=skill,
    )
    return s.id


@pytest.fixture
async def client():
    # Stub spawn_first_turn so an accepted send doesn't actually start a
    # streamer — we only exercise the guard that runs before dispatch.
    with patch.object(streaming, "spawn_first_turn", lambda **_: None):
        async with httpx.AsyncClient(
            transport=ASGITransport(app=main.app),
            base_url="http://test",
        ) as c:
            yield c


async def test_stale_expected_id_rejected_with_missed_messages(client):
    _override_as(_USER)
    sid = await _create_session(_USER)
    user_msg = await sessions.add_message(sid, "user", "q1")
    await sessions.add_message(sid, "assistant", "a1")  # the reply the client missed

    # Client still believes the tail is its own prior user message.
    resp = await client.post(
        f"/api/sessions/{sid}/messages",
        json={"content": "q2", "expected_last_message_id": user_msg.id},
    )
    assert resp.status_code == 409, resp.text
    detail = resp.json()["detail"]
    assert detail["code"] == "stale_messages"  # distinct from the in-flight 409
    # The new message was NOT persisted — the send was blocked; the client
    # recovers by refetching the session.
    msgs = await sessions.get_messages(sid)
    assert [m.content for m in msgs] == ["q1", "a1"]


async def test_matching_expected_id_accepted(client):
    _override_as(_USER)
    sid = await _create_session(_USER)
    await sessions.add_message(sid, "user", "q1")
    asst_msg = await sessions.add_message(sid, "assistant", "a1")

    resp = await client.post(
        f"/api/sessions/{sid}/messages",
        json={"content": "q2", "expected_last_message_id": asst_msg.id},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "queued"
    assert body["message_id"]  # id of the just-persisted user message
    msgs = await sessions.get_messages(sid)
    assert [m.content for m in msgs] == ["q1", "a1", "q2"]


async def test_no_expected_id_skips_check(client):
    _override_as(_USER)
    sid = await _create_session(_USER)
    await sessions.add_message(sid, "user", "q1")
    await sessions.add_message(sid, "assistant", "a1")

    # Opt out (no token) → accepted even though the client's view could be stale.
    resp = await client.post(
        f"/api/sessions/{sid}/messages",
        json={"content": "q2"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["message_id"]


async def test_message_responses_carry_id():
    sid = await _create_session(_USER)
    um = await sessions.add_message(sid, "user", "q1")
    # get_messages now surfaces the stable uuid the client uses as its token.
    msgs = await sessions.get_messages(sid)
    assert msgs[0].id == um.id and um.id
