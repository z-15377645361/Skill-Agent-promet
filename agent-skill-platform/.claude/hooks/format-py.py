#!/usr/bin/env python3
"""PostToolUse hook: ruff-format the just-edited `.py` file.

CI gates `uv run ruff format --check src` separately from the lint hook
(`uv run ruff check src`). Without this, an edit that passes the lint hook
still fails CI on formatting — a loop that should close locally. This formats
ONLY the touched file (not all of src) to avoid rewriting unrelated WIP.

Scope mirrors type-check-py.py + CI: src/ only (CI's format check is
`--check src`). Formatting never "fails" — it rewrites in place — so this
hook always exits 0; the file is normalized silently.

Exit codes:
  0 — always (not a src .py file, uv/ruff missing, or formatted cleanly)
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

    # Format source only — mirrors CI's `ruff format --check src` and the
    # type-check hook's scope. Test files aren't format-gated in CI.
    if not rel.parts or rel.parts[0] != "src":
        return 0

    # Invoke via `uv run ruff` to match the lint hook + CI environment
    # (`uv run ruff check src` / `uv run ruff format --check src`).
    uv = shutil.which("uv")
    if not uv:
        print("[format-py] uv not on PATH; skipping", file=sys.stderr)
        return 0

    subprocess.run(
        [uv, "run", "ruff", "format", str(target)],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        timeout=60,
    )
    # ruff format rewrites in place and returns 0 on success; nothing to surface.
    return 0


if __name__ == "__main__":
    sys.exit(main())
