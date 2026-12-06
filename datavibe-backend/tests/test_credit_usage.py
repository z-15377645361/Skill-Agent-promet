"""Credit-quota usage tracking — user-facing concept layer over raw tokens.

Tokens are still accumulated internally (per migration v6, in
``sessions.cumulative_tokens`` and ``user_quota.cumulative_tokens``) so we
can swap or replace the credit concept later without losing data. But the
API surface only ever exposes ``credit_used_percentage``.

Covers:
- ``credit_used_percentage`` math: clamping (≤0%, ≥100%), rounding to 2dp,
  divide-by-zero guard when CREDITS_PER_USER or TOKENS_PER_CREDIT is 0.
- DB tracking still works (tokens accumulate per session + per user).
- ``GET /sso/auth/me`` exposes ``credit_used_percentage`` and NOT raw tokens.
- ``GET /api/sessions/{id}`` does NOT leak the internal token field.
- SSE ``request_end`` frame triggers a ``credit_status`` broadcast carrying
  only the percentage (no token breakdown).
"""

from __future__ import annotations

import json
from datetime import UTC

import httpx
from httpx import ASGITransport

from src import config, credit, main, sessions, streaming
from tests.conftest import override_current_user

_USER = 101


async def _new_session(user_id: int) -> str:
    sess = await sessions.create_session(
        user_id=user_id,
        topic="x",
        project_name="datavibe",
        skill_name="datavibe",
    )
    return sess.id


# ---------------------------------------------------------------------------
# credit_used_percentage — pure math
# ---------------------------------------------------------------------------


def test_credit_percentage_zero_usage_is_zero():
    assert credit.credit_used_percentage(0) == 0.0


def test_credit_percentage_half_quota():
    """At default 5 credits × 1M tokens = 5M total. 2.5M used = 50%."""
    used = (credit._total_quota_tokens()) // 2
    assert credit.credit_used_percentage(used) == 50.0


def test_credit_percentage_rounds_to_two_decimals():
    """Wire format matches the UI's ``已使用 90.25%`` rendering."""
    total = credit._total_quota_tokens()
    used = int(total * 0.9025)  # 90.25%
    assert credit.credit_used_percentage(used) == 90.25


def test_credit_percentage_saturates_at_100():
    """Going over quota shows 100%, not 150% — "已用完" is the model, not
    overflow."""
    total = credit._total_quota_tokens()
    assert credit.credit_used_percentage(total * 2) == 100.0


def test_credit_percentage_negative_safe():
    """Defensive: stale data could feed a negative; never return <0."""
    assert credit.credit_used_percentage(-1000) == 0.0


def test_credit_percentage_zero_quota_returns_zero(monkeypatch):
    """Misconfigured deployment (CREDITS_PER_USER=0) shouldn't divide-by-zero."""
    monkeypatch.setattr(config, "CREDITS_PER_USER", 0)
    monkeypatch.setattr(credit, "CREDITS_PER_USER", 0)
    assert credit.credit_used_percentage(123456) == 0.0


async def test_get_user_credit_used_percentage_reads_db():
    sid = await _new_session(_USER)
    # Use exactly 25% of quota.
    total = credit._total_quota_tokens()
    await sessions.bump_session_and_user_tokens(
        session_id=sid,
        tokens=total // 4,
    )
    assert await credit.get_user_credit_used_percentage(user_id=_USER) == 25.0


# ---------------------------------------------------------------------------
# Internal token tracking still works (unchanged) — guard against accidental
# removal of the DB-side accounting when refactoring the concept layer.
# ---------------------------------------------------------------------------


async def test_internal_token_tracking_still_accumulates():
    sid = await _new_session(_USER)
    await sessions.bump_session_and_user_tokens(session_id=sid, tokens=300)
    await sessions.bump_session_and_user_tokens(session_id=sid, tokens=200)
    sess = await sessions.get_session(sid)
    assert sess is not None and sess.cumulative_tokens == 500
    assert await sessions.get_user_cumulative_tokens(user_id=_USER) == 500


async def test_user_lifetime_survives_session_deletion():
    sid = await _new_session(_USER)
    await sessions.bump_session_and_user_tokens(session_id=sid, tokens=1000)
    await sessions.delete_session(sid, user_id=_USER)
    assert await sessions.get_user_cumulative_tokens(user_id=_USER) == 1000


# ---------------------------------------------------------------------------
# /sso/auth/me — exposes credit_used_percentage, NOT raw tokens
# ---------------------------------------------------------------------------


async def test_auth_me_returns_credit_percentage_not_tokens():
    sid = await _new_session(_USER)
    total = credit._total_quota_tokens()
    await sessions.bump_session_and_user_tokens(
        session_id=sid,
        tokens=int(total * 0.1234),
    )

    override_current_user(_USER)
    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://t",
    ) as client:
        resp = await client.get("/sso/auth/me")
    assert resp.status_code == 200
    body = resp.json()
    assert body["credit_used_percentage"] == 12.34
    # Critical: NO raw-token field bleeds out via /sso/auth/me.
    assert "cumulative_tokens" not in body
    assert "tokens" not in body  # belt-and-braces — any *token field forbidden


async def test_auth_me_new_user_returns_zero_percentage():
    override_current_user(_USER)
    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://t",
    ) as client:
        resp = await client.get("/sso/auth/me")
    body = resp.json()
    assert body["credit_used_percentage"] == 0.0
    assert "cumulative_tokens" not in body


# ---------------------------------------------------------------------------
# Session-level serialization — ConversationSession's cumulative_tokens
# is internal-only; model_dump() (used by FastAPI) must drop it.
# ---------------------------------------------------------------------------


def test_conversation_session_dump_omits_cumulative_tokens():
    from datetime import datetime

    from src.models import ConversationSession

    sess = ConversationSession(
        id="x",
        user_id=1,
        title="t",
        topic="t",
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
        cumulative_tokens=12345,
    )
    dumped = sess.model_dump()
    assert "cumulative_tokens" not in dumped, (
        "raw token figure must NEVER appear in API payloads — "
        "see src/credit module for the concept layer"
    )


# ---------------------------------------------------------------------------
# SSE request_end → credit_status broadcast (no raw tokens to the wire)
# ---------------------------------------------------------------------------


async def test_request_end_event_broadcasts_credit_status_without_tokens(monkeypatch):
    sid = await _new_session(_USER)
    broadcasts: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        streaming.pubsub,
        "broadcast",
        lambda session_id, payload: broadcasts.append((session_id, payload)),
    )

    # Make the math deterministic: 2.5M tokens (half quota) → 50%.
    half = credit._total_quota_tokens() // 2
    state = streaming._TurnState()
    await streaming.translate_platform_frame(
        frame={
            "event": "request_end",
            "data": {
                "total_tokens": {
                    "total": half,
                    "llm_tokens": half - 1000,
                    "online_search_tokens": 1000,
                }
            },
        },
        session_id=sid,
        run_id="run-1",
        state=state,
    )

    # Internal accounting still bumped (tokens are tracked server-side).
    assert await sessions.get_user_cumulative_tokens(user_id=_USER) == half

    matching = [
        payload
        for (sid_, payload) in broadcasts
        if sid_ == sid and isinstance(payload, dict) and payload.get("event") == "credit_status"
    ]
    assert matching, f"expected credit_status broadcast, got {broadcasts}"

    body = json.loads(matching[0]["data"])
    assert body == {"credit_used_percentage": 50.0}, (
        "credit_status payload must carry ONLY the percentage — no token "
        f"fields, no breakdown. Got: {body}"
    )
    # And no token-bearing event slipped through alongside.
    assert not any(
        isinstance(p, dict) and p.get("event") in ("tokens_used", "token_usage")
        for _, p in broadcasts
    )


async def test_is_user_over_quota_at_boundary():
    """At exactly the cap (>=, not >) the gate flips — same as
    DATAVIBE_REPORTS_PER_USER's ``>=`` semantics."""
    sid = await _new_session(_USER)
    total = credit._total_quota_tokens()
    await sessions.bump_session_and_user_tokens(session_id=sid, tokens=total - 1)
    assert await credit.is_user_over_quota(user_id=_USER) is False
    await sessions.bump_session_and_user_tokens(session_id=sid, tokens=1)
    assert await credit.is_user_over_quota(user_id=_USER) is True


async def test_post_messages_returns_402_when_over_quota(monkeypatch):
    """POST /api/sessions/{id}/messages must refuse with 402 + clear
    detail message once the user is over their credit pool."""
    sid = await _new_session(_USER)
    # Burn exactly the quota.
    await sessions.bump_session_and_user_tokens(
        session_id=sid,
        tokens=credit._total_quota_tokens(),
    )
    override_current_user(_USER)
    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://t",
    ) as client:
        resp = await client.post(
            f"/api/sessions/{sid}/messages",
            json={"content": "hi"},
        )
    assert resp.status_code == 402, (
        f"expected 402 Payment Required, got {resp.status_code}: {resp.text}"
    )
    assert "余额不足" in resp.json()["detail"]


async def test_post_messages_passes_when_under_quota(monkeypatch):
    """Sanity: when the user is still in budget, the gate doesn't block.
    We don't drive the whole platform round-trip — just check the
    response is NOT 402 (other failures like 500 from the unmocked
    platform are OK; they're a different layer)."""
    sid = await _new_session(_USER)
    # Use 1% of quota — well under cap.
    await sessions.bump_session_and_user_tokens(
        session_id=sid,
        tokens=credit._total_quota_tokens() // 100,
    )

    # spawn_first_turn is a sync function that internally schedules a
    # background task; stub as sync no-op to match the real signature.
    def fake_spawn(**_kwargs):
        return None

    from src import streaming as streaming_mod

    monkeypatch.setattr(streaming_mod, "spawn_first_turn", fake_spawn)
    override_current_user(_USER)
    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://t",
    ) as client:
        resp = await client.post(
            f"/api/sessions/{sid}/messages",
            json={"content": "hi"},
        )
    assert resp.status_code != 402, (
        f"under-quota request must not be rejected as 402; got {resp.status_code}"
    )


async def test_post_sessions_returns_402_when_over_quota():
    """POST /api/sessions (create) must also gate on credit quota."""
    # Set up a quota row directly without a session (simulates user who
    # already used everything in past sessions, then tries to start a new one).
    seed_sid = await _new_session(_USER)
    await sessions.bump_session_and_user_tokens(
        session_id=seed_sid,
        tokens=credit._total_quota_tokens(),
    )
    override_current_user(_USER)
    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://t",
    ) as client:
        resp = await client.post("/api/sessions", json={"topic": "new"})
    assert resp.status_code == 402
    assert "余额不足" in resp.json()["detail"]


# ---------------------------------------------------------------------------
# Per-user quota overrides (migration v12) — credit_limit_tokens / reports_limit
# on user_quota, NULL = fall back to the global default.
# ---------------------------------------------------------------------------


async def _set_quota_override(
    user_id: int,
    *,
    credit_limit_tokens=None,
    reports_limit=None,
    completed_count=0,
) -> None:
    """Upsert a user_quota row with explicit override columns (manual-SQL path)."""
    async with sessions._connect() as db:
        await db.execute(
            """
            INSERT INTO user_quota
                (user_id, completed_count, credit_limit_tokens, reports_limit)
                VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                completed_count     = excluded.completed_count,
                credit_limit_tokens = excluded.credit_limit_tokens,
                reports_limit       = excluded.reports_limit
            """,
            (user_id, completed_count, credit_limit_tokens, reports_limit),
        )
        await db.commit()


def test_credit_percentage_honours_override():
    """A per-user override replaces the global denominator in the math."""
    # 10M-token pool; 2.5M used = 25% (vs. 50% under the 5M global default).
    assert credit.credit_used_percentage(2_500_000, limit_tokens=10_000_000) == 25.0


def test_effective_quota_ignores_nonpositive_override():
    """Stray 0 / negative override is ignored — falls back to global, not lockout."""
    assert credit._effective_quota_tokens(0) == credit._total_quota_tokens()
    assert credit._effective_quota_tokens(-5) == credit._total_quota_tokens()
    assert credit._effective_quota_tokens(None) == credit._total_quota_tokens()


def test_is_token_count_over_quota_honours_override():
    """Tokens above the global default but under a larger override are NOT over."""
    over_global = credit._total_quota_tokens() + 1
    assert credit.is_token_count_over_quota(over_global) is True
    assert (
        credit.is_token_count_over_quota(
            over_global,
            limit_tokens=credit._total_quota_tokens() * 10,
        )
        is False
    )


async def test_is_user_over_quota_respects_larger_override():
    """A user past the global pool but within their bumped override can keep going."""
    sid = await _new_session(_USER)
    over_global = credit._total_quota_tokens() + 1
    await sessions.bump_session_and_user_tokens(session_id=sid, tokens=over_global)
    # Without override: over quota.
    assert await credit.is_user_over_quota(user_id=_USER) is True
    # Grant a 10× pool: same usage is now under budget.
    await _set_quota_override(
        _USER,
        credit_limit_tokens=credit._total_quota_tokens() * 10,
    )
    assert await credit.is_user_over_quota(user_id=_USER) is False


async def test_credit_percentage_reads_per_user_override():
    """/sso/auth/me percentage uses the per-user pool, not the global one."""
    sid = await _new_session(_USER)
    await sessions.bump_session_and_user_tokens(
        session_id=sid,
        tokens=credit._total_quota_tokens(),
    )
    # Full under global (100%), but only 50% of a doubled override pool.
    await _set_quota_override(
        _USER,
        credit_limit_tokens=credit._total_quota_tokens() * 2,
    )
    assert await credit.get_user_credit_used_percentage(user_id=_USER) == 50.0


async def test_post_sessions_reports_override_allows_beyond_global_cap():
    """reports_limit override lets a user exceed DATAVIBE_REPORTS_PER_USER."""
    from src.config import DATAVIBE_REPORTS_PER_USER

    # At the global cap already; without override this would 403.
    await _set_quota_override(
        _USER,
        reports_limit=DATAVIBE_REPORTS_PER_USER + 5,
        completed_count=DATAVIBE_REPORTS_PER_USER,
    )
    override_current_user(_USER)
    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://t",
    ) as client:
        resp = await client.post("/api/sessions", json={"topic": "new"})
    assert resp.status_code != 403, (
        f"override should lift the report cap; got {resp.status_code}: {resp.text}"
    )


async def test_post_sessions_403_at_global_cap_without_override():
    """Sanity counterpart: at the global cap with no override → 403."""
    from src.config import DATAVIBE_REPORTS_PER_USER

    await _set_quota_override(
        _USER,
        completed_count=DATAVIBE_REPORTS_PER_USER,
    )
    override_current_user(_USER)
    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://t",
    ) as client:
        resp = await client.post("/api/sessions", json={"topic": "new"})
    assert resp.status_code == 403
    assert "报告生成上限" in resp.json()["detail"]


async def test_request_end_credit_status_honours_per_user_override(monkeypatch):
    """The live SSE ``credit_status`` percentage must use the per-user pool —
    same denominator the gate (``is_user_over_quota``) and /sso/auth/me use.

    Regression: the broadcast computed ``credit_used_percentage(user_total)``
    without the override, so a user granted a larger pool saw the badge jump
    to 100% ("额度用完") the moment a turn streamed, while sending kept working
    because the gate honoured the override. (user_id=273, 2026-06-25)
    """
    sid = await _new_session(_USER)
    # Doubled pool: burning exactly the global default = 50%, not 100%.
    await _set_quota_override(
        _USER,
        credit_limit_tokens=credit._total_quota_tokens() * 2,
    )

    broadcasts: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        streaming.pubsub,
        "broadcast",
        lambda session_id, payload: broadcasts.append((session_id, payload)),
    )

    state = streaming._TurnState()
    await streaming.translate_platform_frame(
        frame={
            "event": "request_end",
            "data": {"total_tokens": {"total": credit._total_quota_tokens()}},
        },
        session_id=sid,
        run_id="run-1",
        state=state,
    )

    matching = [
        json.loads(payload["data"])
        for (sid_, payload) in broadcasts
        if sid_ == sid and isinstance(payload, dict) and payload.get("event") == "credit_status"
    ]
    assert matching, f"expected credit_status broadcast, got {broadcasts}"
    assert matching[0] == {"credit_used_percentage": 50.0}, (
        "credit_status must use the per-user override pool (doubled → 50%), "
        f"not the global default (→ 100%). Got: {matching[0]}"
    )


async def test_request_end_with_zero_tokens_no_broadcast(monkeypatch):
    sid = await _new_session(_USER)
    broadcasts: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        streaming.pubsub,
        "broadcast",
        lambda session_id, payload: broadcasts.append((session_id, payload)),
    )
    state = streaming._TurnState()
    await streaming.translate_platform_frame(
        frame={"event": "request_end", "data": {"total_tokens": {"total": 0}}},
        session_id=sid,
        run_id="run-x",
        state=state,
    )
    assert not any(isinstance(p, dict) and p.get("event") == "credit_status" for _, p in broadcasts)
