"""Tests for POST /api/client-logs ingestion.

The endpoint's job is small but load-bearing — it forwards every record
into the backend logger pipeline tagged with the user identity, and it
*must* be permissive about unknown fields so the frontend can evolve
its schema without coordinated releases.

Coverage:

- empty batch is a valid 204 no-op (won't generate log lines)
- ``kind="error"`` records map to ``log.error("client_error", ...)``
- ``kind="metric"`` records map to ``log.info("client_metric", ...)``
- ``kind="log"`` records honour their inner ``level`` field
- unknown / extra fields are accepted, not rejected
- user identity is stamped onto every record's ``extra``
- exceeding the per-batch cap returns 422 (Pydantic validation)
- unauthenticated requests get 401 (SSO redirect target)
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any

import httpx
import pytest
from colab_sso.core.oauth2 import OAuth2AccessToken
from httpx import ASGITransport

from src import auth, main, sessions
from tests.conftest import TMP_DB_PATH

_USER_ID = 4242
_TENANT_ID = 7


def _user_token() -> OAuth2AccessToken:
    return OAuth2AccessToken(
        tenant_id=_TENANT_ID,
        user_id=_USER_ID,
        exp=2_000_000_000,
        scopes=[],
        expires_in=3600,
    )


@pytest.fixture(autouse=True)
async def _init_db():
    if os.path.exists(TMP_DB_PATH):
        os.unlink(TMP_DB_PATH)
    await sessions.init_db()
    main.app.dependency_overrides[auth.current_user] = _user_token
    yield
    main.app.dependency_overrides.pop(auth.current_user, None)


@pytest.fixture
async def client():
    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://test",
    ) as c:
        yield c


class _Capture(logging.Handler):
    """Tiny in-memory log handler for asserting on emitted records."""

    def __init__(self) -> None:
        super().__init__(level=logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


def _split_emitted(record: logging.LogRecord) -> tuple[str, dict[str, Any]]:
    """Return the ``(event_tag, payload)`` pair from a formatted record.

    ``client_logs`` serialises the client-supplied dict into the message
    itself (text/JSON formatters both ignore ``extra={...}`` — see
    ``observability._TEXT_FORMAT`` / ``_JSONFormatter`` for why), so the
    invariant tests check is "the payload survives end-to-end as the
    suffix of ``record.message``."
    """
    msg = record.getMessage()
    tag, _, body = msg.partition(" ")
    return tag, json.loads(body) if body else {}


@pytest.fixture
def captured_logs():
    target = logging.getLogger("datavibe.client")
    handler = _Capture()
    prior_level = target.level
    target.addHandler(handler)
    target.setLevel(logging.DEBUG)
    try:
        yield handler
    finally:
        target.removeHandler(handler)
        target.setLevel(prior_level)


async def test_empty_batch_is_204(client, captured_logs):
    resp = await client.post("/api/client-logs", json={"records": []})
    assert resp.status_code == 204
    # Empty batches must NOT generate log noise — otherwise every
    # 10s-tick from a quiet tab pollutes the log stream.
    assert captured_logs.records == []


async def test_error_record_emits_error_level(client, captured_logs):
    resp = await client.post(
        "/api/client-logs",
        json={
            "records": [
                {
                    "kind": "error",
                    "ts": "2026-05-10T12:00:00.000Z",
                    "errorKind": "window-error",
                    "message": "Cannot read properties of undefined",
                    "stack": "TypeError: …\n  at App.tsx:123",
                }
            ]
        },
    )
    assert resp.status_code == 204
    assert len(captured_logs.records) == 1
    rec = captured_logs.records[0]
    assert rec.levelno == logging.ERROR
    tag, payload = _split_emitted(rec)
    assert tag == "client_error"
    assert payload["kind"] == "error"
    assert payload["user_id"] == _USER_ID
    assert payload["tenant_id"] == _TENANT_ID
    assert payload["errorKind"] == "window-error"


async def test_metric_record_emits_info_level(client, captured_logs):
    resp = await client.post(
        "/api/client-logs",
        json={
            "records": [
                {
                    "kind": "metric",
                    "ts": "2026-05-10T12:00:00.000Z",
                    "name": "LCP",
                    "value": 1234,
                    "metricKind": "web-vital",
                }
            ]
        },
    )
    assert resp.status_code == 204
    assert len(captured_logs.records) == 1
    rec = captured_logs.records[0]
    assert rec.levelno == logging.INFO
    tag, payload = _split_emitted(rec)
    assert tag == "client_metric"
    assert payload["name"] == "LCP"
    assert payload["value"] == 1234


async def test_log_record_honours_inner_level(client, captured_logs):
    resp = await client.post(
        "/api/client-logs",
        json={
            "records": [
                {"kind": "log", "level": "warn", "module": "DatavibeApi", "message": "SSE error"},
                {"kind": "log", "level": "error", "module": "App", "message": "boom"},
            ]
        },
    )
    assert resp.status_code == 204
    assert len(captured_logs.records) == 2
    levels = [r.levelno for r in captured_logs.records]
    assert levels == [logging.WARNING, logging.ERROR]


async def test_unknown_fields_pass_through(client, captured_logs):
    """Frontend schema evolves on its own cadence — extra fields must not 400."""
    resp = await client.post(
        "/api/client-logs",
        json={
            "records": [
                {
                    "kind": "log",
                    "level": "info",
                    "module": "future",
                    "message": "with extras",
                    # Hypothetical future field; backend must just forward it.
                    "newFieldFromFutureRelease": {"nested": [1, 2, 3]},
                    "scope": {"sessionId": "abc", "userId": _USER_ID},
                }
            ]
        },
    )
    assert resp.status_code == 204
    rec = captured_logs.records[0]
    _, payload = _split_emitted(rec)
    assert payload["newFieldFromFutureRelease"] == {"nested": [1, 2, 3]}
    assert payload["scope"]["sessionId"] == "abc"


async def test_user_identity_stamped_onto_every_record(client, captured_logs):
    resp = await client.post(
        "/api/client-logs",
        json={
            "records": [
                {"kind": "log", "level": "info", "message": "a"},
                {"kind": "metric", "name": "x", "value": 1},
                {"kind": "error", "message": "b"},
            ]
        },
    )
    assert resp.status_code == 204
    assert len(captured_logs.records) == 3
    for rec in captured_logs.records:
        _, payload = _split_emitted(rec)
        assert payload["user_id"] == _USER_ID
        assert payload["tenant_id"] == _TENANT_ID


async def test_oversized_batch_is_rejected(client, captured_logs):
    """Pydantic ``max_length=500`` caps the per-request size to keep
    the log pipeline from being weaponised by a buggy client."""
    huge = {"records": [{"kind": "log", "level": "info", "message": "x"} for _ in range(501)]}
    resp = await client.post("/api/client-logs", json=huge)
    assert resp.status_code == 422
    assert captured_logs.records == []


async def test_unauthenticated_request_gets_401():
    """``current_user`` is mandatory — anonymous traffic is dropped at
    the dependency layer so an open log endpoint can't be DDoS'd."""
    main.app.dependency_overrides.pop(auth.current_user, None)
    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://test",
    ) as c:
        resp = await c.post("/api/client-logs", json={"records": []})
    # SSORouter / current_user without a session cookie returns 401 in
    # real-mode. Some test envs may surface 403 if CSRF triggers first;
    # accept either as long as it's a 4xx auth-like rejection.
    assert resp.status_code in (401, 403)
