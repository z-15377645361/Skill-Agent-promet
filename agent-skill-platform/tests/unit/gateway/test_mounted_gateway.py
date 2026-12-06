"""Mounted-gateway integration: /mcp inside a FastAPI app (reuse port).

Reproduces the platform wiring that matters for the mount:
- gateway mounted at ``/mcp`` via ``build_gateway_mount``
- session managers entered by the PARENT app's lifespan (mounting alone does
  not run a sub-app lifespan)
- platform ``GZipMiddleware`` active over ``/mcp`` (the streamable-http risk)
- the sub-app's OWN gateway-token auth (least privilege)

A real MCP client handshake confirms the transport survives GZip + mount; a
raw request confirms the gateway token gate rejects unauthenticated callers.
"""

import asyncio
import threading
from contextlib import asynccontextmanager
from typing import Any

import httpx
import uvicorn
from fastapi import FastAPI
from fastapi.middleware.gzip import GZipMiddleware

from api.middleware import (
    BodySizeLimitMiddleware,
    GlobalConcurrencyMiddleware,
    RequestIDMiddleware,
)
from gateway.app import build_gateway_mount, gateway_lifespan

_TOKEN = "gw-test-token"


def _fake(name: str):
    from claude_agent_sdk import create_sdk_mcp_server, tool

    @tool("ping", "ping", {"x": str})
    async def ping(args: dict[str, Any]) -> dict[str, Any]:
        return {"content": [{"type": "text", "text": "pong"}]}

    return create_sdk_mcp_server(name=name, tools=[ping])


def _make_app(registry: dict[str, str]) -> FastAPI:
    sub, managers = build_gateway_mount(
        builders={"online": lambda: _fake("online")},
        registry=registry,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        async with gateway_lifespan(managers):
            yield

    app = FastAPI(lifespan=lifespan)
    # Reproduce the platform middleware stack sitting over /mcp so the handshake
    # is exercised through the same layers production uses (GZip + body-size cap
    # + global concurrency + request-id), not just GZip. GlobalConcurrency
    # exempts /mcp by prefix, so this also guards that MCP doesn't 429-starve.
    app.add_middleware(GZipMiddleware, minimum_size=1024)
    app.add_middleware(GlobalConcurrencyMiddleware)
    app.add_middleware(BodySizeLimitMiddleware, max_bytes=1024 * 1024)
    app.add_middleware(RequestIDMiddleware)
    app.mount("/mcp", sub)
    return app


def _serve(app: FastAPI, port: int) -> tuple[uvicorn.Server, threading.Thread]:
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    return server, t


def test_mounted_handshake_survives_gzip():
    # Open registry (no auth) isolates the transport concern: does a real MCP
    # handshake survive GZip + mount + parent-driven lifespan? Auth is covered
    # by test_mounted_rejects_missing_token + tests/unit/gateway/test_auth.py.
    app = _make_app(registry={})
    server, t = _serve(app, 8912)

    async def _drive():
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client

        for _ in range(100):
            if server.started:
                break
            await asyncio.sleep(0.05)
        async with (
            streamable_http_client("http://127.0.0.1:8912/mcp/online") as (r, w, _),
            ClientSession(r, w) as session,
        ):
            await session.initialize()
            tools = await session.list_tools()
            return [tool.name for tool in tools.tools]

    try:
        names = asyncio.run(_drive())
    finally:
        server.should_exit = True
        t.join(timeout=5)
    assert "ping" in names


def test_mounted_rejects_missing_token():
    app = _make_app(registry={_TOKEN: "tester"})
    server, t = _serve(app, 8913)
    try:
        for _ in range(100):
            if server.started:
                break
            import time

            time.sleep(0.05)
        # No Authorization header → gateway token gate returns 401 before routing.
        resp = httpx.get("http://127.0.0.1:8913/mcp/online", timeout=5.0)
        assert resp.status_code == 401
    finally:
        server.should_exit = True
        t.join(timeout=5)
