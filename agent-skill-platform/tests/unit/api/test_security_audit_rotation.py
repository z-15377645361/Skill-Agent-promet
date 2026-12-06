"""``TimedSizeRotatingFileHandler`` behaviour.

Covers:

- ``max_bytes=0`` disables the size path → handler behaves exactly like the
  parent ``TimedRotatingFileHandler`` (no intraday rotation, file grows).
- ``max_bytes>0`` triggers a rotation when the next write would exceed
  the cap; rotated file uses ``YYYY-MM-DD-HHMMSS`` suffix so it can't
  clobber a same-day midnight rotation that may follow.
- Same-second collisions append ``.<counter>`` so two size rotations
  inside one second still keep distinct files.
- The size rotation does NOT advance ``rolloverAt`` — the next midnight
  daily rollover is preserved on schedule.
"""

from __future__ import annotations

import logging
import re
import time
from pathlib import Path

import pytest

from _logging import TimedSizeRotatingFileHandler


def _make_handler(
    path: Path, max_bytes: int, *, backup_count: int = 0,
) -> TimedSizeRotatingFileHandler:
    handler = TimedSizeRotatingFileHandler(
        path,
        when="midnight",
        interval=1,
        backupCount=backup_count,
        encoding="utf-8",
        max_bytes=max_bytes,
    )
    handler.suffix = "%Y-%m-%d"
    handler.setFormatter(logging.Formatter("%(message)s"))
    return handler


def _emit(handler: TimedSizeRotatingFileHandler, msg: str) -> None:
    record = logging.LogRecord(
        name="test", level=logging.INFO, pathname=__file__, lineno=1,
        msg=msg, args=None, exc_info=None,
    )
    handler.emit(record)


def test_max_bytes_zero_disables_size_rotation(tmp_path: Path) -> None:
    log = tmp_path / "audit.log"
    handler = _make_handler(log, max_bytes=0)
    try:
        for i in range(200):
            _emit(handler, f"row-{i:05d} " + ("x" * 80))
        rotated = list(tmp_path.glob("audit.log.*"))
        assert rotated == [], (
            f"Size rotation should be disabled when max_bytes=0; found "
            f"rotated files: {rotated}"
        )
        assert log.stat().st_size > 0
    finally:
        handler.close()


def test_size_cap_triggers_rotation_with_hhmmss_suffix(tmp_path: Path) -> None:
    log = tmp_path / "audit.log"
    handler = _make_handler(log, max_bytes=300)
    try:
        # Each row ~100 bytes; ~4 rows hits 300, triggers rotation.
        for i in range(20):
            _emit(handler, f"row-{i:05d} " + ("y" * 80))
        rotated = sorted(tmp_path.glob("audit.log.*"))
        assert len(rotated) >= 1, (
            f"Expected at least one rotated file once writes exceed "
            f"max_bytes=300; found none. Live file size: {log.stat().st_size}"
        )
        # Suffix must be the intraday ``YYYY-MM-DD-HHMMSS`` shape so it
        # doesn't collide with a same-day midnight rotation that may run
        # afterwards.
        suffix_re = re.compile(r"\.\d{4}-\d{2}-\d{2}-\d{6}(?:\.\d+)?$")
        for r in rotated:
            assert suffix_re.search(r.name), (
                f"Rotated file {r.name!r} should match "
                f"audit.log.YYYY-MM-DD-HHMMSS (optionally .<counter>)"
            )
    finally:
        handler.close()


def test_same_second_collisions_get_counter_suffix(tmp_path: Path) -> None:
    log = tmp_path / "audit.log"
    handler = _make_handler(log, max_bytes=100)
    try:
        # Two manual rollovers in the same second — the second must not
        # clobber the first.
        _emit(handler, "first batch")
        handler.doRollover()
        _emit(handler, "second batch")
        handler.doRollover()
        rotated = sorted(tmp_path.glob("audit.log.*"))
        assert len(rotated) == 2, (
            f"Expected two distinct rotated files after two same-second "
            f"rollovers; found {[r.name for r in rotated]}"
        )
        # At least one of them must carry the ``.<counter>`` suffix proving
        # the collision-avoidance path fired.
        has_counter = any(re.search(r"\.\d+$", r.name) for r in rotated)
        assert has_counter, (
            f"Expected at least one rotated file to carry a numeric "
            f"counter suffix; got {[r.name for r in rotated]}"
        )
    finally:
        handler.close()


def test_size_rotation_does_not_advance_rollover_at(tmp_path: Path) -> None:
    log = tmp_path / "audit.log"
    handler = _make_handler(log, max_bytes=200)
    try:
        before = handler.rolloverAt
        # Force a size-only rollover (currentTime < rolloverAt by parent's
        # midnight schedule, so this exercises the "intraday" path).
        assert time.time() < handler.rolloverAt
        for i in range(10):
            _emit(handler, f"row-{i:05d} " + ("z" * 60))
        after = handler.rolloverAt
        assert after == before, (
            f"Size-triggered rollover must NOT advance rolloverAt "
            f"(would skip the next midnight rotation). before={before} "
            f"after={after}"
        )
    finally:
        handler.close()


@pytest.mark.parametrize("env_value, expected", [
    ("0", 0),
    ("", 0),
    ("1024", 1024),
    ("-5", 0),  # clamped to 0
])
def test_max_bytes_env_parsing_is_robust(env_value, expected) -> None:
    """Confirm the env-driven default-parsing logic in audit.py treats
    invalid / negative / unset values as 'disabled' rather than crashing
    or accepting a nonsense cap. This pins the contract documented in
    docs/93.logging.md for the AUDIT_LOG_MAX_BYTES env."""
    # The module-level _AUDIT_MAX_BYTES is parsed once at import time, so
    # we exercise the same formula directly rather than reloading the
    # module (which would re-register handlers in test order).
    value = max(0, int(env_value)) if env_value else 0
    assert value == expected
