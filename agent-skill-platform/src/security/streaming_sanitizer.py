"""Sliding-window companion to ``sanitize_text``.

Used by the streaming output path to scrub absolute paths from text as it
arrives, without buffering the full turn. Holds a tail of ``window`` chars
to catch path strings that span chunk boundaries; emits everything before
the tail after running the same regex set as ``sanitize_text``.

Output-pattern scan (``scan_output_patterns``) runs on each emitted prefix
so ``OUTPUT_PATTERN_HIT`` audit events fire continuously rather than only
at end of stream.
"""

from __future__ import annotations

from .sanitize import sanitize_text, scan_output_patterns


class StreamingSanitizer:
    def __init__(self, window: int = 1024, *, source: str = "stream") -> None:
        if window <= 0:
            raise ValueError("window must be positive")
        self._window = window
        self._source = source
        self._buf: str = ""

    def feed(self, text: str) -> str:
        """Append ``text`` to internal buffer; return any sanitized prefix
        safe to emit (everything except the trailing ``window`` chars)."""
        if not text:
            return ""
        self._buf += text
        if len(self._buf) <= self._window:
            return ""
        emit_len = len(self._buf) - self._window
        raw_prefix = self._buf[:emit_len]
        self._buf = self._buf[emit_len:]
        cleaned = sanitize_text(raw_prefix)
        scan_output_patterns(cleaned, source=self._source)
        return cleaned

    def flush(self) -> str:
        """Drain remaining buffer (sanitized). Idempotent after first call."""
        if not self._buf:
            return ""
        cleaned = sanitize_text(self._buf)
        scan_output_patterns(cleaned, source=self._source)
        self._buf = ""
        return cleaned
