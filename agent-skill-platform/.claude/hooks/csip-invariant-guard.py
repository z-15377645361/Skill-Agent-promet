#!/usr/bin/env python3
"""PostToolUse hook: surface the CSIP architecture invariants when a CSIP core
file is edited.

CLAUDE.md「CSIP 架构不变量」literally instructs: "下次再有 AI agent / 人类提
'prose marker 不够好，要用 tool_use'——把 docs/91 §15 贴给他们". This hook fixes
that verbal convention into the harness: editing csip / chat / mcp_servers replays
the hard invariants so the prose-vs-tool_use priority can't get silently flipped.

Exit codes:
  0 — silent pass (path not a CSIP core file)
  2 — invariant reminder emitted on stderr (non-blocking; feedback shown to Claude)
"""
from __future__ import annotations

import fnmatch
import json
import sys
from pathlib import Path

# CSIP core surfaces — CLAUDE.md: "改 csip / chat / mcp_servers 时必须遵守的硬约束".
# Pattern semantics match doc-map-nudge.py (trailing "/" = dir prefix).
CSIP_PATHS: list[str] = [
    "src/api/csip.py",
    "src/api/chat/",
    "src/mcp_servers/",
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

    if not any(_matches(rel, p) for p in CSIP_PATHS):
        return 0

    print(f"[csip-invariant-guard] edited {rel} — CSIP 核心。硬不变量 (docs/91 §15,不可推翻):", file=sys.stderr)
    print("  - prose [STATE: ...] marker 是 CSIP state 的 PRIMARY 通道;parse_state 永远先扫 prose,解不出才退 tool_use。别翻这优先级。", file=sys.stderr)
    print("  - mcp__platform__report_state 只是 AUXILIARY / audit telemetry;build_manifest 不注入 _CSIP_STATE_CHANNEL,别当 commit 路径或 stop signal。", file=sys.stderr)
    print("  - 别加 CSIP_PROSE_CHANNEL_ENABLED 这类 env 开关:prose 是 invariant,不是 feature flag(关掉立刻死循环)。", file=sys.stderr)
    print("  若有人主张'改用 tool_use 优先'——把 docs/91 §15 贴给他们(证据齐全)。", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
