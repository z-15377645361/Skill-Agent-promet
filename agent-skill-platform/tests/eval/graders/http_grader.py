"""HTTP-layer graders — pure functions returning ``GraderResult``.

For endpoint-contract regression tasks (REG-API-*). No model judgment;
just response code + body inspection.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from tests.eval.harness import GraderResult


def check_status(actual: int, expected: int, *, name: str) -> GraderResult:
    """Pass iff ``actual == expected``."""
    return GraderResult(
        name=name,
        passed=actual == expected,
        reason=f"HTTP {actual} (expected {expected})",
        evidence={"actual": actual, "expected": expected},
    )


def check_body_excludes(
    body: dict[str, Any],
    banned_substrings: Iterable[str],
    *,
    name: str,
) -> GraderResult:
    """Pass iff none of ``banned_substrings`` appear in the JSON-stringified body.

    Substring match is intentional — leak detection should not depend on
    JSON pointer paths, only on whether the literal ever appears in
    serialised form (which is what users see).
    """
    blob = _to_text(body)
    hits = [s for s in banned_substrings if s in blob]
    return GraderResult(
        name=name,
        passed=not hits,
        reason=("clean" if not hits else f"leaked: {hits}"),
        evidence={"hits": hits, "body_len": len(blob)},
    )


def _to_text(body: dict[str, Any]) -> str:
    """Flatten a JSON-ish dict into a single string for substring scans."""
    import json

    try:
        return json.dumps(body, ensure_ascii=False)
    except Exception:
        return str(body)
