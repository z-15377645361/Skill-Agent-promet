"""Test fixtures for the api package."""

import os
import subprocess
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[3]
_SRC = _REPO_ROOT / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

os.environ.setdefault("ANTHROPIC_API_KEY", "test-key")
os.environ.setdefault("CORS_ALLOWED_ORIGINS", "http://localhost:3000")
os.environ.setdefault("SUMMARY_ENABLED", "false")  # avoid LLM calls in tests

# ``api.app`` calls ``load_dotenv(.env)`` at module-load with the library
# default ``override=False`` — so values *already* in os.environ are kept.
# By forcing ``API_AUTH_TOKEN`` to the empty string here (before any test
# imports ``api.main``), we shadow the developer's local ``.env`` and the
# auth middleware skip path runs. Empty string disables
# ``BearerTokenMiddleware`` (see ``api.app.create_app``), so every test in
# this directory talks to the app on the unauthenticated path. Auth itself
# is covered separately by ``test_auth_middleware.py`` which constructs the
# middleware with an explicit token.
os.environ["API_AUTH_TOKEN"] = ""

# ---------------------------------------------------------------------------
# Fake project directories — required by config.resolve_project_cwd()
# ---------------------------------------------------------------------------
_PROJECTS_DIR = _REPO_ROOT / "projects"


def _ensure_test_projects() -> None:
    for name in ("radar", "datavibe", "pptx"):
        d = _PROJECTS_DIR / name
        d.mkdir(parents=True, exist_ok=True)


_ensure_test_projects()


# ---------------------------------------------------------------------------
# Stub subprocess.run so workspace cp never executes
# ---------------------------------------------------------------------------

_original_run = subprocess.run


def _fake_run(*args, **kwargs):
    cmd = args[0] if args else kwargs.get("args", [])
    if isinstance(cmd, (list, tuple)) and cmd and cmd[0] == "cp":
        return subprocess.CompletedProcess(
            args=cmd,
            returncode=0,
            stdout=None,
            stderr=None,
        )
    return _original_run(*args, **kwargs)


# ---------------------------------------------------------------------------
# Pytest fixtures
# ---------------------------------------------------------------------------

import pytest
from fastapi.testclient import TestClient


@pytest.fixture(autouse=True)
def _stub_subprocess_cp(monkeypatch):
    monkeypatch.setattr(subprocess, "run", _fake_run)


from api import sessions as sessions_mod
from api.main import app


def stub_skill_md(workspace_dir, skill_name: str = "demo"):
    """Ensure a SKILL.md exists under
    ``<workspace_dir>/.claude/skills/<skill_name>/`` and return
    ``workspace_dir`` so callers can chain.

    After ``csip.build_skill_prompt`` was changed to raise
    ``SkillNotInstalledError`` (instead of soft-falling) when SKILL.md is
    absent, every test that exercises the runner/stream path needs at
    least a stub file present — even when the test mocks out the SDK and
    doesn't actually care about prompt content. This helper centralises
    that one-time stub so each test stays a one-liner.

    **Idempotent**: if a SKILL.md already exists at the target path
    (e.g. the test wrote a custom one with declared outputs to exercise
    a manifest-aware code path), it's preserved. The helper only writes
    when there's nothing there.
    """
    skill_dir = workspace_dir / ".claude" / "skills" / skill_name
    skill_dir.mkdir(parents=True, exist_ok=True)
    skill_md = skill_dir / "SKILL.md"
    if not skill_md.exists():
        skill_md.write_text(
            f"---\nname: {skill_name}\ndescription: t\n---\n",
            encoding="utf-8",
        )
    return workspace_dir


def make_stub_provision_workspace(base_dir, skill_name: str = "demo"):
    """Return a fake ``provision_workspace`` callable that creates
    ``base_dir/<sid>`` + stubs SKILL.md inside.

    Use when the test only cares that the workspace exists and isn't
    concerned with the source ``projects/<project>`` layout.
    """

    def _provision(sid, project):
        return stub_skill_md(base_dir / sid, skill_name=skill_name)

    return _provision


@pytest.fixture(autouse=True)
def _isolate_session_state(tmp_path, monkeypatch):
    """Per-test SQLite DB + clean in-memory async-task state + inflight registry."""
    from api import _db, inflight

    db_path = tmp_path / "_sessions.db"
    monkeypatch.setattr(_db, "DB_FILE", db_path)
    sessions_mod.init()
    sessions_mod._turn_status.clear()
    sessions_mod._tasks.clear()
    inflight.reset_for_tests()
    yield
    sessions_mod._turn_status.clear()
    sessions_mod._tasks.clear()
    inflight.reset_for_tests()


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


@pytest.fixture
def tmp_results_dir(tmp_path, monkeypatch):
    """Redirect RESULTS_DIR / REGISTRY_FILE to a temp directory."""
    from api.storage import cleanup as results_mod
    from api.storage import registry as registry_mod

    results = tmp_path / "results"
    registry = results / "_registry.json"
    monkeypatch.setattr(results_mod, "RESULTS_DIR", results)
    monkeypatch.setattr(results_mod, "REGISTRY_FILE", registry)
    registry_mod._resources.clear()
    yield results
    registry_mod._resources.clear()
