"""Mechanically verify ``@path`` code references in repo docs point to
existing files.

P1.3 文档 CI 三件套之二. ``docs/ARCHITECTURE.md`` + ``CLAUDE.md`` lean on
``@-prefixed`` source-tree pointers (``@src/api/csip.py``,
``@src/api/app.py:32``) as inline cross-refs. They're hand-typed; a
rename / move silently rots them. This test catches the rot at CI time.

Scope:

- Walks ``docs/`` recursively + ``CLAUDE.md`` / ``README.md`` /
  ``CONTEXT-MAP.md`` at repo root.
- Matches ``@<repo-relative path><.ext>`` where the path begins with one
  of the canonical roots (``src/`` / ``docs/`` / ``tests/`` / ``scripts/``
  / ``deploy/`` / ``project_sources/`` / ``skills/``) and ends with a
  recognised extension (``.py`` / ``.md`` / ``.toml`` / ``.yaml`` /
  ``.yml`` / ``.sh`` / ``.sql`` / ``.conf``).
- Optional trailing ``:<line>`` suffix is allowed (matches Claude Code's
  source-pointer convention) and ignored for the existence check — we
  don't validate that the specific line still exists.
- Shorthand without extension (e.g. ``@docs/02``) is intentionally
  skipped — it's too ambiguous to validate mechanically and is prose, not
  a real pointer.
"""

from __future__ import annotations

import re
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_MD_SCAN_ROOTS = [
    _REPO_ROOT / "docs",
    _REPO_ROOT / "CLAUDE.md",
    _REPO_ROOT / "README.md",
    _REPO_ROOT / "CONTEXT-MAP.md",
    # Sections of CLAUDE.md were moved out to .claude/ for cohesion (prompt
    # inventory, code→doc map). Scan those too so @-path refs added there
    # don't silently rot.
    _REPO_ROOT / ".claude" / "prompt-inventory.md",
    _REPO_ROOT / ".claude" / "code-to-doc-map.md",
    _REPO_ROOT / ".claude" / "behavior-guidelines.md",
]

_ATPATH_RE = re.compile(
    r"@("
    r"(?:src|docs|tests|scripts|deploy|project_sources|skills)/"
    r"[A-Za-z0-9_./*-]+?"
    r"\.(?:py|md|toml|yaml|yml|sh|sql|conf|cfg)"
    r")"
    r"(?::\d+)?"
)


def _iter_md_files():
    for root in _MD_SCAN_ROOTS:
        if root.is_file() and root.suffix == ".md":
            yield root
        elif root.is_dir():
            yield from sorted(root.rglob("*.md"))


def test_at_path_refs_resolve() -> None:
    broken: list[str] = []
    for md_path in _iter_md_files():
        text = md_path.read_text(encoding="utf-8")
        for lineno, line in enumerate(text.splitlines(), start=1):
            for m in _ATPATH_RE.finditer(line):
                rel = m.group(1)
                # Wildcard targets (e.g. ``@src/api/routes/*.py``): require at
                # least one glob hit, otherwise it's a stale grouping.
                if "*" in rel:
                    if not list(_REPO_ROOT.glob(rel)):
                        broken.append(
                            f"{md_path.relative_to(_REPO_ROOT)}:{lineno}  →  @{rel}  (no glob match)"
                        )
                    continue
                if not (_REPO_ROOT / rel).exists():
                    broken.append(
                        f"{md_path.relative_to(_REPO_ROOT)}:{lineno}  →  @{rel}"
                    )
    if broken:
        raise AssertionError(
            f"Found {len(broken)} broken @-path reference(s):\n  "
            + "\n  ".join(broken)
        )
