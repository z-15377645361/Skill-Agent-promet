"""Local dev launcher: load dotenv → exec uvicorn.

Mirrors what tests/integration/conftest.py does, but for the running
platform (uvicorn doesn't load dotenv natively). The .env file is read
by this process only; the spawned uvicorn inherits via os.environ.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

repo_root = Path(__file__).resolve().parent.parent
env_file = repo_root / ".env"

if env_file.exists():
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))

# Make `src/` importable as `api.*` (mirrors pythonpath in pyproject.toml).
sys.path.insert(0, str(repo_root / "src"))

import uvicorn  # noqa: E402

uvicorn.run(
    "api.app:app",
    host="127.0.0.1",
    port=8000,
    log_level="info",
    proxy_headers=True,
    forwarded_allow_ips=os.getenv("FORWARDED_ALLOW_IPS", "127.0.0.1"),
)
