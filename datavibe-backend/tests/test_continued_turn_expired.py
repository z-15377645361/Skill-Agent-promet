"""POST /api/sessions/{id}/messages — continued turn against an expired platform session.

When the platform has TTL-evicted the session (default 24h idle), ``poll_run``
raises ``httpx.HTTPStatusError`` 404. The backend used to swallow that as
``{"status": "done"}`` and dispatch a continued turn against the dead
``platform_session_id``; the platform then 404s the ``/chat/stream`` POST too,
which surfaces to the user as a misleading "streaming endpoint disabled" error.

The fix: detect the 404 here and fail loud with 410 so the user is told the
session expired (and the frontend can guide them to start a new conversation)
instead of dispatching a doomed turn against a session that no longer exists.
"""

from __future__ import annotations

from unittest.mock import Mock, patch

import httpx
import pytest
from httpx import ASGITransport

from src import main, sessions, streaming
from src.config import resolve_business
from tests.conftest import TMP_DB_PATH  # noqa: F401  -- import-order side effect
from tests.conftest import override_current_user as _override_as

_USER = 1


async def _create_continued_session(user_id: int) -> str:
    """A session that already has a bound (now-expired) platform run."""
    project, skill = resolve_business(None)
    s = await sessions.create_session(
        user_id=user_id,
        topic="hello",
        project_name=project,
        skill_name=skill,
    )
    await sessions.update_session(s.id, platform_session_id="stale-platform-sid")
    return s.id


@pytest.fixture
async def client():
    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://test",
    ) as c:
        yield c


def _platform_404() -> httpx.HTTPStatusError:
    request = httpx.Request("GET", "http://platform/api/v1/sessions/stale-platform-sid")
    response = httpx.Response(404, request=request, text="Session not found")
    return httpx.HTTPStatusError("404", request=request, response=response)


async def test_continued_turn_on_expired_platform_session_returns_410(client):
    _override_as(_USER)
    sid = await _create_continued_session(_USER)
    spawn = Mock()
    with (
        patch("src.api.messages.poll_run", side_effect=_platform_404()),
        patch.object(streaming, "spawn_continued_turn", spawn),
    ):
        resp = await client.post(
            f"/api/sessions/{sid}/messages",
            json={"content": "继续"},
        )
    assert resp.status_code == 410, resp.text
    detail = resp.json()["detail"]
    assert detail["code"] == "platform_session_expired"  # frontend keys on this
    assert (
        detail["message"]
        == "此会话已过期（服务端闲置超时已被清理），无法继续。请新建会话重新开始。"
    )
    # Critically: no turn was dispatched against the dead platform session.
    spawn.assert_not_called()
