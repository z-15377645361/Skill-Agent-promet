#!/usr/bin/env python3
"""PreToolUse Bash hook: block `git commit` until tests/unit passes.

Exit codes:
  0 — allow tool call (not a commit, or commit with passing tests)
  2 — block tool call; stderr is surfaced to Claude
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

# Matches a `git ... commit` subcommand invocation at a shell command boundary.
# Tolerates global flags between `git` and `commit` (e.g. `git -c user.x=y commit`).
_GIT_COMMIT_RE = re.compile(
    r"(?:^|[\s;&|`(])"
    r"git\b"
    r"(?:\s+-[A-Za-z]\S*|\s+--\S+)*"
    r"\s+commit(?:\s|$)"
)


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        # Hook misconfig — fail open so we don't wedge the session.
        return 0

    if payload.get("tool_name") != "Bash":
        return 0
    command = (payload.get("tool_input") or {}).get("command") or ""
    if not _GIT_COMMIT_RE.search(command):
        return 0

    repo_root = Path(__file__).resolve().parents[2]
    pytest_bin = repo_root / ".venv" / "bin" / "pytest"
    if not pytest_bin.exists():
        # Fail closed: can't verify tests pass → don't allow commit.
        print(
            f"[pre-git-commit-test] {pytest_bin} not found; "
            "create the venv (`uv sync`) before committing.",
            file=sys.stderr,
        )
        return 2

    result = subprocess.run(
        [str(pytest_bin), "tests/unit", "-x", "-q"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
    )
    if result.returncode == 0:
        print("[pre-git-commit-test] tests/unit passed — allowing commit", file=sys.stderr)
        return 0

    print(
        "[pre-git-commit-test] tests/unit FAILED — blocking `git commit`. "
        "Fix the failures below and retry.",
        file=sys.stderr,
    )
    tail = "\n".join(result.stdout.splitlines()[-50:])
    if tail:
        print(tail, file=sys.stderr)
    if result.stderr.strip():
        print(result.stderr[-2000:], file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
