"""Eval suite fixtures — trial isolation + transcript landing zone.

Mirrors ``tests/integration/conftest.py`` in loading ``.env`` at collection
time (the ``mcp_servers.online_search`` module freezes ``DASHSCOPE_API_KEY``
into a constant on import, so the env must be in place before any test
module imports ``api``).

Adds:

- ``eval_run_dir``: ``.scratch/eval-runs/<UTC-date>/`` for the whole session
- ``trial_dir(task_id, trial_idx)``: per-trial directory factory
- ``eval_client``: ``TestClient(app)`` with bound auth headers
- ``require_anthropic_creds``: skip the test if no Claude credentials present

Tasks under ``tests/eval/tasks/`` use ``pytest.mark.eval`` and are skipped
by default — opt in via ``pytest -m eval`` or ``RUN_EVAL=1``.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_SRC_DIR = _REPO_ROOT / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))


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


_load_dotenv()


@pytest.fixture(scope="session")
def eval_run_dir() -> Path:
    """Root output directory for this eval run.

    Uses UTC date (not local) so runs cluster by absolute time when read
    later — analysts cross-reference against ``logs/agent_audit.log``
    which is also UTC.
    """
    date = datetime.now(UTC).strftime("%Y-%m-%d")
    root = _REPO_ROOT / ".scratch" / "eval-runs" / date
    root.mkdir(parents=True, exist_ok=True)
    return root


@pytest.fixture
def trial_dir(eval_run_dir: Path) -> Callable[[str, int], Path]:
    """Factory: ``trial_dir("REG-API-02", 1) → <root>/REG-API-02/trial-1/``."""

    def _make(task_id: str, trial_idx: int) -> Path:
        path = eval_run_dir / task_id / f"trial-{trial_idx}"
        path.mkdir(parents=True, exist_ok=True)
        return path

    return _make


@pytest.fixture
def auth_headers() -> dict[str, str]:
    """Bearer header when ``API_AUTH_TOKEN`` is set; empty dict otherwise."""
    token = os.environ.get("API_AUTH_TOKEN", "").strip()
    return {"Authorization": f"Bearer {token}"} if token else {}


@pytest.fixture
def eval_client():
    """``TestClient(app)`` bound to the production FastAPI app.

    Imported lazily so ``_load_dotenv()`` runs before ``api.app`` imports
    ``mcp_servers.online_search`` (which reads ``DASHSCOPE_API_KEY`` at
    module load).
    """
    from fastapi.testclient import TestClient

    from api.app import app

    with TestClient(app) as client:
        yield client


@pytest.fixture
def require_anthropic_creds() -> None:
    """Skip if no Claude credentials — eval drives real model calls."""
    if not (
        os.environ.get("ANTHROPIC_AUTH_TOKEN", "").strip()
        or os.environ.get("ANTHROPIC_API_KEY", "").strip()
    ):
        pytest.skip("ANTHROPIC_AUTH_TOKEN / ANTHROPIC_API_KEY not set")


_DATAVIBE_REQUIRED_ENV = (
    "DASHSCOPE_API_KEY",
    "YSINSIGHT_KNOWLEDGE_QA_URL",
    "YSINSIGHT_KNOWLEDGE_QA_TOKEN",
)


@pytest.fixture
def require_datavibe_creds(require_anthropic_creds: None) -> None:
    """Skip if any datavibe-required env var is unset.

    datavibe touches three external services: Claude (anthropic),
    DashScope (web search), YSInsight KB. Missing any one means we'd
    blow up mid-flow with cryptic timeouts; skip cleanly instead.
    """
    del require_anthropic_creds  # chained fixture; already enforced
    missing = [k for k in _DATAVIBE_REQUIRED_ENV if not os.environ.get(k, "").strip()]
    if missing:
        pytest.skip(f"datavibe creds missing: {missing}")


@pytest.fixture
def workspace_for() -> Callable[[str], Path]:
    """Return ``results/<sid>/workspace`` path for a given session_id.

    Eval tasks use this to inspect ``workspace/output/*`` artefacts
    after a flow completes. Reads the platform's own constant rather
    than hard-coding ``results/`` so a future RESULTS_DIR move stays
    consistent.
    """
    from api.storage import cleanup as results_mod

    def _path(session_id: str) -> Path:
        return results_mod.RESULTS_DIR / session_id / "workspace"

    return _path
