#!/usr/bin/env python3
"""PostToolUse hook: validate SKILL.md frontmatter against the CSIP schema.

Exit codes:
  0 — silent pass (not a SKILL.md, or frontmatter valid)
  2 — frontmatter missing / invalid; stderr surfaced to Claude
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

# Inline validator: re-imports the same helpers the runtime uses, so this
# hook can never drift from src/api/csip.py.
_VALIDATOR = r"""
import os, sys
sys.path.insert(0, os.path.join(os.getcwd(), "src"))
from api.csip import _parse_frontmatter, SkillFrontmatter
from pydantic import ValidationError

content = sys.stdin.read()
raw = _parse_frontmatter(content)
if not raw:
    print("frontmatter missing or YAML unparseable", file=sys.stderr)
    sys.exit(1)
try:
    SkillFrontmatter.model_validate(raw)
except ValidationError as exc:
    print(str(exc), file=sys.stderr)
    sys.exit(1)
"""


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        return 0

    if payload.get("tool_name") not in {"Edit", "Write", "MultiEdit"}:
        return 0

    raw_path = (payload.get("tool_input") or {}).get("file_path") or ""
    if Path(raw_path).name != "SKILL.md":
        return 0

    repo_root = Path(__file__).resolve().parents[2]
    venv_py = repo_root / ".venv" / "bin" / "python"
    if not venv_py.exists():
        print(
            "[validate-skill-md] .venv/bin/python missing — run `uv sync` to enable SKILL.md validation",
            file=sys.stderr,
        )
        return 2

    try:
        content = Path(raw_path).read_text(encoding="utf-8")
    except OSError as exc:
        print(f"[validate-skill-md] cannot read {raw_path}: {exc}", file=sys.stderr)
        return 2

    result = subprocess.run(
        [str(venv_py), "-c", _VALIDATOR],
        cwd=str(repo_root),
        input=content,
        capture_output=True,
        text=True,
        timeout=20,
    )
    if result.returncode == 0:
        return 0

    print(
        f"[validate-skill-md] frontmatter check failed for {raw_path}:",
        file=sys.stderr,
    )
    if result.stderr.strip():
        print(result.stderr.strip(), file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
