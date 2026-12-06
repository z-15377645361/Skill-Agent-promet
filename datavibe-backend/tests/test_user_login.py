"""``users`` table + ``on_login`` hook — login recording & audit.

Covers:
- ``record_login`` upsert: first login → (True, 1); repeat → (False, n+1),
  identity + last ip/ua refreshed, first_login_at preserved.
- ``auth._record_login`` hook: extracts ip (X-Forwarded-For > client.host)
  + user-agent and writes the row.
- Hook is fail-open: a DB error must not propagate (would 500 the callback).
"""

from __future__ import annotations

import types
from unittest.mock import patch

import pytest
from colab_sso import OAuth2AccessToken

from src import auth, sessions


async def _fetch_user(user_id: int):
    async with (
        sessions._connect() as db,
        db.execute(
            "SELECT tenant_id, scopes, login_count, last_ip, last_user_agent, "
            "first_login_at, last_login_at FROM users WHERE user_id = ?",
            (user_id,),
        ) as cur,
    ):
        return await cur.fetchone()


def _req(headers: dict[str, str], client_host: str | None = "1.2.3.4"):
    """Minimal stand-in for a Starlette Request (hook only reads headers/client)."""
    return types.SimpleNamespace(
        headers=headers,
        client=types.SimpleNamespace(host=client_host) if client_host else None,
    )


@pytest.mark.asyncio
async def test_record_login_first_then_repeat():
    first, count = await sessions.record_login(
        user_id=42, tenant_id=1, scopes=["read"], ip="9.9.9.9", user_agent="UA-1"
    )
    assert (first, count) == (True, 1)

    row = await _fetch_user(42)
    assert row[0] == 1  # tenant_id
    assert row[1] == '["read"]'  # scopes (json)
    assert row[2] == 1  # login_count
    assert (row[3], row[4]) == ("9.9.9.9", "UA-1")
    first_login_at = row[5]

    # 第二次登录：count 自增、身份/ip/ua 刷新、first_login_at 不变
    first2, count2 = await sessions.record_login(
        user_id=42,
        tenant_id=2,
        scopes=["read", "write"],
        ip="8.8.8.8",
        user_agent="UA-2",
    )
    assert (first2, count2) == (False, 2)

    row2 = await _fetch_user(42)
    assert row2[0] == 2  # tenant_id refreshed
    assert row2[1] == '["read", "write"]'
    assert row2[2] == 2  # login_count bumped
    assert (row2[3], row2[4]) == ("8.8.8.8", "UA-2")
    assert row2[5] == first_login_at  # first_login_at preserved
    assert row2[6] != first_login_at  # last_login_at advanced


@pytest.mark.asyncio
async def test_on_login_hook_prefers_forwarded_for_and_records():
    token = OAuth2AccessToken(
        tenant_id=7, user_id=101, exp=9999999999, scopes=["read"], expires_in=3600
    )
    req = _req(
        {"x-forwarded-for": "203.0.113.5, 10.0.0.1", "user-agent": "curl/8"},
        client_host="10.0.0.1",
    )
    await auth._record_login(token, req)

    row = await _fetch_user(101)
    assert row is not None
    assert row[0] == 7  # tenant_id
    assert row[2] == 1  # login_count
    assert row[3] == "203.0.113.5"  # first hop of X-Forwarded-For wins
    assert row[4] == "curl/8"


@pytest.mark.asyncio
async def test_on_login_hook_falls_back_to_client_host():
    token = OAuth2AccessToken(tenant_id=1, user_id=202, exp=9999999999, scopes=[], expires_in=3600)
    await auth._record_login(token, _req({}, client_host="5.6.7.8"))
    row = await _fetch_user(202)
    assert row[3] == "5.6.7.8"


@pytest.mark.asyncio
async def test_on_login_hook_is_fail_open():
    token = OAuth2AccessToken(tenant_id=1, user_id=303, exp=9999999999, scopes=[], expires_in=3600)
    with patch("src.auth.record_login", side_effect=RuntimeError("db down")):
        # 必须不抛——否则会 500 掉 /sso/auth/callback，把用户挡在登录外
        await auth._record_login(token, _req({}, client_host="1.1.1.1"))
