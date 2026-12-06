"""MCP gateway ASGI app: re-host platform MCP servers over streamable-http.

Each enabled server keeps its own name and is mounted at ``/<name>`` so the
tool names a connecting client sees (``mcp__<name>__<tool>``) match the
platform runtime exactly. Single source of truth: we host the very objects
``build_xxx_server()`` returns; no tool logic or schema is duplicated here.

The gateway is ALWAYS mounted into the platform API app (reuse its port) via
``build_gateway_mount`` → ``app.mount("/mcp", sub_app)`` — there is no separate
gateway port/process, in dev or prod. The sub-app carries the routes + its OWN
gateway-token auth (least privilege: an author token reaches the tools, never
``/api/v1``) but NO lifespan: mounting does not run a sub-app's lifespan, so the
platform app MUST drive ``gateway_lifespan(managers)`` to enter the session
managers.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any

from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route

from _logging import get_logger
from mcp_servers import GATEWAY_SERVER_BUILDERS
from mcp_servers.descriptors import gateway_tool_names_by_server

from .auth import BearerAuthMiddleware, load_gateway_tokens

logger = get_logger(__name__)

# server name -> its tool names, for the /catalog listing. Derived from the
# same descriptors as GATEWAY_SERVER_BUILDERS so the catalog cannot drift from
# the hosted servers.
_TOOL_NAMES_BY_SERVER: dict[str, tuple[str, ...]] = gateway_tool_names_by_server()

assert set(_TOOL_NAMES_BY_SERVER) == set(GATEWAY_SERVER_BUILDERS), (
    f"_TOOL_NAMES_BY_SERVER and GATEWAY_SERVER_BUILDERS are out of sync: {set(_TOOL_NAMES_BY_SERVER) ^ set(GATEWAY_SERVER_BUILDERS)}"
)


def build_gateway_managers(
    builders: dict[str, Callable[[], dict[str, Any] | None]] | None = None,
) -> dict[str, StreamableHTTPSessionManager]:
    """Instantiate a StreamableHTTP session manager per enabled server.

    A builder returning ``None`` (server's credentials/runtime absent) is
    skipped — the gateway hosts only what is actually configured.
    """
    builders = builders if builders is not None else GATEWAY_SERVER_BUILDERS
    managers: dict[str, StreamableHTTPSessionManager] = {}
    for name, builder in builders.items():
        cfg = builder()
        if cfg is None:
            logger.info("[gateway-start] server %r not configured — skipped", name)
            continue
        managers[name] = StreamableHTTPSessionManager(
            app=cfg["instance"], stateless=True
        )
    return managers


def _handler(mgr: StreamableHTTPSessionManager) -> Callable[..., Any]:
    async def handle(scope: Any, receive: Any, send: Any) -> None:
        await mgr.handle_request(scope, receive, send)

    return handle


def _gateway_routes(managers: dict[str, StreamableHTTPSessionManager]) -> list[Any]:
    async def health(_req: Request) -> JSONResponse:
        return JSONResponse({"status": "ok", "servers": sorted(managers)})

    async def catalog(_req: Request) -> JSONResponse:
        return JSONResponse(
            {
                name: list(_TOOL_NAMES_BY_SERVER.get(name, ()))
                for name in sorted(managers)
            }
        )

    routes: list[Any] = [Route("/health", health), Route("/catalog", catalog)]
    routes += [Mount(f"/{name}", app=_handler(mgr)) for name, mgr in managers.items()]
    return routes


@asynccontextmanager
async def gateway_lifespan(managers: dict[str, StreamableHTTPSessionManager]):
    """Enter every session manager's ``run()`` for the duration of the app.

    Used by the standalone app's lifespan AND driven by the platform app's
    lifespan for the mounted shape (mounting alone does not run a sub-app
    lifespan).
    """
    async with AsyncExitStack() as stack:
        for mgr in managers.values():
            await stack.enter_async_context(mgr.run())
        logger.info("[gateway-start] hosting servers=%s", sorted(managers))
        yield


def build_gateway_mount(
    builders: dict[str, Callable[[], dict[str, Any] | None]] | None = None,
    registry: dict[str, str] | None = None,
) -> tuple[Starlette, dict[str, StreamableHTTPSessionManager]]:
    """Sub-app for ``app.mount("/mcp", sub_app)`` inside the platform API app.

    Returns ``(sub_app, managers)``. The sub-app carries the gateway routes +
    its OWN bearer-token auth (gateway tokens, independent of platform API
    tokens — least privilege) but has NO lifespan: the caller MUST run
    ``gateway_lifespan(managers)`` from the parent app's lifespan, because
    Starlette does not run a mounted sub-app's lifespan.
    """
    managers = build_gateway_managers(builders)
    registry = registry if registry is not None else load_gateway_tokens()
    app = Starlette(routes=_gateway_routes(managers))
    app.add_middleware(BearerAuthMiddleware, registry=registry)
    return app, managers
