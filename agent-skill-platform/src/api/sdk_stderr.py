"""Per-session Claude SDK subprocess stderr capture.

The SDK surfaces some subprocess failures as a generic ``ProcessError`` whose
``stderr`` field only says to check stderr output. This module provides the
small runtime interface the stream driver needs: capture recent stderr lines
per platform session, read them for classification, and clear stale buffers.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable

from _logging import get_logger

# Cap each captured stderr line so a runaway subprocess cannot blow up
# ``agent.log``. 4 KiB fits any realistic CLI message; longer payloads become
# consecutive log entries naturally.
_SDK_STDERR_LINE_CAP = 4096

# Per-session ring buffer of recent stderr lines. Sized to comfortably hold a
# multi-line panic dump (50 x 4 KiB ~= 200 KiB worst case per session).
_SDK_STDERR_BUFFER_MAX_LINES = 50
_SDK_STDERR_BUFFERS: dict[str, deque[str]] = {}


def recent_sdk_stderr(session_id: str) -> list[str]:
    """Return recent SDK subprocess stderr lines captured for ``session_id``."""

    buf = _SDK_STDERR_BUFFERS.get(session_id)
    return list(buf) if buf is not None else []


def clear_sdk_stderr_buffer(session_id: str) -> None:
    """Drop the per-session stderr ring."""

    _SDK_STDERR_BUFFERS.pop(session_id, None)


def make_sdk_stderr_handler(session_id: str | None) -> Callable[[str], None] | None:
    """Return a per-line stderr callback bound to ``session_id``.

    The SDK reads stderr in a detached task that does not inherit the request's
    ContextVars. Bind the session id explicitly so log lines and buffers can be
    attributed to the platform session that owns the subprocess.
    """

    if not session_id:
        return None

    sdk_logger = get_logger("sdk.subprocess")

    def _handler(line: str) -> None:
        stripped = line.rstrip()
        if not stripped:
            return
        if len(stripped) > _SDK_STDERR_LINE_CAP:
            stripped = stripped[:_SDK_STDERR_LINE_CAP] + "...[truncated]"
        buf = _SDK_STDERR_BUFFERS.setdefault(
            session_id,
            deque(maxlen=_SDK_STDERR_BUFFER_MAX_LINES),
        )
        buf.append(stripped)
        sdk_logger.info("[sdk-stderr] session=%s %s", session_id, stripped)

    return _handler
