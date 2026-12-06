"""SSO wiring + ``current_user`` dependency.

Owns the ``SSORouter`` instance (mounted at ``/sso/auth``) and the
``current_user`` FastAPI dependency every authenticated route depends on.

Token introspection caching (per-token TTL cache + coalesce locks +
logout eviction) lives in the SDK (``colab_sso.core.client.SSO`` uses
``MemoryTokenCache`` by default, ``SSOCache`` when Redis is passed in).

Upstream-isolation (SSO 5xx / transport errors → 503 not 401, so an SSO
blip doesn't stampede every concurrent user through ``/sso/auth/login``)
also now lives in the SDK's ``SSORouter.current_user``; this module no
longer needs a local wrapper.

Dev bypass (``SSO_DEV_FAKE_USER_ID``) is handled by the SDK's
``SSORouter(dev_mode=True)`` — see :func:`install_sso_routes` below.
"""

from __future__ import annotations

import logging

from colab_sso import OAuth2AccessToken, SSOConfig
from colab_sso.fastapi import SSORouter
from colab_sso.fastapi.cookies import clear_token_cookies
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from src import config, metrics
from src.config import (
    SSO_COOKIE_SECURE,
    SSO_DEFAULT_TENANT_ID,
    SSO_DEV_FAKE_USER_ID,
    SSO_POST_LOGIN_URL,
)
from src.sessions import record_login

logger = logging.getLogger("datavibe.auth")


# ---------------------------------------------------------------------------
# on_login hook — record + audit every successful SSO login
# ---------------------------------------------------------------------------


async def _record_login(token: OAuth2AccessToken, request: Request) -> None:
    """SDK ``on_login`` hook — fires once per successful SSO callback.

    Logs the login and upserts the ``users`` row (identity + audit). Runs
    awaited inside ``/sso/auth/callback`` before the redirect, so it MUST be
    fail-open: bookkeeping is not worth blocking a login over, so a DB hiccup
    is caught + logged rather than propagated (propagating would 500 the
    callback and bounce the user back to login).
    """
    ip = request.headers.get("x-forwarded-for", "").split(",")[0].strip() or (
        request.client.host if request.client else None
    )
    user_agent = request.headers.get("user-agent")
    try:
        is_first, login_count = await record_login(
            user_id=token.user_id,
            tenant_id=token.tenant_id,
            scopes=token.scopes,
            ip=ip,
            user_agent=user_agent,
        )
    except Exception:
        logger.exception("record_login failed user_id=%d", token.user_id)
        return
    logger.info(
        "user login user_id=%d tenant_id=%d first_login=%s login_count=%d ip=%s",
        token.user_id,
        token.tenant_id,
        is_first,
        login_count,
        ip,
    )
    metrics.biz_login(is_first)  # 业务指标：登录数（区分新/老）


# ---------------------------------------------------------------------------
# SSORouter — single shared instance
# ---------------------------------------------------------------------------
#
# Cookie mode (not JSON) is required because SSE consumers (browser
# EventSource) cannot attach Authorization headers — only cookies. The
# CORS middleware in main.py enables ``allow_credentials=True`` so the
# cookie rides along on the cross-origin SSE handshake.
#
# No ``redis=`` → SDK falls back to MemoryTokenCache (process-local TTL
# cache with coalesce locks). Pass ``redis=`` here when multi-worker
# uvicorn + shared revocation semantics become a requirement.

sso = SSORouter(
    SSOConfig(),
    # 不显式配置 → SDK 不向 SSO 发 tenant-id header，由 SSO 从 authorization
    # code 自行推断 tenant。仅多租户场景才需要写死 default_tenant_id 或传
    # tenant_resolver。
    default_tenant_id=SSO_DEFAULT_TENANT_ID or None,
    callback_mode="cookie",
    cookie_samesite="lax",
    cookie_secure=SSO_COOKIE_SECURE,
    default_post_login_url=SSO_POST_LOGIN_URL,
    # 关掉 SDK 内置 /sso/auth/me：datavibe 在 api/auth_me.py 自带一个加了
    # credit_used_percentage / has_access 业务字段的版本（复用 sso.build_me）。
    enable_me_route=False,
    dev_mode=bool(SSO_DEV_FAKE_USER_ID),
    # 登录成功钩子：记录用户登录日志 + upsert users 表（身份 + 审计）。
    on_login=_record_login,
)


def install_sso_routes(app: FastAPI) -> None:
    """Mount the SSO ``/sso/auth/*`` router on ``app`` + log dev-bypass warning.

    The warning piggy-backs on this install hook so it fires after
    main.py's logging.basicConfig has run (otherwise auth.py is imported
    while ``import`` is still resolving and the warning hits the bare
    stderr lastResort handler with no format prefix).

    Rolling-refresh middleware lives on a separate hook
    (:func:`install_sso_rolling_refresh`) so main.py can position it
    explicitly in the middleware chain — it must run INSIDE the CSRF
    middleware (so hostile origins can't trigger an introspect) but
    OUTSIDE the route handlers. Bundling it here would land it as the
    outermost middleware (last added = outermost in Starlette), bumping
    RequestID out of the outer position and stripping the request_id
    from rolling-refresh's own log lines.
    """
    if SSO_DEV_FAKE_USER_ID:
        logger.warning(
            "SSO_DEV_FAKE_USER_ID=%d is set — auth is BYPASSED for /api/sessions/*. "
            "This MUST NOT be enabled in production.",
            SSO_DEV_FAKE_USER_ID,
        )
    app.include_router(sso.router, prefix="/sso/auth")


def install_sso_rolling_refresh(app: FastAPI) -> None:
    """Install the SDK rolling-refresh middleware on ``app``.

    Industry "mode 2" sliding-cookie pattern: every business request whose
    access_token cookie has < ``threshold_s`` left piggy-backs a silent
    ``/oauth2/token`` refresh + new ``Set-Cookie`` on the response. The
    frontend never sees a 401 from token-expiry in normal operation, and
    the SSE ``onerror`` ``tryRefresh`` path becomes redundant (next HTTP
    request rolled the cookie).

    **Must be called from main.py in a specific middleware-stack
    position** — see main.py's middleware section for the rationale. The
    short version: between CORSMiddleware and the CSRF middleware. Outside
    that position the log lines from this middleware miss request_id
    (RequestID hasn't run yet) AND hostile origins can trigger introspect
    calls before CSRF rejects them.

    Why safe to enable: datavibe runs single-worker / single-replica
    (pubsub lives in an in-process dict — see CLAUDE.md §3 deployment),
    so the SDK's in-process per-refresh_token Task coalescing is enough
    to prevent duplicate refreshes racing the SSO refresh_token rotation.
    Multi-worker deployment would need a distributed lock or BFF mode.

    Skipped when ``SSO_DEV_FAKE_USER_ID`` is set: SDK synthesises tokens
    locally in ``current_user`` / returns 204 on ``/sso/auth/refresh`` in
    dev mode; rolling refresh would just thrash against an unconfigured
    upstream every request.
    """
    if SSO_DEV_FAKE_USER_ID:
        return
    sso.install_rolling_refresh(app, threshold_s=300)


class _RefreshClearCookieFallback:
    """Clear auth cookies when ``POST /sso/auth/refresh`` returns 401.

    Newer ``colab-sso-sdk`` versions already clear cookies on this path.
    Until datavibe is rebuilt with that SDK, this fallback gives old
    sessions a clean recovery path: stale cookies created before the
    tenant-cookie upgrade can otherwise keep hitting refresh 401 and
    force repeated login redirects. After cookies are cleared, the next
    visit performs a clean login and the callback re-seeds cookies with
    the user's real tenant. Once the SDK upgrade is deployed this becomes
    harmless duplicate clearing and can be removed.

    Pure ASGI, not ``BaseHTTPMiddleware``: it only injects ``Set-Cookie``
    on the refresh path's ``response.start`` frame and does not interfere
    with SSE streaming.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope.get("path", "").endswith("/sso/auth/refresh"):
            await self.app(scope, receive, send)
            return

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start" and message.get("status") == 401:
                carrier = Response()
                clear_token_cookies(
                    carrier,
                    cookie_name=sso.cookie_name,
                    refresh_cookie_name=sso.refresh_cookie_name,
                    cookie_path=getattr(sso, "_cookie_path", "/"),
                    tenant_cookie_name=sso.tenant_cookie_name,
                    cookie_domain=getattr(sso, "_cookie_domain", None),
                )
                headers = list(message.get("headers", []))
                headers.extend(carrier.raw_headers)
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_wrapper)
        return


def install_refresh_clear_fallback(app: FastAPI) -> None:
    """挂上 :class:`_RefreshClearCookieFallback`（见其 docstring）。

    dev 假用户模式下 ``/refresh`` 永远 204，不会进 401 分支，挂不挂都无副
    作用——但为对齐 install_sso_rolling_refresh 的语义，这里同样跳过。
    """
    if SSO_DEV_FAKE_USER_ID:
        return
    app.add_middleware(_RefreshClearCookieFallback)


# ---------------------------------------------------------------------------
# current_user — the FastAPI dependency
# ---------------------------------------------------------------------------


async def current_user(request: Request) -> OAuth2AccessToken:
    """Auth dependency for protected routes.

    Thin alias for ``sso.current_user``. Kept as a module-level function
    rather than a direct re-export so the 20+ ``Depends(current_user)``
    call sites stay stable, and so future site-specific concerns (logging
    decoration, metric emission) have a single hook point.

    SDK responsibilities (so this stays one-liner):

    * token extraction (Authorization > cookie)
    * per-token introspect cache + coalesce
    * upstream isolation: SSO transport faults / 5xx → 503 not 401 (was
      previously implemented here as ``_introspect_with_upstream_isolation``,
      now lives in SDK ``SSORouter.current_user``)
    * dev-mode bypass via ``SSO_DEV_FAKE_USER_ID``
    """
    return await sso.current_user(request)


# ---------------------------------------------------------------------------
# Account allowlist — optional gate + identity-hint helper
# ---------------------------------------------------------------------------


def is_user_allowed(user_id: int) -> bool:
    """Whether ``user_id`` may use the functional API under the optional
    account whitelist.

    ``True`` when the whitelist is empty (feature OFF — the default) or the
    user is on the list. Single source of truth for BOTH the
    ``require_whitelisted_user`` gate (enforcement) and the ``/sso/auth/me``
    ``has_access`` field (so the SPA can render a clean "no access" screen
    instead of letting a non-whitelisted user hit a 403 on the first
    functional call). Reads ``config.ACCESS_WHITELIST_USER_IDS`` at call
    time so it's overridable in tests / re-read on reload.
    """
    whitelist = config.ACCESS_WHITELIST_USER_IDS
    return not whitelist or user_id in whitelist


async def require_whitelisted_user(
    user: OAuth2AccessToken = Depends(current_user),
) -> OAuth2AccessToken:
    """Authenticated-AND-allowlisted gate for the functional API.

    Layered on top of ``current_user``: the user must first authenticate,
    then — if ``ACCESS_WHITELIST_USER_IDS`` is configured — be on the list.
    An empty whitelist (the default) is the feature OFF switch: every
    authenticated user passes through, preserving prior behaviour.

    Applied to the functional routers (sessions / messages / resources /
    share / stream) in ``src.api``, NOT to ``/sso/auth/me`` — a non-whitelisted
    user can still complete SSO and see their identity, they just can't use
    anything (403 on every functional call).
    """
    if not is_user_allowed(user.user_id):
        logger.warning("access denied user_id=%d reason=not_whitelisted", user.user_id)
        raise HTTPException(403, "当前账号无访问权限")
    return user
