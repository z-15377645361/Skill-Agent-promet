"""GET /sso/auth/me — return the currently logged-in user.

Frontend calls this on boot to render the user bar / decide whether to
kick off the SSO redirect. Honors the same dev bypass as /api/sessions/*
so a developer with SSO_DEV_FAKE_USER_ID set sees the fake user here too.
"""

from __future__ import annotations

import asyncio

from colab_sso import OAuth2AccessToken
from fastapi import APIRouter, Depends, Request

from src import metrics
from src.auth import current_user, is_user_allowed, sso
from src.credit import get_user_credit_used_percentage

router = APIRouter()


@router.get("/sso/auth/me")
async def api_auth_me(
    request: Request,
    token: OAuth2AccessToken = Depends(current_user),
) -> dict:
    # 业务指标：访问即活跃。前端 boot/刷新都会打 /auth/me；按 user_id 计数，
    # DAU 在 PromQL 侧去重（见 metrics.biz_user_active）。token 已过 current_user 鉴权。
    metrics.biz_user_active(token.user_id)
    # 标准身份 + 资料（含 token 失效 → 401 映射、dev-mode 合成）全部交给
    # SDK 的 build_me；datavibe 只在外层叠业务字段。与额度查询并发跑，保留
    # 此前 asyncio.gather 的延迟优化。
    credit_task = get_user_credit_used_percentage(user_id=token.user_id)
    me, credit_used_percentage = await asyncio.gather(
        sso.build_me(request, token),
        credit_task,
    )
    return {
        **me.model_dump(),
        "credit_used_percentage": credit_used_percentage,
        # Whether this account may use the functional API under the optional
        # account whitelist (ACCESS_WHITELIST_USER_IDS). /sso/auth/me itself is
        # NOT gated, so the SPA reads this to render a "no access" screen
        # instead of letting the user hit a 403 on the first functional call.
        # True when the whitelist is off (default) or the user is listed.
        "has_access": is_user_allowed(token.user_id),
    }
