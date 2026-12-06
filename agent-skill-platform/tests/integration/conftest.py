"""Integration test fixtures shared by every test under ``tests/integration/``.

CRITICAL: load .env at collection time, BEFORE any test module imports
``mcp_servers.online_search`` (which freezes ``DASHSCOPE_API_KEY`` into a
module-level constant). pytest collects tests from the entire ``tests/``
tree, so even when running this directory alone, sibling test modules
under ``tests/api/`` get imported during collection and chain-import
``api → config → mcp_servers.online_search``. If the env is not set yet,
the online_search server silently disables and integration tests fail
with cryptic fallback warnings.
"""

from __future__ import annotations

import os
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def _load_dotenv() -> None:
    env_file = _REPO_ROOT / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


# Run at import time so module-level reads in online_search.py see the env.
_load_dotenv()
