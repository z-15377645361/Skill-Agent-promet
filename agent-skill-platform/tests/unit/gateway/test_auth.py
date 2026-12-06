import logging

from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from gateway.auth import BearerAuthMiddleware


def _app(registry):
    async def online(request):
        caller = getattr(request.state, "caller", None)
        return JSONResponse({"caller": caller})

    async def health(request):
        return JSONResponse({"ok": True})

    app = Starlette(routes=[Route("/online", online), Route("/health", health)])
    app.add_middleware(BearerAuthMiddleware, registry=registry)
    return TestClient(app)


def test_valid_token_passes():
    c = _app({"secret": "alice"})
    r = c.get("/online", headers={"Authorization": "Bearer secret"})
    assert r.status_code == 200
    assert r.json()["caller"] == "alice"


def test_invalid_token_401():
    c = _app({"secret": "alice"})
    r = c.get("/online", headers={"Authorization": "Bearer wrong"})
    assert r.status_code == 401


def test_missing_header_401():
    c = _app({"secret": "alice"})
    assert c.get("/online").status_code == 401


def test_health_bypasses_auth():
    c = _app({"secret": "alice"})
    assert c.get("/health").status_code == 200


def test_empty_registry_is_dev_mode_open():
    c = _app({})
    r = c.get("/online")
    assert r.status_code == 200
    assert r.json()["caller"] is None


def test_reject_emits_gateway_auth_warning_without_token(caplog):
    c = _app({"secret": "alice"})
    with caplog.at_level(logging.WARNING, logger="gateway.auth"):
        r = c.get("/online", headers={"Authorization": "Bearer wrong"})
    assert r.status_code == 401
    warning_records = [r for r in caplog.records if "[gateway-auth]" in r.message]
    assert warning_records, "expected a [gateway-auth] WARNING log record"
    assert warning_records[0].levelno == logging.WARNING
    # Token must never appear in the log message
    for rec in warning_records:
        assert "wrong" not in rec.message, "token must not be logged"
        assert "secret" not in rec.message, "token must not be logged"


def test_success_emits_gateway_auth_info_with_caller(caplog):
    c = _app({"secret": "alice"})
    with caplog.at_level(logging.INFO, logger="gateway.auth"):
        r = c.get("/online", headers={"Authorization": "Bearer secret"})
    assert r.status_code == 200
    info_records = [r for r in caplog.records if "[gateway-auth]" in r.message and "alice" in r.message]
    assert info_records, "expected a [gateway-auth] INFO log record containing caller name"
