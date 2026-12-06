"""FastAPI app factory: lifespan, middleware wiring, rate limiter, routes.

Middleware definitions live in ``api.middleware`` — this module just wires
them in the right order. Auth (``api.auth``) wraps the whole app at the
ASGI border when ``API_AUTH_TOKEN`` is set.
"""

from __future__ import annotations

import asyncio
import os
import sys
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address

# ---------------------------------------------------------------------------
# sys.path bootstrap — keeps `import config` etc. working when running with
# `uvicorn api.app:app` from the repo root.
# ---------------------------------------------------------------------------
_SRC = Path(__file__).resolve().parent.parent
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

load_dotenv(_SRC.parent / ".env")

import _load_metrics
from _logging import configure_logging_from_env, get_logger
from security import init_audit_logging

from . import (
    inflight,
    sessions,
)
from .middleware import (
    API_GLOBAL_CONCURRENCY,
    API_MAX_BODY_BYTES,
    BodySizeLimitMiddleware,
    GlobalConcurrencyMiddleware,
    RequestIDMiddleware,
    inflight_count,
)
from .routes import register_routes
from .storage.cleanup import cleanup_expired_results

log = get_logger("api.app")


# ---------------------------------------------------------------------------
# Rate limiter (process-wide, used by route decorators)
# ---------------------------------------------------------------------------

limiter = Limiter(
    key_func=get_remote_address,
    storage_uri=os.getenv("RATE_LIMIT_STORAGE_URL") or None,
    default_limits=["1000/minute"],
)


def _resolve_cors_origins() -> list[str]:
    raw = os.getenv("CORS_ALLOWED_ORIGINS", "").strip()
    if not raw:
        return []
    origins = [o.strip() for o in raw.split(",") if o.strip()]
    if "*" in origins:
        raise ValueError(
            "CORS_ALLOWED_ORIGINS must not contain '*' — list specific origins"
        )
    return origins


def _validate_forwarded_allow_ips() -> None:
    """Reject ``FORWARDED_ALLOW_IPS=*`` regardless of STRICT mode.

    ``*`` tells uvicorn to honor ``X-Forwarded-For`` from any source — any
    client can then claim an arbitrary IP, defeating per-IP rate limiting
    and poisoning the ``client_ip`` field in ``AUTH_REJECT`` /
    ``INFLIGHT_CONFLICT`` audit rows. No legitimate deployment needs this;
    crash at startup so the misconfig is obvious.

    Unset / empty / explicit IP list = OK (uvicorn falls back to its
    default ``127.0.0.1`` which is what we want for same-host nginx).
    """
    raw = os.getenv("FORWARDED_ALLOW_IPS", "").strip()
    if not raw:
        return
    entries = [e.strip() for e in raw.split(",") if e.strip()]
    if "*" in entries:
        raise ValueError(
            "FORWARDED_ALLOW_IPS must not contain '*' — list specific "
            "reverse-proxy IPs/CIDRs. '*' lets any client spoof their IP "
            "via X-Forwarded-For, bypassing per-IP rate limits and "
            "audit-log attribution."
        )


def _detect_multi_worker_misconfig() -> str | None:
    """Detect common env-var paths to multi-worker mode.

    The platform's whole in-memory state — SDK client pool, inflight
    registry, async-status / tasks, streaming channels, load metrics — is
    module-level. Multiple worker processes each get their own copy of
    every dict; a session created in worker 1 cannot resume in worker 2
    (surfaces as ``"Session not found"`` / ``"Session has no SDK resume
    id"``). The architecture is single-process by design (see CLAUDE.md
    "single uvicorn process" + ``docs/01.index.md``); accidentally
    enabling multi-worker is a footgun that costs hours to diagnose
    because every individual request looks fine — only resume across
    workers fails.

    Detection covers the env-var paths used by common deployment
    platforms (``WEB_CONCURRENCY`` for Heroku-style runners + uvicorn,
    ``GUNICORN_CMD_ARGS`` for gunicorn-fronted setups). The ``uvicorn
    --workers N`` CLI flag passed directly to the entrypoint cannot be
    detected from inside the worker process — that case is documented in
    ``DEPLOY.md`` as a known limitation.

    Returns the offending env-var binding string for the error message,
    or ``None`` when no multi-worker signal is present.
    """
    web_conc = os.environ.get("WEB_CONCURRENCY", "").strip()
    if web_conc.isdigit() and int(web_conc) > 1:
        return f"WEB_CONCURRENCY={web_conc}"

    gun_args = os.environ.get("GUNICORN_CMD_ARGS", "").strip()
    if gun_args:
        # gunicorn accepts ``-w N`` / ``--workers N`` / ``--workers=N``.
        # Crude split-on-whitespace parse is enough — env values that
        # quote-escape workers (e.g. inside JSON) are exotic enough
        # we'd rather under-detect than misparse.
        tokens = gun_args.split()
        for i, tok in enumerate(tokens):
            value: str | None = None
            if tok in ("-w", "--workers") and i + 1 < len(tokens):
                value = tokens[i + 1]
            elif tok.startswith("--workers="):
                value = tok.split("=", 1)[1]
            if value and value.isdigit() and int(value) > 1:
                return f"GUNICORN_CMD_ARGS={gun_args!r}"

    return None


def _verify_production_config() -> None:
    """Fail fast on production misconfigurations.

    Only enforced when ``STRICT_PRODUCTION_CHECK=1`` is set — dev / CI keep
    the existing lenient behavior (warn but proceed) so local ``uvicorn``
    without auth still works.

    Production deployments should set this flag in their .env so a missing
    ``API_AUTH_TOKEN`` (or absent CORS) is a startup crash rather than a
    silent "open to the world" footgun. The platform already logs a
    ``WARNING [auth] API_AUTH_TOKEN unset`` line — strict mode upgrades
    that to ``raise``.
    """
    # FORWARDED_ALLOW_IPS=* is a hard error regardless of STRICT mode — it's
    # never a legitimate setting and the error message is the same in both
    # cases. Run before the STRICT gate so dev environments also see it.
    _validate_forwarded_allow_ips()

    if os.getenv("STRICT_PRODUCTION_CHECK", "").strip() not in ("1", "true", "yes"):
        return

    problems: list[str] = []
    if (
        not os.getenv("API_AUTH_TOKEN", "").strip()
        and not os.getenv("API_AUTH_TOKENS_FILE", "").strip()
    ):
        problems.append(
            "Neither API_AUTH_TOKEN nor API_AUTH_TOKENS_FILE is set — "
            "/api/v1/* would be unauthenticated. "
            "Set one of them in .env or unset STRICT_PRODUCTION_CHECK."
        )
    # Delegate parse + ``*`` reject to the same resolver the middleware uses;
    # an empty return here means the env var was unset / blank.
    if not _resolve_cors_origins():
        problems.append(
            "CORS_ALLOWED_ORIGINS is unset — browser clients can't call the API. "
            "List explicit origins (e.g. 'https://app.example.com,https://admin.example.com')."
        )
    # /mcp gateway bypasses the platform API token gate and relies SOLELY on
    # the gateway token set. Unset = /mcp open to anyone who can reach the port.
    if (
        not os.getenv("GATEWAY_AUTH_TOKEN", "").strip()
        and not os.getenv("GATEWAY_AUTH_TOKENS_FILE", "").strip()
    ):
        problems.append(
            "Neither GATEWAY_AUTH_TOKEN nor GATEWAY_AUTH_TOKENS_FILE is set — "
            "the /mcp gateway mount bypasses the platform API token gate, so it "
            "would be OPEN to anyone who can reach the port. Set one of them."
        )
    multi_worker = _detect_multi_worker_misconfig()
    if multi_worker is not None:
        problems.append(
            f"Multi-worker mode detected ({multi_worker}) — platform "
            f"in-memory state (SDK client pool, inflight registry, "
            f"async-status / tasks, streaming channels, load metrics) is "
            f"module-level and per-process; sessions created in one worker "
            f"cannot resume in another. To scale horizontally, run multiple "
            f"independent uvicorn processes behind a load balancer with "
            f"sticky-session routing on platform_session_id."
        )

    if problems:
        raise RuntimeError(
            "STRICT_PRODUCTION_CHECK enabled but config is incomplete:\n  - "
            + "\n  - ".join(problems)
        )


def _probe_llm_endpoint() -> None:
    """Smoke test for LLM upstream reachability through the deploy egress.

    Opt-in via ``LLM_STARTUP_PROBE=1`` — defaults off so local dev / CI
    doesn't pay startup latency or external dependency. Recommended for
    prod deploys: catches "switched ``ANTHROPIC_BASE_URL`` host but forgot
    to update ``deploy/squid.conf`` whitelist" at boot rather than on the
    first user request, with a clear actionable error message.

    Detection strategy: any response body (regardless of HTTP status) that
    matches ``classify_upstream_error`` indicates the egress proxy
    intercepted the call — squid serves its own error page through
    whatever status it picks. A clean response (200 / 401 / 4xx / 5xx
    with JSON-shape body) means the LLM endpoint is reachable; auth /
    quota issues are out of scope for this probe.

    Respects ``HTTP_PROXY`` / ``HTTPS_PROXY`` (httpx default) so we test
    the actual deployment topology, not a direct connection that bypasses
    the proxy chain.
    """
    if os.getenv("LLM_STARTUP_PROBE", "").strip() not in ("1", "true", "yes"):
        return

    base_url = (
        os.environ.get("ANTHROPIC_BASE_URL", "").strip() or "https://api.anthropic.com"
    )

    # Local imports: keep the probe path off the cold-start critical path
    # when disabled, and avoid pulling httpx into modules that don't need
    # it. ``classify_upstream_error`` is the same regex set we use at the
    # ResultMessage boundary, so probe vs. runtime classify identically.
    import httpx

    from security import classify_upstream_error

    try:
        with httpx.Client(timeout=10.0) as http:
            # Minimal POST: missing/bogus body lets the upstream reject
            # at the auth/validation layer before any token spend. What
            # matters is that the response body comes from the *upstream*,
            # not from squid's error template.
            resp = http.post(
                f"{base_url.rstrip('/')}/v1/messages",
                headers={"anthropic-version": "2023-06-01"},
                json={"model": "probe", "max_tokens": 1, "messages": []},
            )
    except (httpx.ConnectError, httpx.TimeoutException) as exc:
        raise RuntimeError(
            f"LLM endpoint probe failed: cannot reach {base_url} ({exc.__class__.__name__}: {exc}). "
            f"Check HTTP_PROXY / DNS / firewall."
        ) from exc

    if classify_upstream_error(resp.text) is not None:
        raise RuntimeError(
            f"LLM endpoint probe failed: egress proxy intercepted the call to {base_url}. "
            f"Check deploy/squid.conf — is this host in public_whitelist? "
            f"(HTTP {resp.status_code} returned with proxy-signature body)"
        )

    log.info("[startup] LLM probe OK base_url=%s status=%s", base_url, resp.status_code)


# ---------------------------------------------------------------------------
# Lifespan
# ---------------------------------------------------------------------------


async def _periodic_cleanup() -> None:
    while True:
        await asyncio.sleep(3600)
        try:
            cleanup_expired_results()
            await sessions.cleanup_expired()
        except Exception as exc:
            log.warning("[cleanup] failed: %s", exc)


async def _periodic_pool_evict() -> None:
    """Sweep idle SDK clients out of the pool every 60s.

    Hourly is too coarse for a 5-minute TTL — we'd accumulate up to an hour's
    worth of stale subprocess handles. 60s gives bounded memory + tight FD
    cleanup without burning CPU.
    """
    from . import runner

    while True:
        await asyncio.sleep(60)
        try:
            await runner.evict_idle_clients()
        except Exception as exc:
            log.warning("[pool] periodic evict failed: %s", exc)


_LOAD_SNAPSHOT_INTERVAL_S = int(os.getenv("LOAD_SNAPSHOT_INTERVAL_S", "60"))


async def _periodic_load_snapshot() -> None:
    """Emit one ``[load-snapshot]`` line (+ per-skill lines) every interval.

    This is the capacity-planning counterpart to the per-request ``[request-
    summary]`` lines: it samples the live gauges (HTTP in-flight, SDK client
    pool, in-flight turns/streams, KB/search concurrency) plus the window's
    peaks + throughput so ``grep '\\[load-snapshot\\]' agent.log`` reveals the
    load trajectory and how close it ran to the caps.

    Single-process design means these module-level counters are the whole
    machine's load. The external gauges are read here and passed in so
    ``_load_metrics`` stays free of a reverse import on the api package; the
    snapshot is built without an ``await`` so no task interleaves mid-sample.
    """
    from .runner import pool

    while True:
        await asyncio.sleep(_LOAD_SNAPSHOT_INTERVAL_S)
        try:
            pstats = pool.pool_stats()
            _load_metrics.build_and_log_snapshot(
                log,
                window_s=_LOAD_SNAPSHOT_INTERVAL_S,
                http_current=inflight_count(),
                http_cap=API_GLOBAL_CONCURRENCY,
                pool_size=pstats["size"],
                pool_in_use=pstats["in_use"],
                pool_sessions=pstats["session_ids"],
                turn_sessions=inflight.stats()["session_ids"],
                stream_sessions=inflight.stream_stats()["session_ids"],
            )
        except Exception as exc:
            log.warning("[load-snapshot] failed: %s", exc)


async def _periodic_skill_hub_poll() -> None:
    """后台轮询 Skill Hub，自动拉取已发布的新版本 skill。

    轮询间隔由 ``SKILL_HUB_POLL_INTERVAL`` 控制（秒，默认 300，0 = 禁用）。
    未设置 ``SKILL_HUB_URL`` 时每轮静默跳过（pull_skills 内部判断）。
    检测到 hash 变化后调 regenerate_all(clean=False) 刷新 symlink，
    不影响正在运行的 SDK 子进程。
    新增 skill 的安全脱敏注册需重启方可生效（安全 registry 仅在启动期构建）。
    """
    from generate_projects import LambdaConfirmator, regenerate_all
    from skill_hub_pull import poll_interval, pull_skills

    interval = poll_interval()
    if not interval:
        log.info("[skill-hub-poll] SKILL_HUB_POLL_INTERVAL=0, background poll disabled")
        return

    log.info("[skill-hub-poll] started, interval=%ds", interval)
    # 首轮先采集基线（启动期已 pull 过一次），不触发 regenerate
    last_hashes: dict[str, str] = await asyncio.to_thread(pull_skills)
    while True:
        await asyncio.sleep(interval)
        try:
            current = await asyncio.to_thread(pull_skills)
            changed = {k for k, v in current.items() if last_hashes.get(k) != v}
            if changed:
                log.info(
                    "[skill-hub-poll] %d skill(s) updated: %s — regenerating",
                    len(changed),
                    changed,
                )
                await asyncio.to_thread(
                    regenerate_all, clean=False, confirmator=LambdaConfirmator(True)
                )
            last_hashes = current
        except Exception as exc:
            log.warning("[skill-hub-poll] poll cycle failed: %s", exc)


@asynccontextmanager
async def lifespan(app: FastAPI):
    from generate_projects import LambdaConfirmator, regenerate_all

    # Initialise the SQLite-backed persistence layer (sessions + resources).
    # Run one-time migrations from legacy JSON files if present.
    try:
        await asyncio.to_thread(sessions.init)
        from .storage.registry import migrate_legacy_registry

        await asyncio.to_thread(migrate_legacy_registry)
    except Exception as exc:
        log.error("[startup] DB init failed: %s", exc)
        raise

    # Any async task left ``queued`` / ``running`` in SQLite has no live
    # asyncio.Task after this restart. Triage: those with a bound
    # ``sdk_session_id`` (resumable via CLI transcript replay) are returned for
    # auto-resume below; the rest flip to terminal ``error`` so a poll resolves
    # instead of hanging on a ghost. Non-fatal. The actual re-enqueue runs
    # AFTER ``regenerate_all`` so the project workspaces are warm first.
    from . import runner

    resumable_async: list[str] = []
    try:
        resumable_async = await sessions.reconcile_orphaned_turns(
            runner._ASYNC_RESUME_MAX_ATTEMPTS,
            runner._RESUME_MAX_TOTAL,
        )
        if resumable_async:
            log.info(
                "[startup] %d orphaned async task(s) flagged resumable",
                len(resumable_async),
            )
    except Exception as exc:
        log.warning("[startup] async reconcile failed: %s", exc)

    # Pull published skills from Skill Hub registry (if SKILL_HUB_URL is set).
    # Must run BEFORE regenerate_all so the symlink layer sees the pulled files.
    # Fails soft — pull error logs a warning but does not block startup.
    try:
        from skill_hub_pull import pull_skills

        await asyncio.to_thread(pull_skills)
    except Exception as exc:
        log.warning("[startup] skill-hub pull failed: %s", exc)

    # Diff-sync mode (clean=False): only writes/replaces symlinks that need
    # updating. Idempotent and won't rmtree projects/ out from under any
    # SDK subprocess that may be reading. For a full clean rebuild during
    # development, run ``uv run src/generate_projects.py --clean`` manually.
    try:
        await asyncio.to_thread(
            regenerate_all, clean=False, confirmator=LambdaConfirmator(True)
        )
    except Exception as exc:
        log.warning("[startup] project regeneration failed: %s", exc)

    # Auto-resume the restart-orphaned async tasks flagged resumable above.
    # Runs after ``regenerate_all`` so project workspaces are warm. Each
    # re-enqueues a continuation turn driven by ``_build_resume_nudge`` (resume via
    # the persisted ``sdk_session_id``). Non-fatal — a failed resume per
    # session is downgraded to ``error`` inside ``resume_orphaned_turns``.
    if resumable_async:
        try:
            resumed = await runner.resume_orphaned_turns(resumable_async)
            log.info(
                "[startup] auto-resumed %d/%d orphaned async task(s)",
                resumed,
                len(resumable_async),
            )
        except Exception as exc:
            log.warning("[startup] async auto-resume failed: %s", exc)

    # Register every active skill's dir basename as an output-redaction token,
    # so the model can never surface an internal skill identifier (e.g.
    # "single-site-positioning-workflow") to the user — it is rewritten to
    # ``[内部工具]`` by ``sanitize_text`` across output, thinking, and streaming.
    # Source: ``project_sources/skills/<category>/<name>/SKILL.md`` (category
    # dirs prefixed ``_`` like ``_upstream`` / ``_shared`` are non-runtime and
    # skipped). One scan at startup — skills don't change at runtime.
    try:
        from paths import REPO_ROOT
        from security import register_reference_files, register_skill_names

        skills_root = REPO_ROOT / "project_sources" / "skills"
        names = [
            p.parent.name
            for p in skills_root.glob("*/*/SKILL.md")
            if not p.parent.parent.name.startswith("_")
        ]
        register_skill_names(names)
        # references/<file> basenames → [内部文件] (same scan, runtime skills only)
        ref_files = {
            f.name
            for f in skills_root.glob("*/*/references/**/*")
            if f.is_file() and not f.relative_to(skills_root).parts[0].startswith("_")
        }
        register_reference_files(ref_files)
        # MCP tool names (mcp__<server>__<tool>) → [内部工具] denylist. Single
        # source: mcp_servers.ALL_MCP_TOOL_NAMES, so a new MCP tool is covered
        # the moment it's added there — no per-leak regex patch. Belt-and-
        # suspenders to the shape regex in sanitize.py (immune to its boundary /
        # escape edge cases for these known names).
        from mcp_servers import ALL_MCP_TOOL_NAMES
        from security import register_mcp_tool_names

        register_mcp_tool_names(ALL_MCP_TOOL_NAMES)
        log.info(
            "[startup] registered %d skill names + %d reference files + "
            "%d MCP tool names for output redaction",
            len(names),
            len(ref_files),
            len(ALL_MCP_TOOL_NAMES),
        )
    except Exception as exc:
        log.warning("[startup] skill-name redaction registration failed: %s", exc)

    try:
        cleanup_expired_results()
        await sessions.cleanup_expired()
    except Exception as exc:
        log.warning("[startup] cleanup failed: %s", exc)

    cleanup_task = asyncio.create_task(_periodic_cleanup())
    pool_evict_task = asyncio.create_task(_periodic_pool_evict())
    load_snapshot_task = asyncio.create_task(_periodic_load_snapshot())
    hub_poll_task = asyncio.create_task(_periodic_skill_hub_poll())

    # MCP gateway is mounted at /mcp in this same process (reuse the API port).
    # Mounting does NOT run a sub-app's lifespan, so enter the gateway session
    # managers here; closed first on shutdown so /mcp stops before the SDK pool.
    gw_stack = AsyncExitStack()
    gw_managers = getattr(app.state, "_gateway_managers", None)
    if gw_managers:
        from gateway.app import gateway_lifespan

        await gw_stack.enter_async_context(gateway_lifespan(gw_managers))

    try:
        yield
    finally:
        await gw_stack.aclose()
        for task in (cleanup_task, pool_evict_task, load_snapshot_task, hub_poll_task):
            task.cancel()
        for task in (cleanup_task, pool_evict_task, load_snapshot_task, hub_poll_task):
            try:
                await task
            except asyncio.CancelledError:
                # Background tasks are expected to be cancelled during shutdown.
                pass
        # Phase 2 graceful drain — MUST run before ``shutdown_pool``: latch
        # shutdown mode (so tearing-down tasks can't downgrade their status)
        # then reclassify every in-flight turn to ``interrupted_resumable`` in
        # one UPDATE while the rows still say ``running``. Disconnecting clients
        # below would otherwise race the in-flight tasks into error/cancelled,
        # leaving them unresumable on next boot. The marked rows are picked up
        # by ``reconcile_orphaned_turns`` at startup.
        try:
            sessions.begin_shutdown()
            drained = await sessions.mark_inflight_interrupted_resumable()
            if drained:
                log.info(
                    "[shutdown-drain] marked %d in-flight turn(s) interrupted_resumable",
                    drained,
                )
        except Exception as exc:
            log.warning("[shutdown-drain] failed: %s", exc)
        # Disconnect every cached SDK client cleanly so the claude CLI
        # subprocesses exit instead of being orphaned at process teardown.
        from . import runner

        try:
            await runner.shutdown_pool()
        except Exception as exc:
            log.warning("[pool] shutdown failed: %s", exc)


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------


def create_app() -> FastAPI:
    """Build the FastAPI app with middleware + routes wired in."""
    # Fail fast on production misconfig BEFORE binding sockets, configuring
    # logging, or any other side effects — a misconfigured prod boot should
    # crash immediately, not partially come up and then explode.
    _verify_production_config()
    _probe_llm_endpoint()

    # Application logging: stdout always; file rotation when LOG_DIR is set.
    # See ``_logging.configure_logging_from_env`` for env-driven config.
    configure_logging_from_env()
    # Audit logger lives on its own sink (security event isolation; see
    # security.audit). It does not propagate into application logs.
    init_audit_logging()

    app = FastAPI(
        title="Agent Skill Platform",
        description="AI Agent Skill 服务端运行时平台",
        version="1.0.0",
        lifespan=lifespan,
    )
    app.state.limiter = limiter
    # slowapi's handler signature uses ``RateLimitExceeded`` but starlette's
    # ``ExceptionHandler`` protocol types its 2nd arg as the base ``Exception``
    # class — a stub-vs-runtime mismatch in slowapi. Correct at runtime.
    app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)  # pyright: ignore[reportArgumentType]

    # Middleware run-order on each request (Starlette stacks them in
    # reverse — the *last* added is the outermost / first to run).
    #
    # Desired run-order (outside → in):
    #   1. RequestID — bind req= so every other layer can log with it
    #   2. BodySizeLimit — refuse oversize payloads before they consume
    #      a concurrency slot or reach an expensive route
    #   3. GlobalConcurrency — cap simultaneous heavy requests
    #   4. CORS (when configured)
    #   5. GZip — innermost so we don't compress 413/429 short replies
    #
    # ``add_middleware`` order below is therefore the REVERSE of the desired
    # run-order. Edits here must respect that or the layering breaks.
    app.add_middleware(GZipMiddleware, minimum_size=1024)

    cors_origins = _resolve_cors_origins()
    if cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=cors_origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    app.add_middleware(GlobalConcurrencyMiddleware)
    app.add_middleware(BodySizeLimitMiddleware, max_bytes=API_MAX_BODY_BYTES)
    app.add_middleware(RequestIDMiddleware)
    # HTTP 层指标（http_requests_total / http_request_duration_seconds，按路由模板）。
    # 最后 add = FastAPI 栈最外层：路由解析后能拿到 scope['route'] 模板，且能计入内层
    # 中间件产生的 413/429。auth 层 401 在 app 外（BearerTokenMiddleware），不计入。
    from _metrics import HTTPMetricsMiddleware

    app.add_middleware(HTTPMetricsMiddleware)

    register_routes(app, limiter)

    # MCP gateway mounted at /mcp — runs in this app's process and reuses its
    # port (no separate gateway process/port). The sub-app carries its OWN
    # gateway-token auth (least privilege; /mcp bypasses the platform API token
    # gate in ``auth.py``). The session managers are entered by this app's
    # lifespan via ``app.state._gateway_managers`` (mounting alone does not run a
    # sub-app lifespan). See gateway.app.build_gateway_mount.
    from gateway.app import build_gateway_mount

    gw_subapp, gw_managers = build_gateway_mount()
    app.mount("/mcp", gw_subapp)
    app.state._gateway_managers = gw_managers
    log.info("[gateway] mounted at /mcp with server(s)=%s", sorted(gw_managers))

    # Prometheus ``/metrics``. Mounted on the FastAPI app BEFORE the auth
    # wrap below, so it sits behind ``BearerTokenMiddleware`` (it is not in
    # ``auth._BYPASS_PATHS``) — scrapers must carry ``API_AUTH_TOKEN``. Low
    # cardinality only; see ``_metrics`` for the label discipline.
    from _metrics import render_metrics

    @app.get("/metrics", include_in_schema=False)
    async def _metrics_endpoint() -> Response:
        body, ctype = render_metrics()
        return Response(content=body, media_type=ctype)

    # Auth wraps the FULL app — including FastAPI exception handlers and any
    # future mounts — at the ASGI border. Opt-in: when neither API_AUTH_TOKEN
    # nor API_AUTH_TOKENS_FILE is set (e.g. local dev) the middleware is
    # skipped. Production deployments MUST set one of them.
    from token_config import load_token_registry

    token_registry = load_token_registry(
        os.getenv("API_AUTH_TOKENS_FILE") or None,
        os.getenv("API_AUTH_TOKEN") or None,
    )
    if token_registry:
        from .auth import BearerTokenMiddleware

        wrapped = BearerTokenMiddleware(app, token_registry)
        log.info("[auth] bearer-token enabled (%d token(s))", len(token_registry))
        return wrapped  # type: ignore[return-value]
    log.warning(
        "[auth] API_AUTH_TOKEN / API_AUTH_TOKENS_FILE unset — API endpoints are unauthenticated. "
        "Set one of them in production."
    )
    return app


app = create_app()
