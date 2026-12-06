"""路由装配。"""

from __future__ import annotations

from fastapi import FastAPI

from hub.routes import channels, registry, skills


def register_routes(app: FastAPI) -> None:
    app.include_router(registry.router)
    app.include_router(skills.router)
    app.include_router(channels.router)


__all__ = ["register_routes"]
