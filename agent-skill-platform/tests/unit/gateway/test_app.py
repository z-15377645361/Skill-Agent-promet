"""Mounted gateway route + auth behavior (TestClient, no port binding).

The gateway is only ever mounted at ``/mcp`` inside a parent app; these tests
exercise the catalog/auth/skip behavior through that mount. The real
streamable-http handshake (under the full middleware stack) lives in
``test_mounted_gateway.py``; the bearer middleware unit lives in
``test_auth.py``.
"""

from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from starlette.testclient import TestClient

from gateway.app import build_gateway_mount, gateway_lifespan


def _fake_server(name: str) -> dict[str, Any]:
    from claude_agent_sdk import create_sdk_mcp_server, tool

    @tool("ping", "ping", {"x": str})
    async def ping(args: dict[str, Any]) -> dict[str, Any]:
        return {"content": [{"type": "text", "text": "pong"}]}

    return create_sdk_mcp_server(name=name, tools=[ping])


def _mounted(builders: dict[str, Any], registry: dict[str, str]) -> FastAPI:
    sub, managers = build_gateway_mount(builders=builders, registry=registry)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        async with gateway_lifespan(managers):
            yield

    app = FastAPI(lifespan=lifespan)
    app.mount("/mcp", sub)
    return app


def test_catalog_lists_hosted_servers():
    app = _mounted({"online": lambda: _fake_server("online")}, registry={})
    with TestClient(app) as c:
        r = c.get("/mcp/catalog")  # empty registry = open (dev)
        assert r.status_code == 200
        assert "online" in r.json()


def test_unconfigured_server_is_skipped():
    app = _mounted(
        {"online": lambda: _fake_server("online"), "amap": lambda: None},
        registry={},
    )
    with TestClient(app) as c:
        assert list(c.get("/mcp/catalog").json()) == ["online"]


def test_catalog_requires_auth():
    app = _mounted({"online": lambda: _fake_server("online")}, registry={"secret": "alice"})
    with TestClient(app) as c:
        assert c.get("/mcp/catalog").status_code == 401
        r = c.get("/mcp/catalog", headers={"Authorization": "Bearer secret"})
        assert r.status_code == 200
        assert "online" in r.json()
