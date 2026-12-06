"""Account access whitelist (ACCESS_WHITELIST_USER_IDS).

The feature is OFF by default (empty whitelist → every authenticated user
allowed). When configured, only the listed SSO user_ids may use the
functional API; everyone else gets 403. The gate is layered on top of
``current_user`` and applied to the functional routers only — ``/sso/auth/me``
stays open so a non-whitelisted user can still complete SSO and see who
they are.

Coverage:
- pure parser: ints / blanks / malformed
- startup validator rejects malformed config (fail-fast, not silent drop)
- gate: disabled → allow; listed → allow; not-listed → 403
- /sso/auth/me is NOT gated by the whitelist
"""

from __future__ import annotations

import httpx
from httpx import ASGITransport

from src import config, main
from tests.conftest import override_current_user

# ---------------------------------------------------------------------------
# Pure parser
# ---------------------------------------------------------------------------


def test_parse_user_id_whitelist_ints_blanks_and_dupes():
    ids, bad = config._parse_user_id_whitelist("1001, 1002 ,, 1001 ")
    assert ids == frozenset({1001, 1002})
    assert bad == []


def test_parse_user_id_whitelist_empty_is_disabled():
    ids, bad = config._parse_user_id_whitelist("")
    assert ids == frozenset()
    assert bad == []


def test_parse_user_id_whitelist_collects_malformed_tokens():
    ids, bad = config._parse_user_id_whitelist("1001, abc, 1002, x7")
    assert ids == frozenset({1001, 1002})
    assert bad == ["abc", "x7"]


# ---------------------------------------------------------------------------
# Startup validation: malformed whitelist must fail fast, not silently drop
# (a typo that emptied the set would otherwise re-open the system to everyone)
# ---------------------------------------------------------------------------


def test_malformed_whitelist_surfaces_as_config_error(monkeypatch):
    monkeypatch.setattr(config, "_ACCESS_WHITELIST_BAD_TOKENS", ["abc"])
    errors = config._validate_always()
    assert any("ACCESS_WHITELIST_USER_IDS" in e for e in errors)


def test_clean_whitelist_no_config_error(monkeypatch):
    monkeypatch.setattr(config, "_ACCESS_WHITELIST_BAD_TOKENS", [])
    errors = config._validate_always()
    assert not any("ACCESS_WHITELIST_USER_IDS" in e for e in errors)


# ---------------------------------------------------------------------------
# The gate, end-to-end through the functional router
# ---------------------------------------------------------------------------


async def _get_sessions(user_id: int) -> httpx.Response:
    """GET /api/sessions (a gated functional route; GET → no CSRF) as the
    given user, via the in-process ASGI transport."""
    override_current_user(user_id)
    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://test",
    ) as client:
        return await client.get("/api/sessions")


async def test_whitelist_disabled_allows_any_user(monkeypatch):
    # Empty whitelist == feature OFF → any authenticated user passes.
    monkeypatch.setattr(config, "ACCESS_WHITELIST_USER_IDS", frozenset())
    resp = await _get_sessions(4242)
    assert resp.status_code == 200


async def test_whitelisted_user_allowed(monkeypatch):
    monkeypatch.setattr(config, "ACCESS_WHITELIST_USER_IDS", frozenset({1001, 1002}))
    resp = await _get_sessions(1001)
    assert resp.status_code == 200


async def test_non_whitelisted_user_forbidden(monkeypatch):
    monkeypatch.setattr(config, "ACCESS_WHITELIST_USER_IDS", frozenset({1001, 1002}))
    resp = await _get_sessions(9999)
    assert resp.status_code == 403
    assert resp.json().get("detail") == "当前账号无访问权限"


async def _auth_me(user_id: int) -> httpx.Response:
    override_current_user(user_id)
    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://test",
    ) as client:
        return await client.get("/sso/auth/me")


async def test_auth_me_not_gated_but_reports_no_access(monkeypatch):
    # /sso/auth/me stays reachable for a non-whitelisted user (so the SPA can
    # render their identity) but reports has_access=false to drive the
    # "no access" screen instead of a raw 403 on the first functional call.
    monkeypatch.setattr(config, "ACCESS_WHITELIST_USER_IDS", frozenset({1001}))
    resp = await _auth_me(9999)
    assert resp.status_code == 200
    body = resp.json()
    assert body["user_id"] == 9999
    assert body["has_access"] is False


async def test_auth_me_has_access_true_when_whitelisted(monkeypatch):
    monkeypatch.setattr(config, "ACCESS_WHITELIST_USER_IDS", frozenset({1001}))
    resp = await _auth_me(1001)
    assert resp.status_code == 200
    assert resp.json()["has_access"] is True


async def test_auth_me_has_access_true_when_whitelist_disabled(monkeypatch):
    monkeypatch.setattr(config, "ACCESS_WHITELIST_USER_IDS", frozenset())
    resp = await _auth_me(9999)
    assert resp.status_code == 200
    assert resp.json()["has_access"] is True
