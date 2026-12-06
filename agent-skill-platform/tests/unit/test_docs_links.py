"""Mechanically verify relative markdown links in repo docs still resolve.

P1.3 文档 CI 三件套之一. The ``.claude/code-to-doc-map.md`` "代码文件 → 文档映射表"
+ the many inline ``[`title`](sibling.md#anchor)`` cross-links in
``docs/`` are hand-maintained — a rename or delete in either direction
silently drifts until someone notices. This test sweeps all repo-level
markdown and fails on the first dead link, surfacing the offending
``source:line`` plus the resolved-but-missing target so the fix is obvious.

Scope:

- Walks ``docs/`` recursively + ``CLAUDE.md`` / ``README.md`` /
  ``CONTEXT-MAP.md`` at repo root + ``.claude/*.md`` (where the prompt
  inventory + code-to-doc map live after the 2026-05 CLAUDE.md split).
- Matches ``[text](target)`` inline links and image refs.
- External URLs (``http://`` / ``https://`` / ``mailto:`` / protocol-relative
  ``//``) and same-file anchors (``#section``) are skipped.
- Anchor suffix (``#section``) is stripped before existence check;
  anchor *validity* (header presence in target file) is out of scope.
- Paths starting with ``/`` are skipped — markdown convention here is
  ambiguous (could be domain-root or repo-root), and no in-tree usage
  needs validating.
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
    _REPO_ROOT / ".claude" / "prompt-inventory.md",
    _REPO_ROOT / ".claude" / "code-to-doc-map.md",
    _REPO_ROOT / ".claude" / "behavior-guidelines.md",
]

# Inline markdown link. Url part stops at the first unescaped ')'.
# Note: nested () in URL is rare in our docs — accepted limitation.
_LINK_RE = re.compile(r"!?\[(?:[^\]]+?)\]\(([^)]+)\)")


def _iter_md_files():
    for root in _MD_SCAN_ROOTS:
        if root.is_file() and root.suffix == ".md":
            yield root
        elif root.is_dir():
            yield from sorted(root.rglob("*.md"))


def _is_external(url: str) -> bool:
    return url.startswith(("http://", "https://", "mailto:", "//"))


def test_docs_relative_links_resolve() -> None:
    broken: list[str] = []
    for md_path in _iter_md_files():
        text = md_path.read_text(encoding="utf-8")
        for lineno, line in enumerate(text.splitlines(), start=1):
            for url in _LINK_RE.findall(line):
                url = url.strip().strip("'\"")
                if not url or _is_external(url):
                    continue
                if url.startswith("#"):  # same-file anchor
                    continue
                if url.startswith("/"):  # ambiguous root-relative; out of scope
                    continue
                target = url.split("#", 1)[0].strip()
                if not target:
                    continue
                resolved = (md_path.parent / target).resolve()
                if not resolved.exists():
                    rel_src = md_path.relative_to(_REPO_ROOT)
                    broken.append(
                        f"{rel_src}:{lineno}  →  {url}  "
                        f"(resolved {resolved.relative_to(_REPO_ROOT) if _REPO_ROOT in resolved.parents else resolved})"
                    )
    if broken:
        raise AssertionError(
            f"Found {len(broken)} broken markdown link(s):\n  "
            + "\n  ".join(broken)
        )
