"""Uvicorn entry point — mounts the app built by ``api.app``.

Kept for `uv run src/api/main.py` invocation; production should prefer
`uvicorn api.app:app`.
"""

from __future__ import annotations

import os

from .app import app

__all__ = ["app"]


if __name__ == "__main__":
    import uvicorn

    reload = os.getenv("UVICORN_RELOAD", "false").lower() in ("true", "1", "yes")
    # Trust X-Forwarded-For only when the request peer is in FORWARDED_ALLOW_IPS.
    # Default 127.0.0.1 covers single-host nginx→uvicorn; operators behind a
    # remote reverse proxy must set this to the proxy's IP (or CIDR list).
    # NEVER set "*" in production — that lets any client spoof their IP and
    # bypass per-IP rate limiting.
    uvicorn.run(
        "api.app:app",
        host="0.0.0.0",
        port=8000,
        reload=reload,
        proxy_headers=True,
        forwarded_allow_ips=os.getenv("FORWARDED_ALLOW_IPS", "127.0.0.1"),
    )
