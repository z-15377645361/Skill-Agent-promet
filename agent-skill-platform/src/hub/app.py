"""FastAPI app 工厂：装配鉴权、路由、错误映射。

不挂 CORS / GZip：Phase 0 的消费者只有 runtime 与运维 CLI。
"""

from __future__ import annotations

import sys
import threading
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

_SRC = Path(__file__).resolve().parents[1]
if str(_SRC) not in sys.path:  # pragma: no cover - import bootstrap
    sys.path.insert(0, str(_SRC))

from _logging import get_logger  # noqa: E402
from hub.artifacts import ArtifactError, ArtifactStore  # noqa: E402
from hub.config import HubSettings  # noqa: E402
from hub.db import init_db  # noqa: E402
from hub.errors import HubError  # noqa: E402
from hub.routes import register_routes  # noqa: E402

log = get_logger("hub.app")


def create_app(settings: HubSettings | None = None) -> FastAPI:
    settings = settings or HubSettings.from_env()
    init_db(settings.db_path)
    ArtifactStore(settings.artifact_dir)

    app = FastAPI(
        title="Skill Hub",
        version="0.1.0",
        description="Agent skill registry: publish, gate, channel, resolve.",
    )
    app.state.settings = settings
    app.state.write_lock = threading.Lock()
    register_routes(app)

    if not settings.read_token:
        log.warning("[hub] HUB_READ_TOKEN unset — read endpoints are localhost-only")
    if not settings.write_token:
        log.warning("[hub] HUB_WRITE_TOKEN unset — publish endpoints return 503")

    @app.exception_handler(HubError)
    async def _hub_error(request: Request, exc: HubError) -> JSONResponse:
        _ = request
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": exc.code, "message": exc.message},
        )

    @app.exception_handler(ArtifactError)
    async def _artifact_error(request: Request, exc: ArtifactError) -> JSONResponse:
        _ = request
        return JSONResponse(
            status_code=422, content={"error": exc.code, "message": exc.message}
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        _ = request
        detail_obj: object = exc.detail
        if isinstance(detail_obj, dict):
            error = detail_obj.get("error")
            message = detail_obj.get("message", "")
            if isinstance(error, str):
                return JSONResponse(
                    status_code=exc.status_code,
                    content={"error": error, "message": str(message)},
                )
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": "http_error", "message": str(detail_obj)},
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        _ = request
        return JSONResponse(
            status_code=422,
            content={
                "error": "validation_error",
                "message": "request validation failed",
                "fields": [
                    {
                        "loc": ".".join(str(part) for part in err.get("loc", [])),
                        "type": err.get("type", ""),
                    }
                    for err in exc.errors()
                ],
            },
        )

    return app
