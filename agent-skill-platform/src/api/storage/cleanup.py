"""``results/`` directory paths + idle-session cleanup.

Owns ``RESULTS_DIR`` (the per-session workspace + artifact root),
``REGISTRY_FILE`` (legacy JSON registry, retained only for migration),
and the periodic eviction sweep that removes session directories whose
``mtime`` is older than ``RESULTS_TTL_HOURS``.

Lives in ``storage`` because the artifact registry and workspace IO are
the only things that touch this directory; nothing here belongs in the
HTTP / runtime layer.
"""

import os
import shutil
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from _logging import get_logger
from config import get_project_root

RESULTS_DIR = get_project_root() / "results"
REGISTRY_FILE = RESULTS_DIR / "_registry.json"

# Default: evict results older than 7 days
RESULTS_TTL_HOURS = int(os.getenv("RESULTS_TTL_HOURS", "168"))

# Wall-time cap on the post-sweep disk-size probe so a multi-thousand-
# session ``results/`` tree doesn't extend the periodic cleanup tick
# unboundedly. Beyond the cap the summary records ``results_disk_mb=
# skipped`` rather than a misleadingly-low partial number.
_DISK_PROBE_TIMEOUT_S = float(os.getenv("RESULTS_CLEANUP_DISK_PROBE_TIMEOUT_S", "2.0"))

_logger = get_logger(__name__)


def _measure_disk_mb(path: Path, timeout_s: float) -> tuple[int, bool]:
    """Sum file sizes under ``path`` in MB.

    Returns ``(mb, complete)``. Aborts and returns ``(partial_mb, False)``
    when ``timeout_s`` elapsed so the caller marks the metric ``skipped``
    rather than reporting an unfaithful low value.
    """
    deadline = time.monotonic() + timeout_s
    total = 0
    for root, _, files in os.walk(path):
        if time.monotonic() > deadline:
            return total // (1024 * 1024), False
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                continue
    return total // (1024 * 1024), True


def touch_session(session_id: str) -> None:
    """Refresh ``results/<session_id>`` mtime so the TTL janitor measures
    idle time from last activity, not session creation.

    ``cleanup_expired_results`` stats ``results/<sid>`` (the entry yielded by
    ``RESULTS_DIR.iterdir()``). Writes deep under ``workspace/`` update that
    subdir's mtime but not the parent the sweep checks, so an actively-resumed
    long-lived session would otherwise be reaped on its creation-time clock.
    Resume paths call this (via ``runner.workspace.ensure_workspace``) to keep
    the disk TTL aligned with the DB's ``last_active_at``. Best-effort: a
    missing dir (already reaped, about to be re-provisioned) is a no-op.
    """
    try:
        os.utime(RESULTS_DIR / session_id)
    except OSError:
        # Missing or concurrently removed result dirs are re-created on demand.
        pass


def cleanup_expired_results() -> int:
    """Remove results directories older than RESULTS_TTL_HOURS.

    Returns the number of directories removed. Emits one
    ``[results-cleanup-summary]`` line per invocation regardless of outcome
    so operators see a heartbeat confirming the periodic sweep is running
    even when nothing was evicted.
    """
    started = time.monotonic()

    if not RESULTS_DIR.exists():
        _logger.info(
            "[results-cleanup-summary] swept=0 removed=0 errors=0 kept=0 "
            "session_dirs=0 results_disk_mb=0 duration_ms=0"
        )
        return 0

    cutoff = datetime.now(UTC) - timedelta(hours=RESULTS_TTL_HOURS)
    removed = 0
    errors = 0
    swept = 0

    for entry in RESULTS_DIR.iterdir():
        if not entry.is_dir():
            continue
        swept += 1
        try:
            mtime = datetime.fromtimestamp(entry.stat().st_mtime, tz=UTC)
            if mtime < cutoff:
                shutil.rmtree(entry)
                removed += 1
                _logger.info(
                    "[results-cleanup] removed %s (mtime=%s)",
                    entry.name,
                    mtime.isoformat(),
                )
        except Exception as exc:
            _logger.warning(
                "[results-cleanup] failed to remove %s: %s", entry.name, exc
            )
            errors += 1

    kept = swept - removed - errors
    session_dirs = swept - removed
    disk_mb, disk_complete = _measure_disk_mb(RESULTS_DIR, _DISK_PROBE_TIMEOUT_S)
    disk_field = (
        f"results_disk_mb={disk_mb}" if disk_complete else "results_disk_mb=skipped"
    )
    duration_ms = int((time.monotonic() - started) * 1000)

    _logger.info(
        "[results-cleanup-summary] swept=%d removed=%d errors=%d kept=%d "
        "session_dirs=%d %s duration_ms=%d",
        swept,
        removed,
        errors,
        kept,
        session_dirs,
        disk_field,
        duration_ms,
    )
    return removed
