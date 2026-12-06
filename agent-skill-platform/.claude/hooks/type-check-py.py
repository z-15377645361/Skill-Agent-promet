#!/usr/bin/env python3
"""PostToolUse hook: run pyright on the just-edited `.py` file.

Exit codes:
  0 — silent pass (not a .py file, pyright missing, or no errors)
  2 — pyright found errors; stderr is surfaced to Claude as feedback context
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        return 0

    if payload.get("tool_name") not in {"Edit", "Write", "MultiEdit"}:
        return 0

    raw_path = (payload.get("tool_input") or {}).get("file_path") or ""
    if not raw_path.endswith(".py"):
        return 0

    repo_root = Path(__file__).resolve().parents[2]
    try:
        target = Path(raw_path).resolve()
        rel = target.relative_to(repo_root)
    except (OSError, ValueError):
        # Edits outside the repo (rare) — not our concern.
        return 0

    # Type-check source only. Tests use mocks / stubs / duck-typed doubles
    # that pyright flags as type mismatches against the production signatures
    # (e.g. a fake passed where ClaudeSDKClient is expected) — high-noise,
    # low-signal, and inherent to mocking. Source correctness is the valuable
    # gate, and this mirrors CI's `uv run pyright` (scoped to src via
    # pyproject `[tool.pyright] include`). Without this, pre-existing
    # test-double typing debt blocks unrelated test edits.
    if not rel.parts or rel.parts[0] != "src":
        return 0

    pyright = shutil.which("pyright")
    if not pyright:
        print("[type-check-py] pyright not on PATH; skipping", file=sys.stderr)
        return 0

    result = subprocess.run(
        [pyright, str(target)],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        timeout=60,
    )
    if result.returncode == 0:
        return 0

    print(
        f"[type-check-py] pyright reported errors in {rel}:",
        file=sys.stderr,
    )
    tail = "\n".join(result.stdout.splitlines()[-40:])
    if tail:
        print(tail, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
