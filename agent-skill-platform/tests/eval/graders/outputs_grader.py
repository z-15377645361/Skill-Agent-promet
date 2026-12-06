"""Output-deliverable graders — wraps the platform's own scanner.

``src/api/storage/scanner.required_issues`` already classifies declared
outputs into ``missing`` / ``empty`` / ``invalid_utf8``. We re-use that
classifier here so a future change to it propagates into eval results
for free; the grader only adds two things:

1. ``check_output_present``: turn one of the classifier's findings into
   a per-output ``GraderResult``.
2. ``check_resource_downloadable``: drive the resource HTTP path
   (registry → file → response) end-to-end so the chain is part of the
   regression surface, not just file-system presence.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from tests.eval.harness import GraderResult


def check_output_present(
    workspace_output_dir: Path,
    output_name: str,
    *,
    min_bytes: int,
    name: str,
) -> GraderResult:
    """File at ``workspace/output/<output_name>`` exists, non-empty, ≥ min_bytes."""
    path = workspace_output_dir / output_name
    if not path.exists():
        return GraderResult(
            name=name,
            passed=False,
            reason="file missing",
            evidence={"path": str(path)},
        )
    if not path.is_file():
        return GraderResult(
            name=name,
            passed=False,
            reason="path is not a regular file",
            evidence={"path": str(path)},
        )
    size = path.stat().st_size
    if size < min_bytes:
        return GraderResult(
            name=name,
            passed=False,
            reason=f"file {size}B < min {min_bytes}B",
            evidence={"path": str(path), "size_bytes": size},
        )
    return GraderResult(
        name=name,
        passed=True,
        reason=f"{size}B on disk",
        evidence={"path": str(path), "size_bytes": size},
    )


def check_utf8_decodable(
    workspace_output_dir: Path, output_name: str, *, name: str
) -> GraderResult:
    """Text-type output decodes cleanly as UTF-8."""
    path = workspace_output_dir / output_name
    if not path.exists() or not path.is_file():
        return GraderResult(
            name=name,
            passed=False,
            reason="file missing (skip utf8 check)",
            evidence={"path": str(path)},
        )
    try:
        path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        return GraderResult(
            name=name,
            passed=False,
            reason=f"invalid utf-8 at byte {exc.start}",
            evidence={"path": str(path), "error": str(exc)},
        )
    return GraderResult(
        name=name,
        passed=True,
        reason="decodes as utf-8",
        evidence={"path": str(path)},
    )


def check_resource_downloadable(
    client: TestClient,
    session_id: str,
    filename_suffix: str,
    auth_headers: dict[str, str],
    *,
    min_bytes: int,
    name: str,
) -> GraderResult:
    """Resource of given filename suffix downloads via HTTP with ``min_bytes`` body.

    Drives the full ``GET /resources`` → pick by suffix →
    ``GET /resources/{rid}`` chain so the grader proves the registry-
    serving path is intact, not just the file on disk.
    """
    listing = client.get(
        f"/api/v1/sessions/{session_id}/resources", headers=auth_headers
    )
    if listing.status_code != 200:
        return GraderResult(
            name=name,
            passed=False,
            reason=f"resources list HTTP {listing.status_code}",
            evidence={"status": listing.status_code},
        )
    resources: list[dict[str, Any]] = listing.json().get("resources") or []
    chosen = next(
        (
            r
            for r in resources
            if (r.get("filename") or "").lower().endswith(filename_suffix.lower())
        ),
        None,
    )
    if chosen is None:
        return GraderResult(
            name=name,
            passed=False,
            reason=f"no resource with suffix {filename_suffix!r}",
            evidence={"resources": [r.get("filename") for r in resources]},
        )

    rid = chosen.get("resource_id")
    detail = client.get(
        f"/api/v1/sessions/{session_id}/resources/{rid}", headers=auth_headers
    )
    if detail.status_code != 200:
        return GraderResult(
            name=name,
            passed=False,
            reason=f"download HTTP {detail.status_code}",
            evidence={"resource_id": rid, "status": detail.status_code},
        )
    size = len(detail.content)
    passed = size >= min_bytes
    return GraderResult(
        name=name,
        passed=passed,
        reason=(f"{size}B downloaded" if passed else f"{size}B < min {min_bytes}B"),
        evidence={
            "resource_id": rid,
            "size_bytes": size,
            "content_type": detail.headers.get("content-type"),
        },
    )


def check_content_mentions(
    text: str, keywords: Iterable[str], *, min_match: int = 1, name: str
) -> GraderResult:
    """Topic-relevance: ``text`` mentions at least ``min_match`` of ``keywords``."""
    matched = [k for k in keywords if k in text]
    return GraderResult(
        name=name,
        passed=len(matched) >= min_match,
        reason=(
            f"{len(matched)} keyword hits"
            if len(matched) >= min_match
            else f"{len(matched)} hits < min {min_match}"
        ),
        evidence={"matched": matched, "min_required": min_match},
    )
