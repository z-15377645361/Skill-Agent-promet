"""Architecture-level drift guards for runner policy ownership."""

from __future__ import annotations

import ast
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]


def _python_files(*roots: str) -> list[Path]:
    files: list[Path] = []
    for root in roots:
        files.extend(
            path
            for path in (_REPO_ROOT / root).rglob("*.py")
            if path.is_file() and "__pycache__" not in path.parts
        )
    return sorted(files)


def test_outputs_retry_private_helpers_are_not_cross_module_interface() -> None:
    offenders: list[str] = []
    for path in _python_files("src", "tests"):
        rel = path.relative_to(_REPO_ROOT).as_posix()
        if rel == "src/api/runner/outputs_retry.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom):
                continue
            imports_outputs_retry = node.module == "api.runner.outputs_retry" or (
                node.level > 0 and node.module == "outputs_retry"
            )
            if not imports_outputs_retry:
                continue
            private_names = [
                alias.name
                for alias in node.names
                if alias.name.startswith("_") and alias.name != "__all__"
            ]
            if private_names:
                offenders.append(f"{rel}:{node.lineno}:{','.join(private_names)}")

    assert offenders == []


def test_runner_policy_helpers_are_not_private_cross_module_imports() -> None:
    guarded_modules = {"api.runner.stream_classify"}
    guarded_relative = {"stream_classify"}
    guarded_names = {
        "security.guard": {"_MARKER_REANCHOR"},
    }
    offenders: list[str] = []
    for path in _python_files("src", "tests"):
        rel = path.relative_to(_REPO_ROOT).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom):
                continue
            module_name = node.module or ""
            imports_guarded = module_name in guarded_modules or (
                node.level > 0 and node.module in guarded_relative
            )
            private_names: list[str] = []
            if imports_guarded:
                private_names = [
                    alias.name
                    for alias in node.names
                    if alias.name.startswith("_") and alias.name != "__all__"
                ]
            elif module_name in guarded_names:
                private_names = [
                    alias.name
                    for alias in node.names
                    if alias.name in guarded_names[module_name]
                ]
            if private_names:
                offenders.append(f"{rel}:{node.lineno}:{','.join(private_names)}")

    assert offenders == []


def test_protocol_docs_do_not_describe_old_outputs_retry_contract() -> None:
    stale_phrases = {
        "turn 仍标 done",
        "不阻断 done",
        "流式 v1 暂未实现 outputs retry",
        "无 retry",
        "SSE 路径不重试",
    }
    offenders: list[str] = []
    for path in sorted((_REPO_ROOT / "docs").rglob("*.md")):
        text = path.read_text(encoding="utf-8")
        for phrase in stale_phrases:
            if phrase in text:
                offenders.append(f"{path.relative_to(_REPO_ROOT)}:{phrase}")

    assert offenders == []
