"""Bearer-token ASGI middleware for the MCP gateway.

Reuses ``token_config.load_token_registry`` so the gateway's token format
matches the platform API's. Empty registry = dev mode (open), mirroring
``api/app.py``'s unauthenticated-when-unset behavior.
"""

from __future__ import annotations

import os
import secrets

from starlette.types import ASGIApp, Receive, Scope, Send

from _logging import get_logger
from token_config import load_token_registry

logger = get_logger(__name__)


def load_gateway_tokens() -> dict[str, str]:
    registry = load_token_registry(
        os.environ.get("GATEWAY_AUTH_TOKENS_FILE"),
        os.environ.get("GATEWAY_AUTH_TOKEN"),
    )
    if not registry:
        logger.warning(
            "[gateway-auth] GATEWAY_AUTH_TOKEN(S_FILE) unset — gateway is OPEN. "
            "Set one in any non-dev deployment."
        )
    return registry


class BearerAuthMiddleware:
    def __init__(self, app: ASGIApp, registry: dict[str, str]) -> None:
        self.app = app
        self.registry = registry

    def _lookup(self, token: str) -> str | None:
        """Constant-time scan — always iterates the full registry, never exits
        early. Mirrors ``api.auth.BearerTokenMiddleware._lookup``: once this
        gateway is mounted on the public-facing port, a plain ``dict.get`` would
        leak the correct token byte-by-byte via reply-timing side-channel."""
        matched: str | None = None
        for registered, name in self.registry.items():
            if secrets.compare_digest(token, registered):
                matched = name
        return matched

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not self.registry:
            await self.app(scope, receive, send)
            return
        # Defense-in-depth /health bypass. The gateway only ever runs mounted at
        # /mcp (build_gateway_mount), where the sub-app sees the full path
        # ``/mcp/health`` — so this does NOT fire and /mcp/health requires a
        # token (fail-closed). The load balancer uses the platform's own (open)
        # /health anyway.
        if scope.get("path") == "/health":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "?")
        client = scope.get("client")
        host = (
            client[0]
            if client and isinstance(client, (tuple, list)) and len(client) >= 1
            else "?"
        )

        headers = {k.decode(): v.decode() for k, v in scope.get("headers", [])}
        auth = headers.get("authorization", "")
        token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        caller = self._lookup(token)
        if not caller:
            logger.warning(
                "[gateway-auth] reject path=%s host=%s",
                path,
                host,
            )
            await _reject(send)
            return

        logger.info(
            "[gateway-auth] allow caller=%s path=%s",
            caller,
            path,
        )
        scope.setdefault("state", {})["caller"] = caller
        await self.app(scope, receive, send)


async def _reject(send: Send) -> None:
    body = b'{"error":"unauthorized"}'
    await send(
        {
            "type": "http.response.start",
            "status": 401,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})
