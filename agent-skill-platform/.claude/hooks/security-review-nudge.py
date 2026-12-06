#!/usr/bin/env python3
"""PostToolUse hook: nudge to run the security-reviewer subagent after editing a
security-critical surface.

The platform has a `security-reviewer` subagent (.claude/agents/security-reviewer.md)
but it relies on a human remembering to invoke it. This hook fires a non-blocking
reminder when an edit lands on the surfaces in that agent's threat-model scope, so
"forgot to review the security change" can't slip through to a commit.

Scope mirrors security-reviewer's own description (src/security/*, middleware/auth,
mcp_servers/*, chat sanitize/anchor, config) + the security docs themselves.

Exit codes:
  0 — silent pass (path not security-critical)
  2 — reminder emitted on stderr (non-blocking; feedback shown to Claude)
"""
from __future__ import annotations

import fnmatch
import json
import sys
from pathlib import Path

# Security-critical surfaces. Pattern semantics match doc-map-nudge.py:
#   - ending in "/" → directory prefix match (any file under that path)
#   - otherwise    → fnmatch glob against the repo-relative path
SECURITY_PATHS: list[str] = [
    "src/security/",
    "src/api/middleware.py",
    "src/api/auth.py",
    "src/api/chat/",
    "src/mcp_servers/",
    "src/config.py",
    "CLAUDE.md",
    "docs/92.security.md",
]


def _matches(rel_path: str, pattern: str) -> bool:
    if pattern.endswith("/"):
        return rel_path.startswith(pattern)
    return fnmatch.fnmatchcase(rel_path, pattern)


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        return 0

    if payload.get("tool_name") not in {"Edit", "Write", "MultiEdit"}:
        return 0

    raw_path = (payload.get("tool_input") or {}).get("file_path") or ""
    if not raw_path:
        return 0

    repo_root = Path(__file__).resolve().parents[2]
    try:
        rel = str(Path(raw_path).resolve().relative_to(repo_root))
    except (OSError, ValueError):
        return 0

    if not any(_matches(rel, p) for p in SECURITY_PATHS):
        return 0

    print(f"[security-review-nudge] edited {rel} — security-critical surface.", file=sys.stderr)
    print("  before commit, consider: Agent(subagent_type='security-reviewer') 审本次改动", file=sys.stderr)
    print("  威胁模型与不变量: docs/92.security.md + CLAUDE.md「Security」段", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
