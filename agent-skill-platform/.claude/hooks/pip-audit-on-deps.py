#!/usr/bin/env python3
"""PostToolUse hook: run pip-audit when a dependency manifest is edited.

`pyproject.toml` pins security floors by hand (e.g. `pyjwt>=2.13.0` for
PYSEC-2026-175…). Today a freshly-introduced vulnerable dep only surfaces in
CI's `uv run pip-audit` step. This runs the same scan the moment the manifest
(or lockfile) is edited, so an advisory shows up at edit time, not after push.

Fires ONLY on `pyproject.toml` / `uv.lock` edits (deps change rarely), so the
network round-trip doesn't tax ordinary source edits.

Exit codes:
  0 — clean, not a dep manifest, uv missing, or scan errored/timed out
  2 — pip-audit found vulnerabilities; stdout is surfaced to Claude as context
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

_DEP_MANIFESTS = {"pyproject.toml", "uv.lock"}


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        return 0

    if payload.get("tool_name") not in {"Edit", "Write", "MultiEdit"}:
        return 0

    raw_path = (payload.get("tool_input") or {}).get("file_path") or ""
    if Path(raw_path).name not in _DEP_MANIFESTS:
        return 0

    repo_root = Path(__file__).resolve().parents[2]
    uv = shutil.which("uv")
    if not uv:
        print("[pip-audit-on-deps] uv not on PATH; skipping", file=sys.stderr)
        return 0

    try:
        result = subprocess.run(
            [uv, "run", "pip-audit"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            timeout=180,
        )
    except subprocess.TimeoutExpired:
        # Network-bound; don't block on a slow advisory DB. CI is the gate.
        print("[pip-audit-on-deps] pip-audit timed out; skipping", file=sys.stderr)
        return 0

    if result.returncode == 0:
        return 0

    print(
        "[pip-audit-on-deps] pip-audit reported vulnerabilities after a "
        "dependency change:",
        file=sys.stderr,
    )
    tail = "\n".join((result.stdout or result.stderr).splitlines()[-40:])
    if tail:
        print(tail, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
