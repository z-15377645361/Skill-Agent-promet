"""读写鉴权。

语义（与设计文档 §2.8 一致）：
- 配了 ``HUB_READ_TOKEN``：读接口必须带 ``Authorization: Bearer <token>``；
- 没配：只允许本机访问（127.0.0.1 / ::1），远端一律 401；
- 没配 ``HUB_WRITE_TOKEN``：写接口直接 503（不默认开放发布面），
  配了则必须带写 token。
"""

from __future__ import annotations

import hmac

from fastapi import HTTPException, Request

_LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost", "testclient"}


def bearer_token(request: Request) -> str:
    header = request.headers.get("authorization", "")
    if not header.lower().startswith("bearer "):
        return ""
    return header[7:].strip()


def client_is_local(request: Request) -> bool:
    host = (request.client.host if request.client else "") or ""
    return host in _LOCAL_HOSTS


def _matches(provided: str, expected: str) -> bool:
    if not provided or not expected:
        return False
    return hmac.compare_digest(provided, expected)


def require_read(request: Request) -> None:
    settings = request.app.state.settings
    if settings.read_token:
        if not _matches(bearer_token(request), settings.read_token):
            raise HTTPException(status_code=401, detail={"error": "unauthorized", "message": "read token required"})
        return
    if not client_is_local(request):
        raise HTTPException(
            status_code=401,
            detail={
                "error": "token_required",
                "message": "HUB_READ_TOKEN is unset; non-local access is refused",
            },
        )


def require_write(request: Request) -> None:
    settings = request.app.state.settings
    if not settings.write_token:
        raise HTTPException(
            status_code=503,
            detail={
                "error": "write_disabled",
                "message": "HUB_WRITE_TOKEN is unset; publishing is disabled",
            },
        )
    if not _matches(bearer_token(request), settings.write_token):
        raise HTTPException(
            status_code=401,
            detail={"error": "unauthorized", "message": "write token required"},
        )


def actor_label(request: Request) -> str | None:
    """审计用标签：不回写 token 本身。"""
    settings = request.app.state.settings
    token = bearer_token(request)
    if token and settings.write_token and _matches(token, settings.write_token):
        return "writer"
    if token and settings.read_token and _matches(token, settings.read_token):
        return "reader"
    return "local" if client_is_local(request) else None
