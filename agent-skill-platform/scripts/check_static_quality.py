#!/usr/bin/env python3
"""Lightweight guards for CodeQL-prone Python patterns."""

from __future__ import annotations

import argparse
import ast
import shutil
import subprocess
from pathlib import Path
from typing import NamedTuple


class Issue(NamedTuple):
    path: str
    line: int
    rule: str
    message: str


def _contains_await(node: ast.AST) -> bool:
    return any(isinstance(child, ast.Await) for child in ast.walk(node))


def _has_comment_between(lines: list[str], start_line: int, end_line: int) -> bool:
    for line in lines[start_line - 1 : end_line]:
        stripped = line.strip()
        if stripped.startswith("#") or "#" in line:
            return True
    return False


def _imported_module_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Import):
        return node.names[0].name if len(node.names) == 1 else None
    if isinstance(node, ast.ImportFrom) and node.module:
        return node.module
    return None


def check_source(path: str, source: str) -> list[Issue]:
    issues: list[Issue] = []
    try:
        tree = ast.parse(source, filename=path)
    except SyntaxError as exc:
        return [
            Issue(
                path=path,
                line=exc.lineno or 1,
                rule="syntax-error",
                message=exc.msg,
            )
        ]

    lines = source.splitlines()
    plain_imports: set[str] = set()
    from_imports: set[str] = set()

    for node in ast.walk(tree):
        if (
            isinstance(node, ast.ExceptHandler)
            and len(node.body) == 1
            and isinstance(node.body[0], ast.Pass)
        ):
            pass_line = node.body[0].lineno
            if not _has_comment_between(lines, node.lineno, pass_line - 1):
                issues.append(
                    Issue(
                        path=path,
                        line=node.lineno,
                        rule="empty-except-pass",
                        message="Explain intentional fail-soft exception handlers with a comment.",
                    )
                )

        if (
            isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Constant)
            and node.value.value is Ellipsis
        ):
            issues.append(
                Issue(
                    path=path,
                    line=node.lineno,
                    rule="bare-ellipsis-statement",
                    message="Use pass, return None, or raise NotImplementedError instead of a no-op ellipsis.",
                )
            )

        if isinstance(node, ast.Assert) and _contains_await(node.test):
            issues.append(
                Issue(
                    path=path,
                    line=node.lineno,
                    rule="assert-await",
                    message="Await into a local variable before asserting so assertions have no call side effects.",
                )
            )

        module_name = _imported_module_name(node)
        if isinstance(node, ast.Import) and module_name:
            plain_imports.add(module_name)
        elif isinstance(node, ast.ImportFrom) and module_name:
            from_imports.add(module_name)

    for module_name in sorted(plain_imports & from_imports):
        issues.append(
            Issue(
                path=path,
                line=1,
                rule="mixed-module-imports",
                message=f"Use either 'import {module_name}' or 'from {module_name} import ...' in one file, not both.",
            )
        )

    return sorted(issues, key=lambda issue: (issue.line, issue.rule))


def check_paths(paths: list[str]) -> list[Issue]:
    issues: list[Issue] = []
    for raw_path in paths:
        path = Path(raw_path)
        files = (
            sorted(p for p in path.rglob("*.py") if p.is_file())
            if path.is_dir()
            else [path]
        )
        for file_path in files:
            if not file_path.is_file() or file_path.suffix != ".py":
                continue
            rel_path = str(file_path)
            issues.extend(check_source(rel_path, file_path.read_text(encoding="utf-8")))
    return issues


def _git(args: list[str]) -> str:
    git = shutil.which("git")
    if git is None:
        raise RuntimeError("git executable not found")
    result = subprocess.run(  # noqa: S603 - no shell; args are fixed.
        [git, *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout


def _staged_python_paths() -> list[str]:
    output = _git(
        [
            "diff",
            "--cached",
            "--name-only",
            "--diff-filter=ACM",
            "--",
            "*.py",
        ]
    )
    return [line for line in output.splitlines() if line]


def _changed_python_paths(ref: str) -> list[str]:
    output = _git(
        [
            "diff",
            "--name-only",
            "--diff-filter=ACM",
            f"{ref}...HEAD",
            "--",
            "*.py",
        ]
    )
    return [line for line in output.splitlines() if line]


def _print_issues(issues: list[Issue]) -> None:
    for issue in issues:
        print(f"{issue.path}:{issue.line}: {issue.rule}: {issue.message}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--staged", action="store_true", help="Check staged Python files."
    )
    mode.add_argument(
        "--changed-from",
        metavar="REF",
        help="Check Python files changed since REF.",
    )
    parser.add_argument("paths", nargs="*", help="Files or directories to scan fully.")
    args = parser.parse_args(argv)

    if args.staged:
        paths = _staged_python_paths()
    elif args.changed_from:
        paths = _changed_python_paths(args.changed_from)
    else:
        paths = args.paths or ["src", "tests", "scripts"]

    issues = check_paths(paths)
    if issues:
        _print_issues(issues)
        return 1

    print("static quality: ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
