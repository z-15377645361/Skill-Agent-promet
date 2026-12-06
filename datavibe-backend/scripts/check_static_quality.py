#!/usr/bin/env python3
"""Project-specific static checks for GitHub Code Quality parity."""

from __future__ import annotations

import argparse
import ast
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PATHS = ("src", "tests")


class Finding:
    def __init__(self, path: Path, line: int, rule: str, message: str) -> None:
        self.path = path
        self.line = line
        self.rule = rule
        self.message = message

    def __str__(self) -> str:
        rel = self.path.relative_to(ROOT)
        return f"{rel}:{self.line}: {self.rule}: {self.message}"


def _python_files(paths: list[str]) -> list[Path]:
    files: list[Path] = []
    for raw in paths:
        path = (ROOT / raw).resolve()
        if not path.exists():
            continue
        if path.is_file() and path.suffix == ".py":
            files.append(path)
        elif path.is_dir():
            files.extend(sorted(p for p in path.rglob("*.py") if ".venv" not in p.parts))
    return sorted(set(files))


def _staged_python_files() -> list[Path]:
    git = shutil.which("git")
    if git is None:
        print("git executable not found", file=sys.stderr)
        sys.exit(1)
    result = subprocess.run(  # noqa: S603 - fixed git executable path and fixed arguments.
        [git, "diff", "--cached", "--name-only", "--diff-filter=ACMR"],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        print(result.stderr, file=sys.stderr)
        sys.exit(result.returncode)
    return [
        (ROOT / line).resolve()
        for line in result.stdout.splitlines()
        if line.endswith(".py") and (ROOT / line).exists()
    ]


def _docstring_lines(tree: ast.AST) -> set[int]:
    lines: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Module | ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            continue
        body = getattr(node, "body", [])
        if not body:
            continue
        first = body[0]
        if (
            isinstance(first, ast.Expr)
            and isinstance(first.value, ast.Constant)
            and isinstance(first.value.value, str)
        ):
            lines.add(first.lineno)
    return lines


def _assigned_module_names(tree: ast.Module) -> dict[str, int]:
    assigned: dict[str, int] = {}
    for stmt in tree.body:
        targets: list[ast.expr] = []
        if isinstance(stmt, ast.Assign):
            targets.extend(stmt.targets)
        elif isinstance(stmt, ast.AnnAssign | ast.AugAssign):
            targets.append(stmt.target)
        for target in targets:
            if isinstance(target, ast.Name):
                assigned.setdefault(target.id, target.lineno)
    return assigned


def _loaded_names(tree: ast.AST) -> set[str]:
    return {
        node.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
    }


def _is_none_annotation(annotation: ast.expr | None) -> bool:
    return isinstance(annotation, ast.Constant) and annotation.value is None


def _returns_value(stmt: ast.Return) -> bool:
    return stmt.value is not None and not (
        isinstance(stmt.value, ast.Constant) and stmt.value.value is None
    )


def check_file(path: Path) -> list[Finding]:
    findings: list[Finding] = []
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(path))
    docstring_lines = _docstring_lines(tree)

    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler):
            meaningful = [stmt for stmt in node.body if not isinstance(stmt, ast.Pass)]
            if not meaningful:
                findings.append(
                    Finding(
                        path,
                        node.lineno,
                        "py/empty-except",
                        "empty except block; use suppress(), log, or handle explicitly",
                    )
                )

        if isinstance(node, ast.Expr) and node.lineno not in docstring_lines:
            value = node.value
            if isinstance(
                value, ast.Constant | ast.Name | ast.Tuple | ast.List | ast.Dict | ast.Set
            ):
                findings.append(
                    Finding(
                        path, node.lineno, "py/ineffectual-statement", "statement has no effect"
                    )
                )
            if isinstance(value, ast.Await) and isinstance(
                value.value, ast.Name | ast.Attribute | ast.Subscript
            ):
                findings.append(
                    Finding(
                        path,
                        node.lineno,
                        "py/ineffectual-statement",
                        "bare await of task-like object; assert or wrap the result",
                    )
                )

        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            returns_value_from_none = _is_none_annotation(node.returns) and any(
                isinstance(child, ast.Return) and _returns_value(child) for child in ast.walk(node)
            )
            if returns_value_from_none:
                findings.append(
                    Finding(
                        path,
                        node.lineno,
                        "py/mixed-returns",
                        "function annotated as None returns a value",
                    )
                )

    assigned = _assigned_module_names(tree)
    loaded = _loaded_names(tree)
    for name, line in assigned.items():
        if name.startswith("_") and not name.startswith("__") and name not in loaded:
            findings.append(
                Finding(
                    path,
                    line,
                    "py/unused-global-variable",
                    f"module variable {name!r} is never read",
                )
            )

    return findings


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--staged", action="store_true", help="check only staged Python files")
    parser.add_argument("paths", nargs="*", default=list(DEFAULT_PATHS))
    args = parser.parse_args()

    files = _staged_python_files() if args.staged else _python_files(args.paths)
    findings: list[Finding] = []
    for path in files:
        findings.extend(check_file(path))

    if findings:
        print("Static quality check failed:")
        for finding in findings:
            print(f"  {finding}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
