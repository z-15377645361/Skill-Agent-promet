#!/usr/bin/env python3
"""Lightweight markdown style checks for newly added documentation lines."""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
from pathlib import Path
from typing import NamedTuple

# Han ideographs commonly used in Chinese prose:
# - CJK Unified Ideographs Extension A (3400-4DBF)
# - CJK Unified Ideographs (4E00-9FFF)
# - CJK Compatibility Ideographs (F900-FAFF)
_HAN_IDEOGRAPH_CLASS = r"\u3400-\u4DBF\u4E00-\u9FFF\uF900-\uFAFF"
_ASCII_COMMA_BEFORE_CJK = re.compile(
    rf"(?:[A-Za-z0-9_`)]|\]),(?=[{_HAN_IDEOGRAPH_CLASS}])"
)
_ANTHROPIC_PROTOCOL_VERB = re.compile(r"平台讲\s+Anthropic\b")
_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


class Issue(NamedTuple):
    path: str
    line: int
    rule: str
    message: str


def _is_markdown_path(path: str) -> bool:
    return path.lower().endswith(".md")


def check_line(path: str, line_number: int, line: str) -> list[Issue]:
    issues: list[Issue] = []
    if _ASCII_COMMA_BEFORE_CJK.search(line):
        issues.append(
            Issue(
                path=path,
                line=line_number,
                rule="ascii-comma-before-cjk",
                message="Use a Chinese comma before Chinese text, or add an intentional space.",
            )
        )
    if _ANTHROPIC_PROTOCOL_VERB.search(line):
        issues.append(
            Issue(
                path=path,
                line=line_number,
                rule="anthropic-protocol-verb",
                message='Prefer "平台使用 Anthropic ... 协议" over "平台讲 Anthropic".',
            )
        )
    return issues


def check_unified_diff(diff: str) -> list[Issue]:
    issues: list[Issue] = []
    current_path: str | None = None
    current_line: int | None = None

    for raw_line in diff.splitlines():
        if raw_line.startswith("+++ b/"):
            current_path = raw_line.removeprefix("+++ b/")
            current_line = None
            continue
        if raw_line.startswith("+++ /dev/null"):
            current_path = None
            current_line = None
            continue

        hunk = _HUNK_RE.match(raw_line)
        if hunk:
            current_line = int(hunk.group(1))
            continue

        if current_path is None or current_line is None:
            continue

        if raw_line.startswith("+") and not raw_line.startswith("+++"):
            if _is_markdown_path(current_path):
                issues.extend(check_line(current_path, current_line, raw_line[1:]))
            current_line += 1
        elif (
            raw_line.startswith("-") and not raw_line.startswith("---")
        ) or raw_line.startswith("\\"):
            continue
        else:
            current_line += 1

    return issues


def check_paths(paths: list[str]) -> list[Issue]:
    issues: list[Issue] = []
    for raw_path in paths:
        path = Path(raw_path)
        if path.is_dir():
            files = sorted(p for p in path.rglob("*.md") if p.is_file())
        elif path.is_file() and _is_markdown_path(str(path)):
            files = [path]
        else:
            files = []

        for file_path in files:
            rel_path = str(file_path)
            for line_number, line in enumerate(
                file_path.read_text(encoding="utf-8").splitlines(),
                start=1,
            ):
                issues.extend(check_line(rel_path, line_number, line))
    return issues


def _git_diff(args: list[str]) -> str:
    git = shutil.which("git")
    if git is None:
        raise RuntimeError("git executable not found")
    result = subprocess.run(  # noqa: S603 - no shell; args are git refs/pathspecs.
        [git, "diff", "--unified=0", "--no-ext-diff", *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout


def _print_issues(issues: list[Issue]) -> None:
    for issue in issues:
        print(f"{issue.path}:{issue.line}: {issue.rule}: {issue.message}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--staged",
        action="store_true",
        help="Check only added markdown lines staged for commit.",
    )
    mode.add_argument(
        "--changed-from",
        metavar="REF",
        help="Check only added markdown lines changed since REF.",
    )
    parser.add_argument("paths", nargs="*", help="Files or directories to scan fully.")
    args = parser.parse_args(argv)

    if args.staged:
        issues = check_unified_diff(_git_diff(["--cached"]))
    elif args.changed_from:
        issues = check_unified_diff(_git_diff([f"{args.changed_from}...HEAD"]))
    else:
        paths = args.paths or ["README.md", "CLAUDE.md", "docs", ".claude"]
        issues = check_paths(paths)

    if issues:
        _print_issues(issues)
        return 1

    print("doc style: ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
