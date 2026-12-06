"""Anti-drift guard for the doc-map-nudge hook.

`.claude/hooks/doc-map-nudge.py` hand-maintains a `DOC_MAP` that duplicates the
human-facing table in `.claude/code-to-doc-map.md` (the hook can't parse the
markdown at runtime). The two drifted once: a stale `src/constants.py` trigger
(real path is `src/security/constants.py`) became a dead rule that never fired.

This test asserts every trigger path pattern in DOC_MAP resolves to at least one
real path, and every file-shaped doc target exists — so a renamed/removed file
turns a silent dead rule into a red test instead.
"""
from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
_HOOK = REPO_ROOT / ".claude" / "hooks" / "doc-map-nudge.py"

_FILE_PATH_RE = re.compile(r"^(docs|tests|src|skills|project_sources)/.*\.\w+$")


def _load_doc_map() -> list:
    spec = importlib.util.spec_from_file_location("doc_map_nudge", _HOOK)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.DOC_MAP


def _resolves(pattern: str) -> bool:
    if pattern.endswith("/"):  # directory prefix match
        return (REPO_ROOT / pattern.rstrip("/")).is_dir()
    if "*" in pattern:  # glob
        return any(REPO_ROOT.glob(pattern))
    return (REPO_ROOT / pattern).exists()


_DOC_MAP = _load_doc_map()
_TRIGGER_PATTERNS = [(p, patterns) for patterns, _docs, _t, _e in _DOC_MAP for p in patterns]
_DOC_TARGETS = [
    d for _patterns, docs, _t, _e in _DOC_MAP for d in docs if _FILE_PATH_RE.match(d)
]


@pytest.mark.parametrize("pattern,_group", _TRIGGER_PATTERNS, ids=[p for p, _ in _TRIGGER_PATTERNS])
def test_doc_map_trigger_path_resolves(pattern: str, _group: list[str]) -> None:
    assert _resolves(pattern), (
        f"doc-map-nudge DOC_MAP trigger {pattern!r} matches no real path — "
        f"dead rule. Fix the pattern or remove the entry (sync with code-to-doc-map.md)."
    )


@pytest.mark.parametrize("doc", sorted(set(_DOC_TARGETS)))
def test_doc_map_doc_target_exists(doc: str) -> None:
    assert (REPO_ROOT / doc).exists(), (
        f"doc-map-nudge DOC_MAP points to a doc that doesn't exist: {doc!r}"
    )
