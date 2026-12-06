"""HTTP security middleware.

``SecurityHeadersMiddleware`` — minimum response-header hardening for any
browser-facing response. Pure ASGI so it doesn't buffer SSE.

CSRF Origin/Referer 防护已迁到 SDK 的 ``colab_sso.fastapi.install_csrf_protection``
（main.py 装载），本模块不再维护本地副本。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from starlette.types import Message, Receive, Scope, Send

from src.config import SSO_COOKIE_SECURE

# ---------------------------------------------------------------------------
# Response-header hardening
# ---------------------------------------------------------------------------
#
# Rationale per header:
#
# - ``X-Content-Type-Options: nosniff`` — stops browsers from sniffing
#   the body and overriding our Content-Type. Critical on the resource
#   reverse-proxy: a platform-supplied file labelled ``text/plain`` should
#   not get re-interpreted as HTML and executed.
# - ``Referrer-Policy: strict-origin-when-cross-origin`` — limits Referer
#   leakage of session URLs to upstream resources. Default browser policy
#   varies; pin it.
# - ``Strict-Transport-Security`` — only emitted when the deployment is
#   on HTTPS (gated by ``SSO_COOKIE_SECURE``). Two-year max-age + subdomain
#   coverage is the conventional production value; remove ``preload`` from
#   the value because preload list submission is a one-way decision the
#   operator should make explicitly.
# - ``X-Frame-Options: DENY`` — this API doesn't render UI; blocking
#   framing rules out clickjacking on any HTML the resource proxy could
#   serve. The frontend SPA is on a different origin and sets its own
#   policy.
#
# We intentionally do NOT set a Content-Security-Policy here: this service
# is JSON / SSE / opaque-resource only, not HTML. Setting CSP wholesale
# would either be vacuous (``default-src 'none'``) or risk breaking
# resource downloads with surprising default-src constraints. The frontend
# SPA owns its own CSP.

_BASE_HEADERS: tuple[tuple[bytes, bytes], ...] = (
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"strict-origin-when-cross-origin"),
    (b"x-frame-options", b"DENY"),
)

_HSTS_HEADER = (
    b"strict-transport-security",
    b"max-age=63072000; includeSubDomains",
)


class SecurityHeadersMiddleware:
    """Stamp baseline security headers on every HTTP response.

    Pure ASGI — wraps ``http.response.start`` and appends headers that
    aren't already present. Does NOT buffer the body, so SSE responses
    pass through untouched.

    Idempotent w.r.t. duplicate headers: if a route already set one of
    these (unlikely), we skip re-adding so the explicit value wins.
    """

    def __init__(self, app: Callable[..., Awaitable[None]]) -> None:
        self.app = app
        self._headers: list[tuple[bytes, bytes]] = list(_BASE_HEADERS)
        if SSO_COOKIE_SECURE:
            self._headers.append(_HSTS_HEADER)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                existing = {name for name, _ in message.get("headers", [])}
                additions = [(name, value) for name, value in self._headers if name not in existing]
                if additions:
                    new_headers = list(message.get("headers", [])) + additions
                    message = {**message, "headers": new_headers}
            await send(message)

        await self.app(scope, receive, send_wrapper)
