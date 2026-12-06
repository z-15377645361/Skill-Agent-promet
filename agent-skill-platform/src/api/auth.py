"""Bearer token ASGI middleware.

Wraps the entire app at the ASGI layer (outside FastAPI) so REST routes,
the rate-limit handler, the body-size middleware, and any future MCP
mounts all share one auth gate. Token check uses
``secrets.compare_digest`` for constant-time comparison so the latency
of a wrong-token reply doesn't leak the correct token byte-by-byte.

Wire-up is opt-in: ``api.app.create_app`` only installs this when
``API_AUTH_TOKEN`` is set in env. Local development can leave it unset;
production must require it (the compose file warns when missing).

Reference: ``knowledge-engine/src/auth.py``.
"""

from __future__ import annotations

import json
import secrets

from starlette.types import ASGIApp, Receive, Scope, Send

from _logging import get_logger
from security import get_audit_logger

logger = get_logger(__name__)
_audit = get_audit_logger()


def _scope_client_ip(scope: Scope) -> str:
    """Read the client IP from the ASGI scope.

    Auth middleware runs **outside** the FastAPI stack — RequestIDMiddleware
    hasn't set the ``_client_ip`` contextvar yet, so we can't use
    ``current_client_ip()``. We pull straight from ``scope["client"]``,
    which uvicorn has already rewritten from ``X-Forwarded-For`` when the
    peer is in ``forwarded_allow_ips``.
    """
    client = scope.get("client")
    if client and isinstance(client, (tuple, list)) and len(client) >= 1:
        return str(client[0])
    return "-"


# Paths that bypass auth — health checks must answer the load balancer
# even when the token rotation is mid-flight.
_BYPASS_PATHS: frozenset[str] = frozenset(
    {
        "/health",
        "/healthz",
        "/api/v1/health",
    }
)


class BearerTokenMiddleware:
    """ASGI middleware that requires ``Authorization: Bearer <token>``.

    Accepts a *registry* ``{token: caller_name}`` so multiple callers
    (portal, datavibe, CI bots…) can each carry their own token without
    sharing credentials. All tokens are compared with ``secrets.compare_digest``
    in a single full-scan loop — no early exit — to prevent timing side-channels.

    On success the ``caller_name`` is injected into ``scope["state"]["caller"]``
    so downstream request-logging middleware can record which client called.
    """

    def __init__(self, app: ASGIApp, token_registry: dict[str, str]) -> None:
        if not token_registry:
            raise ValueError(
                "BearerTokenMiddleware requires a non-empty token_registry"
            )
        self.app = app
        self._registry = token_registry

    def _lookup(self, token: str) -> str | None:
        """Constant-time scan — always iterates the full registry, never exits early."""
        matched: str | None = None
        for registered, name in self._registry.items():
            if secrets.compare_digest(token, registered):
                matched = name
        return matched

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # Only HTTP carries Authorization headers. WebSocket / lifespan pass
        # through unchanged so the lifespan startup tasks aren't blocked
        # by a missing header.
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        # /mcp/* is the gateway mount: it carries its OWN bearer-token auth
        # (gateway tokens, least privilege — independent of platform API tokens)
        # inside the mounted sub-app, so the platform gate steps aside here. See
        # gateway.app.build_gateway_mount. NOTE: this means /mcp is protected
        # ONLY by the gateway token set — STRICT_PRODUCTION_CHECK enforces that
        # GATEWAY_AUTH_TOKEN(S) is set so it can't run open.
        path = scope["path"]
        if path in _BYPASS_PATHS or path == "/mcp" or path.startswith("/mcp/"):
            await self.app(scope, receive, send)
            return

        # ASGI headers are bytes; case is normalised to lowercase per spec.
        headers = dict(scope.get("headers", []))
        auth_header = headers.get(b"authorization", b"").decode("latin-1")

        client_ip = _scope_client_ip(scope)

        if not auth_header.lower().startswith("bearer "):
            # Distinguish ``missing`` (no Authorization header at all) from
            # ``bad_scheme`` (header present but not ``Bearer ...``) so an
            # operator can tell "client forgot the header" from "client sent
            # ``Basic ...`` by mistake" without grepping the raw header.
            reason = "missing" if not auth_header else "bad_scheme"
            logger.warning(
                "[auth-reject] reason=%s path=%s client_ip=%s",
                reason,
                scope["path"],
                client_ip,
            )
            # Audit sink: AUTH_REJECT is security-relevant (credential probing
            # / dictionary attacks show up here). Persisted with longer
            # retention than the app log so an incident can be reconstructed
            # weeks later.
            _audit.warning(
                "AUTH_REJECT reason=%s path=%s client_ip=%s",
                reason,
                scope["path"],
                client_ip,
            )
            await self._send_error(send, 401, "Authorization header missing or invalid")
            return

        token = auth_header[len("bearer ") :].strip()
        caller = self._lookup(token)
        if caller is None:
            logger.warning(
                "[auth-reject] reason=invalid_token path=%s client_ip=%s",
                scope["path"],
                client_ip,
            )
            _audit.warning(
                "AUTH_REJECT reason=invalid_token path=%s client_ip=%s",
                scope["path"],
                client_ip,
            )
            await self._send_error(send, 401, "Invalid token")
            return

        # Inject caller so request-logging middleware can record which client called.
        scope.setdefault("state", {})["caller"] = caller
        await self.app(scope, receive, send)

    async def _send_error(self, send: Send, status_code: int, message: str) -> None:
        body = json.dumps({"error": message}).encode()
        await send(
            {
                "type": "http.response.start",
                "status": status_code,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})
