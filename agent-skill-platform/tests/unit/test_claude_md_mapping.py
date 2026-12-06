"""Mechanically verify the ".claude/code-to-doc-map.md" "代码文件 → 文档映射表"
left column still points to real files.

P1.3 文档 CI 三件套之三. The mapping table is the canonical
"if you change this file, also update these docs" registry — hand-
maintained, easy to silently rot when ``src/`` is reorganised. This test
parses the table and asserts every column-1 path resolves (wildcards
require at least one glob hit).

Heuristic for table-row detection: rows that start with ``| `src/`` —
that's what every current row of this specific table looks like.

The mapping table uses a prefix-elision convention: the first backtick
path in a column-1 cell is the *anchor* (absolute, e.g.
``src/api/runner/__init__.py``), and any following backtick segments
within the same cell may be written as continuations relative to a
parent of the anchor (e.g. ``runner/batch.py`` next to anchor
``src/api/runner/__init__.py`` means ``src/api/runner/batch.py``). The
parser walks anchor's parent chain looking for the first existing
``parent / continuation`` — matching how a human reads the elided form.

Wildcards (``src/api/routes/*.py``) are resolved via ``Path.glob``. A
wildcard with zero matches is reported as drift.

The table used to live in CLAUDE.md but was moved out to keep the main
file focused on per-edit invariants; see CLAUDE.md "规范类索引" section
for the index pointer.
"""

from __future__ import annotations

import re
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_MAPPING_FILE = _REPO_ROOT / ".claude" / "code-to-doc-map.md"

_PATH_EXT_RE = re.compile(
    r"\.(py|md|toml|yaml|yml|sh|sql|conf|cfg|json)$"
)

_ROOT_PREFIXES = (
    "src/", "tests/", "docs/", "scripts/", "deploy/",
    "project_sources/", "skills/",
)


def _path_segments_in_col1(row: str) -> list[str]:
    cells = row.split("|")
    if len(cells) < 4:
        return []
    col1 = cells[1]
    out: list[str] = []
    for segment in re.findall(r"`([^`]+)`", col1):
        segment = segment.strip()
        if "/" in segment and _PATH_EXT_RE.search(segment):
            out.append(segment)
    return out


def _is_absolute(segment: str) -> bool:
    return any(segment.startswith(p) for p in _ROOT_PREFIXES)


def _resolve_continuation(anchor: str, cont: str) -> Path | None:
    """Walk anchor's parent chain; return the first parent under which
    ``cont`` (literal or glob) resolves to something on disk."""
    parent = (_REPO_ROOT / anchor).parent
    while True:
        if "*" in cont:
            if list(parent.glob(cont)):
                return parent / cont
        else:
            candidate = parent / cont
            if candidate.exists():
                return candidate
        if parent == _REPO_ROOT or parent.parent == parent:
            return None
        parent = parent.parent


def _absolute_exists(segment: str) -> bool:
    if "*" in segment:
        return bool(list(_REPO_ROOT.glob(segment)))
    return (_REPO_ROOT / segment).exists()


def test_claude_md_code_mapping_paths_exist() -> None:
    text = _MAPPING_FILE.read_text(encoding="utf-8")
    broken: list[str] = []
    saw_any_row = False
    for lineno, line in enumerate(text.splitlines(), start=1):
        if not line.startswith("| `src/"):
            continue
        saw_any_row = True
        segments = _path_segments_in_col1(line)
        if not segments:
            continue
        anchor = segments[0]
        if not _is_absolute(anchor):
            broken.append(
                f"L{lineno}: first cell path `{anchor}` does not start with a known root prefix"
            )
            continue
        if not _absolute_exists(anchor):
            broken.append(f"L{lineno}: `{anchor}`")
        for cont in segments[1:]:
            if _is_absolute(cont):
                if not _absolute_exists(cont):
                    broken.append(f"L{lineno}: `{cont}`")
            else:
                if _resolve_continuation(anchor, cont) is None:
                    broken.append(
                        f"L{lineno}: `{cont}` cannot resolve from anchor `{anchor}` "
                        f"or any of its parents"
                    )
    assert saw_any_row, (
        ".claude/code-to-doc-map.md '代码文件 → 文档映射表' produced zero "
        "recognisable rows — did the table format change? Row heuristic is "
        "`| \\`src/...`. Update the row detector or rename this test if the "
        "table moved."
    )
    if broken:
        raise AssertionError(
            f".claude/code-to-doc-map.md mapping table has {len(broken)} "
            f"stale row(s):\n  " + "\n  ".join(broken)
        )
