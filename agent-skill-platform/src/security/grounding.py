"""End-of-stream grounding check: did the model claim files that don't exist?

Scans the raw answer text for absolute path references that resolve inside
the session workspace, and verifies each refers to a real file. Paths
outside the workspace are out of scope here — ``sanitize_text`` already
redacts those before the prose ships to the client.

Trailer-style: runs once after the SDK turn completes. File IO is too
expensive to run per chunk, and the goal (telling the operator that the
model claimed an artifact that isn't on disk) is meaningful only on the
full answer.

Output is a list of paths *relative* to the workspace so that warnings
don't leak the absolute session-scoped layout.
"""

from __future__ import annotations

import re
from pathlib import Path

# Match an absolute path that ends in a file extension. The ``[^...]+``
# class is the same conservative terminator set used by ``sanitize._PATH_TAIL``
# — stop at whitespace, quotes, brackets, pipes — and the trailing ``\.ext``
# requirement filters out directory-only references and prose tokens like
# ``a/b``. Greedy ``+`` plus the extension anchor handle paths whose
# directories themselves contain dots (``/a/some.dir/file.md``).
_ABS_PATH_WITH_EXT_RE = re.compile(r"/[^\s'\"<>|*?`()\[\]]+\.[A-Za-z0-9]{1,10}")


def find_missing_kb_files(text: str, workspace: str) -> list[str]:
    """Return workspace-relative paths claimed in ``text`` that don't exist.

    Order of first appearance is preserved; duplicates are removed. Paths
    that resolve outside ``workspace`` are skipped — they are either
    sanitised by ``sanitize_text`` or genuinely external references the
    grounding check has no opinion on.
    """
    if not text or not workspace:
        return []
    try:
        ws = Path(workspace).resolve(strict=False)
    except (OSError, ValueError):
        return []
    missing: list[str] = []
    seen: set[str] = set()
    for raw in _ABS_PATH_WITH_EXT_RE.findall(text):
        try:
            p = Path(raw).resolve(strict=False)
            rel = p.relative_to(ws)
        except (OSError, ValueError):
            continue
        key = rel.as_posix()
        if key in seen:
            continue
        seen.add(key)
        if not p.is_file():
            missing.append(key)
    return missing
