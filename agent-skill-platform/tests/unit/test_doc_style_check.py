"""Drift guard for lightweight markdown style checks.

The checker is intentionally small: it blocks the AI Finding classes that are
cheap to detect locally, while avoiding a full historical rewrite of docs.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT = _REPO_ROOT / "scripts" / "check_doc_style.py"


def _load_checker():
    spec = importlib.util.spec_from_file_location("check_doc_style", _SCRIPT)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_flags_ascii_comma_directly_before_chinese_text() -> None:
    checker = _load_checker()

    issues = checker.check_line("docs/x.md", 12, "profile label,该 profile 覆盖项目")

    assert [(i.rule, i.line) for i in issues] == [
        ("ascii-comma-before-cjk", 12),
    ]


def test_accepts_chinese_comma_before_chinese_text() -> None:
    checker = _load_checker()

    issues = checker.check_line("docs/x.md", 12, "profile label，该 profile 覆盖项目")

    assert issues == []


def test_flags_awkward_anthropic_protocol_phrase() -> None:
    checker = _load_checker()

    issues = checker.check_line("docs/x.md", 4, "平台讲 Anthropic `/v1/messages`；")

    assert [(i.rule, i.line) for i in issues] == [
        ("anthropic-protocol-verb", 4),
    ]


def test_diff_parser_checks_only_added_markdown_lines() -> None:
    checker = _load_checker()
    diff = """diff --git a/docs/x.md b/docs/x.md
index 1111111..2222222 100644
--- a/docs/x.md
+++ b/docs/x.md
@@ -10,2 +10,3 @@
 unchanged
-profile label,该 old line
+profile label，该 ok line
+another label,该 bad line
diff --git a/src/x.py b/src/x.py
index 3333333..4444444 100644
--- a/src/x.py
+++ b/src/x.py
@@ -1 +1 @@
+profile label,该 ignored outside markdown
"""

    issues = checker.check_unified_diff(diff)

    assert [(i.path, i.line, i.rule) for i in issues] == [
        ("docs/x.md", 12, "ascii-comma-before-cjk"),
    ]


def test_pre_commit_runs_doc_style_check_on_staged_lines() -> None:
    hook = (_REPO_ROOT / "scripts" / "git-hooks" / "pre-commit").read_text(
        encoding="utf-8"
    )
    active_lines = [
        line.strip()
        for line in hook.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]

    assert any(
        "check_doc_style.py" in line and "--staged" in line for line in active_lines
    )


def test_project_health_runs_doc_style_check_on_changed_lines() -> None:
    workflow = (_REPO_ROOT / ".github" / "workflows" / "project-health.yml").read_text(
        encoding="utf-8"
    )

    assert "scripts/check_doc_style.py --changed-from" in workflow
