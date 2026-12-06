"""兜底中间件 ``_RefreshClearCookieFallback`` 测试。

背景：旧 colab-sso-sdk 的 ``/sso/auth/refresh`` 401 分支不清 cookie，缺
``colab_sso_tenant`` 的旧 session 会一直 refresh 401 → 前端白屏 + 不停跳。
这层兜底在 SDK 升级前先让 datavibe 自愈：refresh 401 时清掉三条 auth cookie，
强制下次走干净重登。SDK 升级后退化为无害的重复清除。
"""

from __future__ import annotations

import httpx
from fastapi import FastAPI, Response
from fastapi.responses import JSONResponse
from httpx import ASGITransport

from src import auth


def _app(refresh_status: int) -> FastAPI:
    app = FastAPI()

    @app.post("/sso/auth/refresh")
    async def _refresh() -> Response:
        if refresh_status == 204:
            return Response(status_code=204)
        return JSONResponse(status_code=refresh_status, content={"detail": "x"})

    app.add_middleware(auth._RefreshClearCookieFallback)
    return app


async def test_clears_three_cookies_on_refresh_401():
    app = _app(401)
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as ac:
        resp = await ac.post("/sso/auth/refresh")
    assert resp.status_code == 401
    set_cookies = resp.headers.get_list("set-cookie")
    for name in ("colab_sso_token", "colab_sso_refresh", "colab_sso_tenant"):
        cleared = next((c for c in set_cookies if c.startswith(f"{name}=")), None)
        assert cleared is not None, f"{name} 未被清除：{set_cookies}"
        assert "max-age=0" in cleared.lower(), cleared


async def test_noop_on_refresh_success():
    """204 成功时不能瞎清 cookie（否则把刚续上的 session 又清了）。"""
    app = _app(204)
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as ac:
        resp = await ac.post("/sso/auth/refresh")
    assert resp.status_code == 204
    assert not resp.headers.get_list("set-cookie")


async def test_noop_on_other_paths():
    """只作用于 /sso/auth/refresh，别的路径的 401 不该被加 Set-Cookie。"""
    app = FastAPI()

    @app.get("/api/whatever")
    async def _other() -> Response:
        return JSONResponse(status_code=401, content={"detail": "x"})

    app.add_middleware(auth._RefreshClearCookieFallback)
    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as ac:
        resp = await ac.get("/api/whatever")
    assert resp.status_code == 401
    assert not resp.headers.get_list("set-cookie")
