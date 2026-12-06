"""Drift guard for lightweight Python static quality checks."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT = _REPO_ROOT / "scripts" / "check_static_quality.py"


def _load_checker():
    spec = importlib.util.spec_from_file_location("check_static_quality", _SCRIPT)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def checker():
    return _load_checker()


def test_load_checker_exposes_expected_interface(checker) -> None:
    assert checker is not None
    assert hasattr(checker, "check_source")
    assert callable(checker.check_source)


def test_flags_empty_except_without_comment(checker) -> None:
    issues = checker.check_source(
        "x.py",
        """
try:
    risky()
except Exception:
    pass
""",
    )

    assert [(i.rule, i.line) for i in issues] == [("empty-except-pass", 4)]


def test_allows_documented_empty_except(checker) -> None:
    issues = checker.check_source(
        "x.py",
        """
try:
    risky()
except Exception:
    # Best-effort cleanup.
    pass
""",
    )

    assert issues == []


def test_flags_bare_ellipsis_statement(checker) -> None:
    issues = checker.check_source(
        "x.py",
        """
def f():
    ...
""",
    )

    assert [(i.rule, i.line) for i in issues] == [("bare-ellipsis-statement", 3)]


def test_flags_assert_await(checker) -> None:
    issues = checker.check_source(
        "x.py",
        """
async def f():
    assert await work() is None
""",
    )

    assert [(i.rule, i.line) for i in issues] == [("assert-await", 3)]


def test_flags_mixed_module_imports(checker) -> None:
    issues = checker.check_source(
        "x.py",
        """
import config
from config import build_agent_options
""",
    )

    assert [(i.rule, i.line) for i in issues] == [("mixed-module-imports", 1)]


def test_pre_commit_runs_static_quality_check_on_staged_files() -> None:
    hook = (_REPO_ROOT / "scripts" / "git-hooks" / "pre-commit").read_text(
        encoding="utf-8"
    )
    active_lines = [
        line.strip()
        for line in hook.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]

    assert any(
        "check_static_quality.py" in line and "--staged" in line
        for line in active_lines
    )


def test_project_health_runs_static_quality_check_on_changed_files() -> None:
    workflow = (_REPO_ROOT / ".github" / "workflows" / "project-health.yml").read_text(
        encoding="utf-8"
    )

    assert "scripts/check_static_quality.py --changed-from" in workflow
