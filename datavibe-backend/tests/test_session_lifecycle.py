"""Tests for session listing + deletion contracts.

Coverage:
- list response is the lightweight shape (no messages / no resources)
- list filters by user_id (cross-user invisible)
- DELETE removes the row (and cascade-deletes messages)
- DELETE 404s on cross-user (existence not leaked)
- DELETE invokes platform cancel for run_id
- DELETE cancels in-process producer task
"""

from __future__ import annotations

from unittest.mock import patch

import httpx
from httpx import ASGITransport

from src import (
    main,
    pubsub,
    sessions,
)
from src.api import sessions as api_sessions

# Shared DB path + auth-bypass override come from tests/conftest.py.
from tests.conftest import override_current_user as _override_as

_USER_A = 1
_USER_B = 2


# ---------------------------------------------------------------------------
# GET /api/sessions — list shape
# ---------------------------------------------------------------------------


async def test_list_returns_only_metadata():
    """Verify the N+1 fix: list response has empty messages/resources arrays
    so the endpoint does O(1) DB queries regardless of per-session size."""
    s = await sessions.create_session(
        user_id=_USER_A,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    # Add some messages — they should NOT come back from the list endpoint.
    await sessions.add_message(s.id, "user", "hello")
    await sessions.add_message(s.id, "assistant", "hi")
    _override_as(_USER_A)

    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://test",
    ) as client:
        resp = await client.get("/api/sessions")

    assert resp.status_code == 200
    body = resp.json()
    rows = body["sessions"]
    assert body["next_cursor"] is None  # only one row, page not full
    assert len(rows) == 1
    assert rows[0]["session_id"] == s.id
    assert rows[0]["messages"] == []
    assert rows[0]["resources"] == []
    assert "created_at" in rows[0]
    assert "updated_at" in rows[0]
    # Public response intentionally omits platform implementation details:
    # project_name / skill_name / run_id are backend-internal mappings.
    assert "project_name" not in rows[0]
    assert "skill_name" not in rows[0]
    assert "run_id" not in rows[0]


async def test_create_session_omits_project_skill_in_response():
    """Public create response carries only id+title; project/skill stay
    backend-internal (mapped from optional ``business``)."""
    _override_as(_USER_A)

    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://test",
    ) as client:
        resp = await client.post(
            "/api/sessions",
            json={"topic": "hello"},
            headers={"origin": "http://localhost:3000"},
        )

    assert resp.status_code == 201
    body = resp.json()
    assert "session_id" in body
    assert "title" in body
    assert "project_name" not in body
    assert "skill_name" not in body


async def test_create_session_unknown_business_400():
    """Sending an unmapped ``business`` id is a client error."""
    _override_as(_USER_A)

    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://test",
    ) as client:
        resp = await client.post(
            "/api/sessions",
            json={"topic": "x", "business": "no_such_business"},
            headers={"origin": "http://localhost:3000"},
        )

    assert resp.status_code == 400


async def test_list_filters_by_user():
    """User A should not see User B's sessions."""
    a_session = await sessions.create_session(
        user_id=_USER_A,
        topic="a-topic",
        project_name="datavibe",
        skill_name="datavibe",
    )
    await sessions.create_session(
        user_id=_USER_B,
        topic="b-topic",
        project_name="datavibe",
        skill_name="datavibe",
    )
    _override_as(_USER_A)

    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://test",
    ) as client:
        resp = await client.get("/api/sessions")

    body = resp.json()
    rows = body["sessions"]
    assert len(rows) == 1
    assert rows[0]["session_id"] == a_session.id


# ---------------------------------------------------------------------------
# Cursor pagination
# ---------------------------------------------------------------------------


async def test_list_returns_full_page_with_next_cursor():
    """When the page is exactly ``limit`` rows full, ``next_cursor``
    must be the last row's ``updated_at`` so the client can fetch the
    next page. This is the only signal that more rows exist."""
    # Create 5 sessions with ascending updated_at.
    created = []
    for _ in range(5):
        s = await sessions.create_session(
            user_id=_USER_A,
            topic="t",
            project_name="datavibe",
            skill_name="datavibe",
        )
        created.append(s)
    _override_as(_USER_A)

    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://test",
    ) as client:
        resp = await client.get("/api/sessions?limit=3")

    body = resp.json()
    assert len(body["sessions"]) == 3
    # Cursor is the last item's updated_at (page boundary).
    # Both sides are ISO strings but may differ in timezone suffix
    # (wire cursor uses +08:00, raw model uses Z) — compare just
    # the date/time portion to second precision, which is what the
    # cursor semantically represents.
    cursor_ts = body["next_cursor"][:19]
    last_ts = body["sessions"][-1]["updated_at"][:19]
    assert cursor_ts == last_ts


async def test_list_pagination_walks_full_history():
    """Consecutive pages with a cursor return distinct, complete,
    in-order results — no duplicates, no skipped rows. (Strict
    less-than on the boundary means the cursor row itself doesn't
    reappear on the next page.)

    End-of-data detection: ``next_cursor`` is null only when the page
    returned fewer rows than ``limit``. A page that's exactly full
    might still have more rows, so its cursor is non-null and the
    client must fetch once more — that follow-up either returns an
    empty page (with cursor=null) or a partial page (with cursor=null).
    Either way the client stops on cursor=null.
    """
    for _ in range(4):
        await sessions.create_session(
            user_id=_USER_A,
            topic="t",
            project_name="datavibe",
            skill_name="datavibe",
        )
    _override_as(_USER_A)

    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://test",
    ) as client:
        page1 = (await client.get("/api/sessions?limit=2")).json()
        c1 = page1["next_cursor"]
        assert c1 is not None
        page2 = (await client.get(f"/api/sessions?limit=2&before={c1}")).json()
        # page2 is full too (rows 3 + 4) so its cursor is set; client
        # must follow once more before knowing it's done.
        c2 = page2["next_cursor"]
        assert c2 is not None
        page3 = (await client.get(f"/api/sessions?limit=2&before={c2}")).json()

    page1_ids = [r["session_id"] for r in page1["sessions"]]
    page2_ids = [r["session_id"] for r in page2["sessions"]]
    page3_ids = [r["session_id"] for r in page3["sessions"]]
    # No overlap across pages; total covers all 4 rows.
    assert set(page1_ids).isdisjoint(set(page2_ids))
    assert set(page1_ids + page2_ids).isdisjoint(set(page3_ids))
    assert len(page1_ids) + len(page2_ids) + len(page3_ids) == 4
    # Empty third page → cursor=null is the stop signal.
    assert page3["sessions"] == []
    assert page3["next_cursor"] is None


async def test_list_pagination_handles_z_or_offset_cursor():
    """Cursor sent by client may carry the ``Z`` UTC suffix (pydantic
    wire format) or the ``+00:00`` form. Both must walk the rows the
    same way — without normalization, the lex comparison of ``Z``
    against the stored ``+08:00`` string would skip or duplicate the
    boundary row."""
    rows = []
    for _ in range(3):
        rows.append(
            await sessions.create_session(
                user_id=_USER_A,
                topic="t",
                project_name="datavibe",
                skill_name="datavibe",
            )
        )
    _override_as(_USER_A)

    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://test",
    ) as client:
        page1 = (await client.get("/api/sessions?limit=2")).json()
        cst_cursor = page1["next_cursor"]
        assert cst_cursor.endswith("+08:00")
        # Same value with the +00:00 suffix (UTC form the client may send).
        offset_cursor = cst_cursor[:-6] + "+00:00"
        # Either form must produce the SAME single remaining row.
        cst_page2 = (await client.get(f"/api/sessions?limit=2&before={cst_cursor}")).json()
        offset_page2 = (await client.get(f"/api/sessions?limit=2&before={offset_cursor}")).json()

    cst_ids = [r["session_id"] for r in cst_page2["sessions"]]
    offset_ids = [r["session_id"] for r in offset_page2["sessions"]]
    assert cst_ids == offset_ids, "CST and +00:00 cursors must paginate identically"
    assert len(cst_ids) == 1  # only one row left after page1's two


async def test_list_limit_clamps_to_max():
    """Out-of-range limit values are 422'd by FastAPI before the route
    body runs — operators can't accidentally pull a 50,000-row dump."""
    _override_as(_USER_A)
    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://test",
    ) as client:
        too_big = await client.get("/api/sessions?limit=999")
        too_small = await client.get("/api/sessions?limit=0")
    assert too_big.status_code == 422
    assert too_small.status_code == 422


# ---------------------------------------------------------------------------
# DELETE /api/sessions/{id}
# ---------------------------------------------------------------------------


async def test_delete_removes_row_and_cascades_messages():
    s = await sessions.create_session(
        user_id=_USER_A,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    await sessions.add_message(s.id, "user", "hi")
    _override_as(_USER_A)

    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://test",
    ) as client:
        resp = await client.delete(f"/api/sessions/{s.id}")

    assert resp.status_code == 204
    assert await sessions.get_session(s.id) is None
    # Messages are cascade-deleted by the FK ON DELETE CASCADE.
    assert await sessions.get_messages(s.id) == []


async def test_delete_404_for_cross_user():
    """Cross-user DELETE must return 404, not 403, so existence isn't leaked."""
    s = await sessions.create_session(
        user_id=_USER_A,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    _override_as(_USER_B)

    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://test",
    ) as client:
        resp = await client.delete(f"/api/sessions/{s.id}")

    assert resp.status_code == 404
    # Row still exists for the real owner.
    assert await sessions.get_session(s.id) is not None


async def test_delete_calls_platform_cancel_when_run_id_set():
    s = await sessions.create_session(
        user_id=_USER_A,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    await sessions.update_session(s.id, platform_session_id="platform-run-99")
    _override_as(_USER_A)

    cancelled_calls: list[str] = []

    async def fake_cancel(run_id: str) -> bool:
        cancelled_calls.append(run_id)
        return True

    with patch.object(api_sessions, "cancel_run", fake_cancel):
        async with httpx.AsyncClient(
            transport=ASGITransport(app=main.app),
            base_url="http://test",
        ) as client:
            resp = await client.delete(f"/api/sessions/{s.id}")

    assert resp.status_code == 204
    assert cancelled_calls == ["platform-run-99"]


async def test_delete_skips_platform_cancel_when_no_run_id():
    """A never-started session has no platform side; cancel_run must not run."""
    s = await sessions.create_session(
        user_id=_USER_A,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    _override_as(_USER_A)

    async def boom(run_id: str) -> bool:
        raise AssertionError("cancel_run should not be called for run_id=None")

    with patch.object(api_sessions, "cancel_run", boom):
        async with httpx.AsyncClient(
            transport=ASGITransport(app=main.app),
            base_url="http://test",
        ) as client:
            resp = await client.delete(f"/api/sessions/{s.id}")

    assert resp.status_code == 204


async def test_interrupt_proxies_to_platform_when_run_id_set():
    s = await sessions.create_session(
        user_id=_USER_A,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    await sessions.update_session(s.id, platform_session_id="platform-run-int")
    _override_as(_USER_A)

    calls: list[str] = []

    async def fake_interrupt(run_id: str) -> dict:
        calls.append(run_id)
        return {"client_interrupted": True, "task_cancelled": True}

    with patch.object(api_sessions, "interrupt_run", fake_interrupt):
        async with httpx.AsyncClient(
            transport=ASGITransport(app=main.app),
            base_url="http://test",
        ) as client:
            resp = await client.post(f"/api/sessions/{s.id}/interrupt")

    assert resp.status_code == 204
    assert calls == ["platform-run-int"]
    # Session row must still exist — interrupt doesn't delete.
    assert await sessions.get_session(s.id) is not None


async def test_interrupt_skips_platform_when_no_run_id():
    """A never-started session has no platform turn; interrupt_run must not run."""
    s = await sessions.create_session(
        user_id=_USER_A,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    _override_as(_USER_A)

    async def boom(run_id: str) -> dict:
        raise AssertionError("interrupt_run should not be called for run_id=None")

    with patch.object(api_sessions, "interrupt_run", boom):
        async with httpx.AsyncClient(
            transport=ASGITransport(app=main.app),
            base_url="http://test",
        ) as client:
            resp = await client.post(f"/api/sessions/{s.id}/interrupt")

    assert resp.status_code == 204


async def test_interrupt_404_for_cross_user():
    s = await sessions.create_session(
        user_id=_USER_A,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    await sessions.update_session(s.id, platform_session_id="run-x")
    _override_as(_USER_B)

    async def boom(run_id: str) -> dict:
        raise AssertionError("interrupt_run must not run for cross-user request")

    with patch.object(api_sessions, "interrupt_run", boom):
        async with httpx.AsyncClient(
            transport=ASGITransport(app=main.app),
            base_url="http://test",
        ) as client:
            resp = await client.post(f"/api/sessions/{s.id}/interrupt")

    assert resp.status_code == 404


async def test_interrupt_502_when_platform_unreachable():
    s = await sessions.create_session(
        user_id=_USER_A,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    await sessions.update_session(s.id, platform_session_id="run-x")
    _override_as(_USER_A)

    async def fail_interrupt(run_id: str) -> dict:
        raise httpx.ConnectError("platform unreachable")

    with patch.object(api_sessions, "interrupt_run", fail_interrupt):
        async with httpx.AsyncClient(
            transport=ASGITransport(app=main.app),
            base_url="http://test",
        ) as client:
            resp = await client.post(f"/api/sessions/{s.id}/interrupt")

    assert resp.status_code == 502
    # Session is untouched — user can retry.
    assert await sessions.get_session(s.id) is not None


async def test_interrupt_platform_404_is_noop_not_502():
    """A platform 404 (no such run / nothing in-flight to cancel) is benign for
    a stop button — return 204 noop, NOT 502. Regression: the handler used to
    lump the 404 into the generic httpx.HTTPError catch and surface a 502."""
    s = await sessions.create_session(
        user_id=_USER_A,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    await sessions.update_session(s.id, platform_session_id="run-gone")
    _override_as(_USER_A)

    async def not_found(run_id: str) -> dict:
        req = httpx.Request("POST", "http://platform/interrupt")
        resp = httpx.Response(404, request=req, text="Session not found")
        raise httpx.HTTPStatusError("404 Not Found", request=req, response=resp)

    with patch.object(api_sessions, "interrupt_run", not_found):
        async with httpx.AsyncClient(
            transport=ASGITransport(app=main.app),
            base_url="http://test",
        ) as client:
            resp = await client.post(f"/api/sessions/{s.id}/interrupt")

    assert resp.status_code == 204  # noop, not 502
    assert await sessions.get_session(s.id) is not None


async def test_delete_swallows_platform_cancel_failure():
    """Platform cancel is best-effort: if it fails the DB row is still removed."""
    s = await sessions.create_session(
        user_id=_USER_A,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    await sessions.update_session(s.id, platform_session_id="run-x")
    _override_as(_USER_A)

    async def fail_cancel(run_id: str) -> bool:
        raise httpx.ConnectError("platform unreachable")

    with patch.object(api_sessions, "cancel_run", fail_cancel):
        async with httpx.AsyncClient(
            transport=ASGITransport(app=main.app),
            base_url="http://test",
        ) as client:
            resp = await client.delete(f"/api/sessions/{s.id}")

    assert resp.status_code == 204
    assert await sessions.get_session(s.id) is None


# ---------------------------------------------------------------------------
# PATCH /api/sessions/{id} — Library bin toggle (is_archived)
# ---------------------------------------------------------------------------
#
# Pinned 2026-05-11. The 存档到 Library button used to flip a localStorage
# field only — cross-device + post-cache-clear archives silently vanished.
# Migration v4 adds the column; this endpoint exposes a PATCH to toggle it.


async def test_patch_archives_session():
    """PATCH with ``is_archived: true`` persists the flag and surfaces it
    on subsequent GETs."""
    s = await sessions.create_session(
        user_id=_USER_A,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    _override_as(_USER_A)

    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://test",
    ) as client:
        resp = await client.patch(
            f"/api/sessions/{s.id}",
            json={"is_archived": True},
        )

    assert resp.status_code == 200
    body = resp.json()
    assert body["is_archived"] is True
    reread = await sessions.get_session(s.id, user_id=_USER_A)
    assert reread is not None
    assert reread.is_archived is True


async def test_patch_unarchives_session():
    """PATCH with ``is_archived: false`` reverses a previous archive —
    keeps the toggle symmetric so the API doesn't bake in a one-way bin."""
    s = await sessions.create_session(
        user_id=_USER_A,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    await sessions.update_session(s.id, is_archived=True)
    _override_as(_USER_A)

    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://test",
    ) as client:
        resp = await client.patch(
            f"/api/sessions/{s.id}",
            json={"is_archived": False},
        )

    assert resp.status_code == 200
    assert resp.json()["is_archived"] is False
    reread = await sessions.get_session(s.id, user_id=_USER_A)
    assert reread is not None
    assert reread.is_archived is False


async def test_patch_404_for_cross_user():
    """Cross-user PATCH returns 404, not 403 — mirrors GET/DELETE so the
    presence of a session can't be probed by other users."""
    s = await sessions.create_session(
        user_id=_USER_A,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    _override_as(_USER_B)

    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://test",
    ) as client:
        resp = await client.patch(
            f"/api/sessions/{s.id}",
            json={"is_archived": True},
        )

    assert resp.status_code == 404
    reread = await sessions.get_session(s.id, user_id=_USER_A)
    assert reread is not None
    assert reread.is_archived is False


async def test_patch_empty_body_returns_current_state():
    """Empty PATCH body is a no-op but still returns the row's current
    shape so the client can reconcile against authoritative data."""
    s = await sessions.create_session(
        user_id=_USER_A,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    await sessions.update_session(s.id, is_archived=True)
    _override_as(_USER_A)

    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://test",
    ) as client:
        resp = await client.patch(f"/api/sessions/{s.id}", json={})

    assert resp.status_code == 200
    assert resp.json()["is_archived"] is True


async def test_list_surfaces_is_archived():
    """The list endpoint must include ``is_archived`` so the sidebar can
    split active vs Library without an extra round-trip."""
    s_active = await sessions.create_session(
        user_id=_USER_A,
        topic="active",
        project_name="datavibe",
        skill_name="datavibe",
    )
    s_arch = await sessions.create_session(
        user_id=_USER_A,
        topic="archived",
        project_name="datavibe",
        skill_name="datavibe",
    )
    await sessions.update_session(s_arch.id, is_archived=True)
    _override_as(_USER_A)

    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://test",
    ) as client:
        resp = await client.get("/api/sessions")

    assert resp.status_code == 200
    by_id = {row["session_id"]: row for row in resp.json()["sessions"]}
    assert by_id[s_active.id]["is_archived"] is False
    assert by_id[s_arch.id]["is_archived"] is True


# ---------------------------------------------------------------------------
# Cross-user 404 coverage for the remaining endpoints
# ---------------------------------------------------------------------------
#
# Pinned 2026-05-11. The original suite covered GET / DELETE / PATCH +
# GET resources, but POST /messages, GET /stream, and GET /thinking were
# uncovered. Each of these endpoints calls ``get_session(user_id=...)``
# before doing anything dangerous (writing a message, opening an SSE
# stream, subscribing to the reasoning pubsub). These tests pin that
# contract so a future refactor can't silently drop the ownership check.


async def test_send_message_404_for_cross_user():
    """POST /api/sessions/{id}/messages — cross-user must NOT write to
    another user's transcript. Returns 404 (same shape as GET) so
    existence isn't leaked through this endpoint either."""
    s = await sessions.create_session(
        user_id=_USER_A,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    _override_as(_USER_B)

    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://test",
    ) as client:
        resp = await client.post(
            f"/api/sessions/{s.id}/messages",
            json={"content": "trying to write to someone else's session"},
        )

    assert resp.status_code == 404
    # And no message landed in the real owner's session.
    msgs = await sessions.get_messages(s.id)
    assert msgs == []


async def test_main_stream_404_for_cross_user():
    """GET /api/sessions/{id}/stream — cross-user must NOT subscribe to
    the pubsub topic of someone else's session. The endpoint's
    ``get_session`` check must fail BEFORE pubsub.subscribe is called."""
    s = await sessions.create_session(
        user_id=_USER_A,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    _override_as(_USER_B)

    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://test",
    ) as client:
        # Use a short timeout — 404 should land before any SSE setup.
        resp = await client.get(f"/api/sessions/{s.id}/stream", timeout=2.0)

    assert resp.status_code == 404
    # Confirm we did NOT leave a stray subscriber on the cross-user's
    # session topic. ``_subscribers`` is the in-process registry; a
    # rejected request must not have made it past the auth gate.
    assert s.id not in pubsub._subscribers


async def test_thinking_stream_404_for_cross_user():
    """GET /api/sessions/{id}/thinking — cross-user must NOT receive
    reasoning chunks from someone else's in-flight turn. Mirrors the
    main /stream check."""
    s = await sessions.create_session(
        user_id=_USER_A,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    # Stand up an inflight state on USER_A's session so the endpoint
    # would otherwise have something to stream — proves the auth gate
    # rejects BEFORE buffer dump or pubsub subscribe.
    from src import streaming as _streaming

    state = _streaming._TurnState()
    state.thinking_buffer.extend(["secret reasoning chunk"])
    _streaming._register_inflight(s.id, state)
    try:
        _override_as(_USER_B)

        async with httpx.AsyncClient(
            transport=ASGITransport(app=main.app),
            base_url="http://test",
        ) as client:
            resp = await client.get(
                f"/api/sessions/{s.id}/thinking",
                timeout=2.0,
            )

        assert resp.status_code == 404
        # And no stray subscriber on the thinking topic.
        from src.streaming import thinking_topic

        assert thinking_topic(s.id) not in pubsub._subscribers
    finally:
        _streaming._unregister_inflight(s.id, state)
