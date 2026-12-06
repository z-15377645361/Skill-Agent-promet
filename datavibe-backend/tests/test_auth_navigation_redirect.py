"""401 → /sso/auth/login 跳转（顶层浏览器导航）测试。

用户把资源 URL 粘贴到地址栏时，浏览器没有 SSO cookie，后端会
``HTTPException(401)``。默认 FastAPI 行为是吐裸 JSON ``{"detail":
"缺少 access token"}``，用户体验是一脸懵。``main._auth_redirect_handler``
通过 content negotiation 把这种情况识别成顶层导航并 302 到
``/sso/auth/login?next=<原 URL>``，登录后回到原位。

JS 客户端（前端 fetch / EventSource / ``<img>``）必须保持 401 JSON，
否则 axios/SWR 错误处理和 SSE reconnect 都会炸——前端 interceptor
自己有重定向逻辑（``datavibeApi.redirectToLogin()``）。
"""

from __future__ import annotations

import os
from unittest.mock import patch

import httpx
import pytest
from fastapi import HTTPException
from httpx import ASGITransport

from src import auth, main, sessions
from tests.conftest import TMP_DB_PATH


@pytest.fixture(autouse=True)
async def _isolate():
    if os.path.exists(TMP_DB_PATH):
        os.unlink(TMP_DB_PATH)
    await sessions.init_db()
    # 关掉 dev bypass，否则 current_user 直接合成假 token，401 永远走不到。
    with patch.object(auth, "SSO_DEV_FAKE_USER_ID", 0):
        yield


async def _unauthorized(_request):
    raise HTTPException(status_code=401, detail="缺少 access token")


async def test_sec_fetch_mode_navigate_redirects_to_login():
    """Sec-Fetch-Mode: navigate（浏览器地址栏粘贴）+ 401 → 302 跳登录。"""
    with patch.object(auth.sso, "current_user", _unauthorized):
        async with httpx.AsyncClient(
            transport=ASGITransport(app=main.app),
            base_url="http://test",
        ) as client:
            resp = await client.get(
                "/sso/auth/me",
                headers={"sec-fetch-mode": "navigate"},
            )

    assert resp.status_code == 302
    location = resp.headers["location"]
    assert location.startswith("/sso/auth/login?next=")
    # next 参数携带原 URL，登录后能回到访问点
    assert "http%3A%2F%2Ftest%2Fsso%2Fauth%2Fme" in location


async def test_accept_text_html_redirects_to_login():
    """没有 Sec-Fetch-Mode（旧浏览器）+ Accept 以 text/html 开头 → 302 跳登录。"""
    with patch.object(auth.sso, "current_user", _unauthorized):
        async with httpx.AsyncClient(
            transport=ASGITransport(app=main.app),
            base_url="http://test",
        ) as client:
            resp = await client.get(
                "/sso/auth/me",
                headers={
                    "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                },
            )

    assert resp.status_code == 302
    assert resp.headers["location"].startswith("/sso/auth/login?next=")


async def test_json_fetch_stays_401_json():
    """JS fetch（Accept: */* 或 application/json，无 Sec-Fetch-Mode: navigate）
    → 保持 401 JSON，前端 interceptor 接管。"""
    with patch.object(auth.sso, "current_user", _unauthorized):
        async with httpx.AsyncClient(
            transport=ASGITransport(app=main.app),
            base_url="http://test",
        ) as client:
            resp = await client.get(
                "/sso/auth/me",
                headers={
                    "accept": "*/*",
                    "sec-fetch-mode": "cors",
                },
            )

    assert resp.status_code == 401
    assert resp.json()["detail"] == "缺少 access token"


async def test_eventsource_stays_401_json():
    """SSE EventSource（Accept: text/event-stream）→ 401 JSON，不跳转。
    EventSource 不能 follow 302 到 HTML 登录页，跳转只会让前端 SSE 重连逻辑混乱。"""
    with patch.object(auth.sso, "current_user", _unauthorized):
        async with httpx.AsyncClient(
            transport=ASGITransport(app=main.app),
            base_url="http://test",
        ) as client:
            resp = await client.get(
                "/sso/auth/me",
                headers={
                    "accept": "text/event-stream",
                    "sec-fetch-mode": "cors",
                },
            )

    assert resp.status_code == 401


async def test_image_request_stays_401_json():
    """<img> 元素请求（Accept: image/*，Sec-Fetch-Mode: no-cors）→ 401 JSON，不跳转。
    图片元素无法 follow HTML 重定向。"""
    with patch.object(auth.sso, "current_user", _unauthorized):
        async with httpx.AsyncClient(
            transport=ASGITransport(app=main.app),
            base_url="http://test",
        ) as client:
            resp = await client.get(
                "/sso/auth/me",
                headers={
                    "accept": "image/avif,image/webp,*/*",
                    "sec-fetch-mode": "no-cors",
                },
            )

    assert resp.status_code == 401


async def test_non_401_does_not_redirect_even_on_navigation():
    """404 等其他状态码即便顶层导航也不要跳转——只有缺登录态才跳。"""
    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://test",
    ) as client:
        resp = await client.get(
            "/api/this-route-does-not-exist",
            headers={"sec-fetch-mode": "navigate"},
        )

    assert resp.status_code == 404


async def test_root_path_prefix_preserved_in_redirect():
    """ROOT_PATH=/be 时（nginx 反向代理在 /be/* 下挂载 backend），
    跳转的 Location 必须带前缀，否则会从代理 mount 上掉出去。"""
    main.app.root_path = "/be"
    try:
        with patch.object(auth.sso, "current_user", _unauthorized):
            async with httpx.AsyncClient(
                transport=ASGITransport(app=main.app, root_path="/be"),
                base_url="http://test",
            ) as client:
                resp = await client.get(
                    "/sso/auth/me",
                    headers={"sec-fetch-mode": "navigate"},
                )
    finally:
        main.app.root_path = ""

    assert resp.status_code == 302
    assert resp.headers["location"].startswith("/be/sso/auth/login?next=")
