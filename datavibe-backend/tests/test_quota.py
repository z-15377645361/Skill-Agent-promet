"""Per-user lifetime report quota.

Coverage:
- ``POST /api/sessions`` rejects with 403 once the user hits the cap.
- Deletion of finished sessions does NOT free quota (cumulative).
- ``bump_user_completed_count`` UPSERTs cleanly (new user → row created).
- Quota is per-user; user A hitting the cap doesn't affect user B.
- The streamer's ``state`` event handler bumps the counter on the first
  ``is_final=true`` transition and is idempotent against re-emission.
"""

from __future__ import annotations

import httpx
from httpx import ASGITransport

from src import (
    main,
    sessions,
    streaming,
)
from tests.conftest import override_current_user as _override_as

_USER_A = 11
_USER_B = 22


async def _mark_finished_and_confirm(session_id: str) -> None:
    """Persist ``is_final=true`` via the same code path the streamer
    uses. In the new design (v9+) the quota bump happens only when the
    user explicitly confirms done (``confirm_done``), so this helper
    bumps the counter as well — matching the old ``translate_platform_frame``
    bump semantics for test compatibility."""
    state = streaming._TurnState()
    frame = {
        "event": "state",
        "data": {
            "stage_id": "final",
            "status": "completed",
            "is_final": True,
        },
    }
    await streaming.translate_platform_frame(
        frame,
        session_id,
        "run-x",
        state,
    )
    # Trigger the quota bump via confirm (same as the old bump-on-is_final edge).
    session = await sessions.get_session(session_id)
    assert session is not None
    await sessions.confirm_done(session_id, user_id=session.user_id)


async def test_quota_rejects_after_three_completions():
    """Three finished sessions → fourth POST gets 403."""
    for _ in range(3):
        s = await sessions.create_session(
            user_id=_USER_A,
            topic="t",
            project_name="datavibe",
            skill_name="datavibe",
        )
        await _mark_finished_and_confirm(s.id)
    assert await sessions.get_user_completed_count(user_id=_USER_A) == 3

    _override_as(_USER_A)
    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://test",
    ) as client:
        resp = await client.post("/api/sessions", json={"topic": "fourth"})
    assert resp.status_code == 403
    assert "上限" in resp.json().get("detail", "")


async def test_quota_persists_across_deletions():
    """Cumulative semantics: deleting all three finished sessions must
    NOT restore quota (the user already consumed the slots)."""
    finished_ids = []
    for _ in range(3):
        s = await sessions.create_session(
            user_id=_USER_A,
            topic="t",
            project_name="datavibe",
            skill_name="datavibe",
        )
        await _mark_finished_and_confirm(s.id)
        finished_ids.append(s.id)

    # Delete all three.
    for sid in finished_ids:
        await sessions.delete_session(sid, user_id=_USER_A)

    # Counter is still 3, not 0.
    assert await sessions.get_user_completed_count(user_id=_USER_A) == 3

    _override_as(_USER_A)
    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://test",
    ) as client:
        resp = await client.post("/api/sessions", json={"topic": "after-purge"})
    assert resp.status_code == 403


async def test_quota_isolates_users():
    """User A maxing out their quota must NOT block user B from
    creating new sessions — quota is per-user."""
    for _ in range(3):
        s = await sessions.create_session(
            user_id=_USER_A,
            topic="t",
            project_name="datavibe",
            skill_name="datavibe",
        )
        await _mark_finished_and_confirm(s.id)

    assert await sessions.get_user_completed_count(user_id=_USER_A) == 3
    assert await sessions.get_user_completed_count(user_id=_USER_B) == 0

    _override_as(_USER_B)
    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://test",
    ) as client:
        resp = await client.post("/api/sessions", json={"topic": "user B's first"})
    assert resp.status_code == 201


async def test_quota_in_flight_sessions_do_not_count():
    """A session that never finished (no ``is_final=true``) must NOT
    count toward the quota — the user could otherwise be blocked
    after three crashes / abandoned drafts."""
    for _ in range(3):
        await sessions.create_session(
            user_id=_USER_A,
            topic="t",
            project_name="datavibe",
            skill_name="datavibe",
        )
    # None of them are finished → counter is 0.
    assert await sessions.get_user_completed_count(user_id=_USER_A) == 0

    _override_as(_USER_A)
    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://test",
    ) as client:
        resp = await client.post("/api/sessions", json={"topic": "fourth in-flight"})
    assert resp.status_code == 201


async def test_streamer_bump_is_idempotent_on_re_emitted_is_final():
    """The platform sometimes re-emits the final ``state`` event (e.g.
    a brief reconnect during the same turn). The counter must NOT
    double-count: a session that's ALREADY ``is_final=true`` in the DB
    is a no-op on bump detection."""
    s = await sessions.create_session(
        user_id=_USER_A,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    await _mark_finished_and_confirm(s.id)
    assert await sessions.get_user_completed_count(user_id=_USER_A) == 1

    # Re-emit the same final state.
    await _mark_finished_and_confirm(s.id)
    assert await sessions.get_user_completed_count(user_id=_USER_A) == 1


async def test_bump_creates_row_for_new_user():
    """``bump_user_completed_count`` UPSERTs — first call for a user
    creates the row, subsequent calls increment."""
    assert await sessions.get_user_completed_count(user_id=999) == 0
    total = await sessions.bump_user_completed_count(user_id=999)
    assert total == 1
    total = await sessions.bump_user_completed_count(user_id=999)
    assert total == 2
    assert await sessions.get_user_completed_count(user_id=999) == 2


async def test_env_override_changes_cap(monkeypatch):
    """``DATAVIBE_REPORTS_PER_USER`` is env-driven so ops can tune
    per-environment (e.g. demo accounts get a higher cap). Override to
    1 and confirm the second create gets rejected."""
    # The cap is read at import time into ``api.sessions``; patch the
    # already-imported value directly so the test doesn't need a reload
    # dance.
    from src.api import sessions as api_sessions

    monkeypatch.setattr(api_sessions, "DATAVIBE_REPORTS_PER_USER", 1)

    s = await sessions.create_session(
        user_id=_USER_A,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    await _mark_finished_and_confirm(s.id)

    _override_as(_USER_A)
    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://test",
    ) as client:
        resp = await client.post("/api/sessions", json={"topic": "second under cap=1"})
    assert resp.status_code == 403
    assert "1" in resp.json()["detail"]
