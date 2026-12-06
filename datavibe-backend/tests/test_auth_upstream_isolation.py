"""SSO 上游故障隔离的端到端回归。

实现已经下沉到 colab-sso-sdk 的 ``SSORouter.current_user``——SSO 5xx /
网络故障映射为 503 ``sso_unavailable`` 而不是 401。本模块保留在 datavibe
这一侧是因为：

* 集成视角：确认 SDK 的隔离行为在 datavibe 真实 wiring (cookie 模式 +
  dev_mode 等配置) 下仍然生效；
* 回归视角：401 会让前端 request 拦截器硬跳 ``/sso/auth/login``——SSO 一抖
  动所有并发用户都被踢到登录流程，错误和凭据毫无关系；503（前端做 backoff
  retry）才是 "upstream-degraded" 的正确信号。曾经出过事故的路径，留个
  回归。
"""

from __future__ import annotations

import os
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from httpx import ASGITransport

from src import auth, main, sessions
from tests.conftest import TMP_DB_PATH


@pytest.fixture(autouse=True)
async def _isolate():
    if os.path.exists(TMP_DB_PATH):
        os.unlink(TMP_DB_PATH)
    await sessions.init_db()
    # 显式关掉 dev bypass，否则 SDK 直接合成假 token，故障路径不会被走到。
    with patch.object(auth, "SSO_DEV_FAKE_USER_ID", 0):
        yield


async def _call_auth_me(token: str = "test-token") -> httpx.Response:
    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://test",
    ) as client:
        return await client.get(
            "/sso/auth/me",
            headers={"authorization": f"Bearer {token}"},
        )


async def test_sso_network_error_returns_503_not_401():
    """SSO 传输层故障必须映射成 503。

    SDK 的 ``OAuth2._request_and_parse`` 已经把 ``httpx.RequestError`` 包
    成 ``SSOConnectionException``，``SSORouter.current_user`` 再把它映射
    成 503。这里 mock 最底层的 OAuth2.inspect_token 让异常从 SDK 完整流过。
    """
    from colab_sso.core.exceptions import SSOConnectionException

    with patch.object(
        auth.sso.sso._oauth,
        "inspect_token",
        AsyncMock(side_effect=SSOConnectionException("dial tcp: refused")),
    ):
        resp = await _call_auth_me("t-network")

    assert resp.status_code == 503
    assert "SSO" in resp.json()["detail"]


async def test_sso_5xx_returns_503_not_passthrough():
    """SSO 5xx 视作 transport-class——与网络错误同一桶。"""
    from colab_sso.core.exceptions import SSOServerException

    with patch.object(
        auth.sso.sso._oauth,
        "inspect_token",
        AsyncMock(
            side_effect=SSOServerException(
                "upstream 502",
                status_code=502,
                endpoint="http://sso/check",
            )
        ),
    ):
        resp = await _call_auth_me("t-5xx")
    assert resp.status_code == 503


async def test_sso_invalid_token_returns_401():
    """SSO envelope 错误（token 真的失效）保留 401 语义。"""
    from colab_sso.core.exceptions import SSOTokenInspectionException

    with patch.object(
        auth.sso.sso._oauth,
        "inspect_token",
        AsyncMock(side_effect=SSOTokenInspectionException("token expired")),
    ):
        resp = await _call_auth_me("t-bad")
    assert resp.status_code == 401


async def test_user_info_exception_returns_401_not_500():
    """SSO ``get_user_info`` 抛 ``SSOUserInfoException`` 时必须 401 (不是 500)。

    /sso/auth/me 在 introspection 通过之后还要再发一次 get_user_info 取昵称/头像。
    若该调用上游返回 "账号未登录"，原先 ``asyncio.gather`` 不接，直接冒泡
    成 500——前端只能按未知错误处理，不知道该重新登录。2026-05-21 17:54
    生产连撞两次。补的回归。
    """
    from colab_sso.core.models import OAuth2AccessToken
    from colab_sso.exceptions import SSOUserInfoException

    valid_token = OAuth2AccessToken(
        tenant_id=1,
        user_id=42,
        exp=2_000_000_000,
        scopes=[],
        expires_in=3600,
    )

    async def introspect_ok(request):
        return valid_token

    async def user_info_fail(*, access_token, force_refresh=False):
        raise SSOUserInfoException("账号未登录")

    with (
        patch.object(auth.sso, "current_user", introspect_ok),
        patch.object(auth.sso.sso, "get_user_info", user_info_fail),
    ):
        resp = await _call_auth_me("t-expired")
    assert resp.status_code == 401
    assert "账号未登录" in resp.json()["detail"]
