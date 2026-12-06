"""Eval harness primitives — shared by all task modules under tasks/.

Contract:

- ``GraderResult`` is the unit of evaluation; tasks compose many of them
  into one trial result via ``write_trial_result``.
- ``start_session`` / ``continue_session`` are thin wrappers over the two
  HTTP endpoints that drive any conversation skill; ``write_turn`` dumps
  the raw response next to the trial directory.
- Tasks do their own assertions — the harness never decides pass/fail.

Trial directory layout (under ``.scratch/eval-runs/<date>/<task_id>/trial-<n>/``):

    task.json                # task metadata at run time
    turn-0-start.json        # /start response
    turn-1-chat.json         # /chat response, if any
    grader-result.json       # final pass/fail + per-check evidence
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

# ---------------------------------------------------------------------------
# Grader result
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class GraderResult:
    """One check's outcome. Compose many per trial."""

    name: str
    passed: bool
    reason: str
    evidence: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# HTTP drivers
# ---------------------------------------------------------------------------


def start_session(
    client: TestClient,
    project: str,
    skill: str,
    topic: str,
    auth_headers: dict[str, str],
) -> tuple[int, dict[str, Any]]:
    """POST /start. Returns (status_code, response_body_or_error_dict).

    Caller decides what status means — the harness doesn't ``assert`` here
    because tasks like REG-API-02 expect 422 as the pass condition.
    """
    resp = client.post(
        f"/api/v1/projects/{project}/conversations/{skill}/start",
        json={"topic": topic},
        headers=auth_headers,
    )
    return resp.status_code, _safe_json(resp)


def continue_session(
    client: TestClient,
    session_id: str,
    feedback: str,
    auth_headers: dict[str, str],
) -> tuple[int, dict[str, Any]]:
    """POST /chat. Same contract as ``start_session``."""
    resp = client.post(
        f"/api/v1/sessions/{session_id}/chat",
        json={"feedback": feedback},
        headers=auth_headers,
    )
    return resp.status_code, _safe_json(resp)


def _safe_json(resp) -> dict[str, Any]:
    """Return JSON body when possible; wrap raw text otherwise.

    422 bodies always JSON; some 500s may return HTML — caller still gets
    a stable dict shape for evidence capture.
    """
    try:
        return resp.json()
    except Exception:
        return {"_raw_text": resp.text}


# ---------------------------------------------------------------------------
# Transcript dumping
# ---------------------------------------------------------------------------


def write_turn(
    trial_path: Path,
    turn_idx: int,
    label: str,
    status_code: int,
    body: dict[str, Any],
) -> None:
    """Persist one HTTP exchange under the trial directory."""
    payload = {
        "turn_idx": turn_idx,
        "label": label,
        "status_code": status_code,
        "body": body,
        "captured_at": _now_iso(),
    }
    out = trial_path / f"turn-{turn_idx}-{label}.json"
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def write_task_metadata(trial_path: Path, task_id: str, trial_idx: int, **extra) -> None:
    """Write a small task.json so transcripts are self-describing."""
    payload = {
        "task_id": task_id,
        "trial_idx": trial_idx,
        "started_at": _now_iso(),
        **extra,
    }
    (trial_path / "task.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def write_trial_result(
    trial_path: Path,
    task_id: str,
    trial_idx: int,
    checks: list[GraderResult],
    duration_ms: int,
) -> bool:
    """Persist the combined trial outcome. Returns True iff all checks passed."""
    passed = all(c.passed for c in checks)
    payload = {
        "task_id": task_id,
        "trial_idx": trial_idx,
        "passed": passed,
        "duration_ms": duration_ms,
        "finished_at": _now_iso(),
        "checks": [asdict(c) for c in checks],
    }
    (trial_path / "grader-result.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return passed


# ---------------------------------------------------------------------------
# Timing
# ---------------------------------------------------------------------------


class trial_timer:
    """Context manager that records monotonic ms elapsed.

    Use::

        with trial_timer() as t:
            ... do work ...
        write_trial_result(..., duration_ms=t.ms)
    """

    def __enter__(self) -> trial_timer:
        self._start = time.monotonic()
        self.ms = 0
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        del exc_type, exc, tb
        self.ms = int((time.monotonic() - self._start) * 1000)


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")
