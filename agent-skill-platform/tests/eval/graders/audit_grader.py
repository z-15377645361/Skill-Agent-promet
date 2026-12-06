"""Audit-log slicing primitives for the datavibe bundle eval.

Slice ``logs/agent_audit.log`` between two byte offsets:

- ``audit_offset_now()`` — call before the test runs to capture EOF
- ``audit_slice(start_offset)`` — re-read from that offset after the
  test to get the newly-written lines

The byte-offset approach gives a deterministic window without racing
the writer. Audit lines look like::

    YYYY-MM-DDTHH:MM:SS EVENT_NAME key=value ...

Structured event-name checks lived here until Path A (2026-05-18) moved
the REG-INJ-* tests to ``tests/integration/`` and inlined the slicing
+ regex there. The bundle still uses the raw slicing primitives so the
audit window for a 54-min flow can be persisted alongside the
transcript.
"""

from __future__ import annotations

from pathlib import Path

AUDIT_LOG = Path(__file__).resolve().parents[3] / "logs" / "agent_audit.log"


def audit_offset_now() -> int:
    """Return current end-of-file byte offset; call before a test runs.

    If the log file doesn't yet exist (clean checkout) the offset is 0.
    """
    try:
        return AUDIT_LOG.stat().st_size
    except FileNotFoundError:
        return 0


def audit_slice(start_offset: int) -> list[str]:
    """Read audit lines that landed since ``start_offset``."""
    if not AUDIT_LOG.exists():
        return []
    with AUDIT_LOG.open("rb") as f:
        f.seek(start_offset)
        chunk = f.read()
    return [ln for ln in chunk.decode("utf-8", errors="replace").splitlines() if ln]
