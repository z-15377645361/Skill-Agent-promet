"""Datavibe Backend — FastAPI app factory.

Structure:

    main.py                     this file: app factory + lifespan + middleware + router include
    config.py                   env-driven settings + business→(project,skill) mapping + startup validation
    observability.py            request_id contextvar + ASGI middleware + JSON/text logging
    migrations.py               in-house schema migrations runner
    models.py                   Pydantic schemas for the public API
    sessions.py                 SQLite session/messages persistence
    agent.py                    HTTP client to agent-skill-platform
    auth.py                     SSO router + current_user dependency + upstream isolation
    security.py                 response-header hardening (CSRF moved to SDK install_csrf_protection)
    ratelimit.py                per-user 429 budget on POST /messages
    pubsub.py                   in-process SSE registry (subscribers + producers)
    streaming.py                producers + frame translator (drives the platform SSE)
    api/                        HTTP route handlers grouped by concern
        auth_me.py
        sessions.py
        messages.py
        resources.py
        stream.py
        health.py

Architecture:

    frontend  <-SSE+HTTP->  datavibe-backend  <-HTTP/SSE->  agent-skill-platform

Responsibilities live behind clear seams: auth + CSRF in front, route
handlers in api/, in-process SSE plumbing in pubsub + streaming, DB in
sessions, platform client in agent. main.py only assembles them.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
import traceback
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

# Ensure the project root is on the path (one level above src/).
_root = Path(__file__).resolve().parent.parent
if str(_root) not in sys.path:
    sys.path.insert(0, str(_root))

from colab_sso.fastapi import install_csrf_protection
from fastapi import FastAPI, Request, Response
from fastapi.exception_handlers import http_exception_handler
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from src import pubsub
from src.agent import close_pool
from src.api import api_router
from src.auth import (
    install_refresh_clear_fallback,
    install_sso_rolling_refresh,
    install_sso_routes,
)
from src.config import (
    CORS_ALLOWED_ORIGINS,
    CSRF_ALLOWED_ORIGINS,
    DATAVIBE_PORT,
    ConfigError,
    validate_for_startup,
)
from src.metrics import HTTPMetricsMiddleware, render_metrics
from src.observability import (
    RequestIDMiddleware,
    request_id_var,
    setup_logging_from_env,
)
from src.results import init_results_dir
from src.security import SecurityHeadersMiddleware
from src.sessions import init_db
from src.streaming import reconcile_orphaned_turns

# Configure logging at import time so every later logger inherits.
# Driven by env vars (DATAVIBE_LOG_FORMAT / DATAVIBE_LOG_LEVEL /
# DATAVIBE_LOG_DIR) — see src/observability.py for the contract.
# Stdout-only by default (right for containerised deploys); set
# DATAVIBE_LOG_DIR for on-disk midnight-rotated archives.
setup_logging_from_env()

logger = logging.getLogger("datavibe")

# 强引用启动后台任务，防止 asyncio GC 掉协程（同 results._pending_tasks 模式）。
_startup_tasks: set[asyncio.Task] = set()


@asynccontextmanager
async def lifespan(app: FastAPI):
    """App startup/shutdown.

    Startup:
      - validate config (fail-fast on missing prod env)
      - run pending DB migrations

    Shutdown (best-effort, in order):
      - cancel in-flight SSE producers so SIGTERM doesn't tear streams
        mid-frame; producers honour ``CancelledError`` cleanly
      - close the shared httpx pool
    """
    try:
        validate_for_startup()
    except ConfigError as exc:
        logger.error("startup aborted reason=config detail=%s", exc)
        raise

    await init_db()
    init_results_dir()
    # 重启续跑：后台扫描上次重启遗留的 in-flight turn，从平台对账回本地。
    # 不 await——不能拖慢 /ready；强引用持有防 asyncio GC。
    _reconcile = asyncio.create_task(reconcile_orphaned_turns())
    _startup_tasks.add(_reconcile)
    _reconcile.add_done_callback(_startup_tasks.discard)
    logger.info("startup complete phase=ready")
    try:
        yield
    finally:
        await pubsub.cancel_all_producers()
        await close_pool()
        logger.info("shutdown complete")


# ``root_path`` tells FastAPI it's mounted under a path prefix at the
# proxy layer (e.g. ``/be`` behind the nginx ``location /be/ { proxy_pass
# ...; }`` block). FastAPI uses the value when generating absolute URLs
# so OAuth callback URLs, ``Location:`` redirects, and OpenAPI docs all
# include the prefix. nginx can already strip the prefix on the way IN,
# but URLs the backend GENERATES (callback URL handed to SSO, 302
# Location header) must include it — that's what this knob does.
#
# Empty default = root mount (no proxy prefix); set ``ROOT_PATH=/be`` in
# the environment for the recommended path-prefixed deploy.
ROOT_PATH = os.getenv("ROOT_PATH", "")

app = FastAPI(
    title="Datavibe Backend",
    description="SSE-first conversation workflow backend for YS Insight",
    version="0.1.0",
    root_path=ROOT_PATH,
    lifespan=lifespan,
)


# --- Middleware order ------------------------------------------------------
#
# Starlette applies user_middleware in registration order such that the
# LAST registered is the OUTERMOST. So the request flows:
#
#   request_id → security_headers → csrf → sso_rolling → cors → app
#
# That ordering is what we want:
#
#   * RequestID first so every subsequent middleware/log line sees the id
#     (including rolling-refresh's "refresh failed" warnings).
#   * Security headers next so they're stamped on EVERY response, including
#     CORS / CSRF rejections.
#   * CSRF before the SSO rolling refresh — a hostile origin gets 403'd
#     before any /oauth2/token introspect or refresh call happens.
#   * SSO rolling refresh next (inside CSRF, outside CORS): silent
#     /oauth2/token call when the access_token cookie is near expiry,
#     piggy-backed Set-Cookie on the response so the frontend never sees
#     401-from-expiry. See src/auth.py::install_sso_rolling_refresh.
#   * CORS innermost so preflight OPTIONS short-circuits with the right
#     allow-origin headers.
#
# RequestID + SecurityHeaders are pure ASGI (avoid the BaseHTTPMiddleware
# response-buffering footgun on SSE). CSRF is BaseHTTPMiddleware — that's
# fine, it doesn't touch streaming bodies. RollingCookieMiddleware is
# pure ASGI (SDK uses raw ASGI specifically so SSE bodies pass through
# untouched).
#
# Logout cache eviction was previously a separate middleware here; it
# moved into the SDK's ``SSO.revoke_token`` (per-token cache removal) and
# logout-all callback chain when colab-sso-sdk 0.0.1 took over caching.
if CORS_ALLOWED_ORIGINS:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=CORS_ALLOWED_ORIGINS,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

install_sso_rolling_refresh(app)
# 兜底：/sso/auth/refresh 401 时清掉 auth cookie，强制干净重登（避免旧 session
# 缺 tenant cookie 反复撞 401 死循环）。新版 SDK 自带此行为后可移除。见 auth.py。
install_refresh_clear_fallback(app)
install_csrf_protection(app, allowed_origins=CSRF_ALLOWED_ORIGINS)
app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(RequestIDMiddleware)
# HTTP 指标（最外层 = 路由解析后拿到模板，且计入内层中间件产生的错误）。纯 ASGI，SSE 安全。
app.add_middleware(HTTPMetricsMiddleware)


# --- 401 → SSO login redirect (browser-navigation only) --------------------
#
# Backend endpoints (most notably the reverse-proxied resource URLs)
# are designed to be browser-addressable. When a user pastes such a URL
# into the address bar without an SSO cookie, the SDK raises
# ``HTTPException(401, "缺少 access token")`` and the user sees raw JSON.
# This handler bounces those navigations to ``/sso/auth/login?next=...`` so
# the user lands back at the original URL after SSO completes.
#
# JS clients (the frontend's fetch wrapper, EventSource, ``<img>``) still
# get the default JSON 401: their requests don't carry the navigation
# signals below, so the existing ``datavibeApi.redirectToLogin()``
# interceptor keeps handling them. Don't blanket-redirect — it would
# break axios/SWR error handling and SSE reconnect logic.


def _is_top_level_navigation(request: Request) -> bool:
    """Return True iff this looks like a top-level browser navigation.

    Signals, in order of trust:
      * ``Sec-Fetch-Mode: navigate`` — Fetch Metadata spec; modern browsers
        set it on address-bar entry and link clicks only. ``fetch()`` /
        EventSource / ``<img>`` / ``<script>`` get ``cors`` / ``no-cors``.
      * ``Accept`` starting with ``text/html`` — fallback for clients
        missing Fetch Metadata. Top-level nav sends ``text/html`` first
        in the q-list; JS fetch defaults to ``*/*``, EventSource sends
        ``text/event-stream``, image sends ``image/*``.
    """
    if request.headers.get("sec-fetch-mode") == "navigate":
        return True
    return request.headers.get("accept", "").startswith("text/html")


@app.exception_handler(StarletteHTTPException)
async def _auth_redirect_handler(
    request: Request,
    exc: StarletteHTTPException,
):
    """Bounce 401 on top-level navigation to ``/sso/auth/login``; otherwise default JSON.

    ``root_path`` (e.g. ``/be`` behind nginx) is preserved on the
    Location header so the redirect lands at the correctly-prefixed
    login endpoint instead of falling off the proxy mount.
    """
    if exc.status_code == 401 and _is_top_level_navigation(request):
        prefix = request.scope.get("root_path", "")
        next_url = str(request.url)
        return RedirectResponse(
            f"{prefix}/sso/auth/login?next={quote(next_url, safe='')}",
            status_code=302,
        )
    return await http_exception_handler(request, exc)


# --- Global exception handler ----------------------------------------------
#
# FastAPI handles ``HTTPException`` / ``RequestValidationError`` cleanly
# already. This handler catches the rest — uncaught Python exceptions —
# so the response is always a sanitized JSON body that includes the
# request_id (so the user can quote it when reporting). Without this,
# tracebacks could leak through Starlette's default 500 page (varies by
# Starlette version) and the request_id never reaches the user.


@app.exception_handler(Exception)
async def _unhandled_exception(request: Request, exc: Exception) -> JSONResponse:
    rid = request_id_var.get()
    logger.error(
        "unhandled exception on %s %s\n%s",
        request.method,
        request.url.path,
        "".join(traceback.format_exception(exc)),
    )
    return JSONResponse(
        status_code=500,
        content={"detail": "Internal server error", "request_id": rid},
        # Re-emit the request id on the body's response too. The
        # RequestIDMiddleware already adds the header; duplicating into
        # the JSON makes it copy-pasteable from a screenshot.
        headers={"X-Request-ID": rid},
    )


# --- Routes ----------------------------------------------------------------
install_sso_routes(app)  # /sso/auth/* (SDK-provided)
app.include_router(api_router)  # /sso/auth/me + /api/* + /health + /ready


# Prometheus 出口：公开（无 current_user 依赖，像 /health），普通路由用 generate_latest
# 返回纯文本（本服务无 GZipMiddleware，无双重 gzip 问题）。Prometheus 经内网 IP 抓取。
@app.get("/metrics", include_in_schema=False)
async def _metrics_endpoint() -> Response:
    body, ctype = render_metrics()
    return Response(content=body, media_type=ctype)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("src.main:app", host="0.0.0.0", port=DATAVIBE_PORT, reload=False)
