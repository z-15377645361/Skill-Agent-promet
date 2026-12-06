"""HTTP routers grouped by concern.

Each module exposes a single ``router: APIRouter`` instance. ``main.py``
includes the aggregate ``api_router`` once instead of touching every
sub-module — adding a new endpoint module here is a one-line change.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from src.api import (
    auth_me,
    client_logs,
    health,
    messages,
    resources,
    sessions,
    share,
    stream,
)
from src.auth import require_whitelisted_user

api_router = APIRouter()

# Ungated: auth identity (/sso/auth/me must work so a non-whitelisted user can
# still see who they are), client log shipping (telemetry), and health/ready
# (load balancer probes must never depend on the whitelist).
api_router.include_router(auth_me.router)
api_router.include_router(client_logs.router)
api_router.include_router(health.router)

# Functional routes ("using the system") — gated behind the optional account
# whitelist. When ACCESS_WHITELIST_USER_IDS is empty (default) the gate is a
# pass-through; when configured, non-listed users get 403. See
# ``auth.require_whitelisted_user``.
_whitelisted = [Depends(require_whitelisted_user)]
api_router.include_router(sessions.router, dependencies=_whitelisted)
api_router.include_router(messages.router, dependencies=_whitelisted)
api_router.include_router(resources.router, dependencies=_whitelisted)
api_router.include_router(share.router, dependencies=_whitelisted)
api_router.include_router(stream.router, dependencies=_whitelisted)
