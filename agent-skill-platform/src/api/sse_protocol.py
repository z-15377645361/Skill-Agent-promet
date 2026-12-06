"""Single source of truth for the SSE wire protocol — event-type names and
error codes shared by the producers (``chat.stream_events`` /
``runner.stream_publish`` / ``runner.stream_drive``) and their consumers.

These string VALUES cross the wire to geo-backend + the frontend, so the
values must stay byte-stable; this module exists only to stop the *platform's*
producer and consumer from drifting apart on a typo (a misspelled literal on
one side would silently break event handling). Leaf module — no imports — so
any layer can depend on it without a cycle.
"""

from __future__ import annotations

# --- SSE event types (the ``event`` field of every streamed frame) ----------
EVENT_TURN_START = "turn_start"
EVENT_PHASE = "phase"
EVENT_TEXT_CHUNK = "text_chunk"
EVENT_THINKING_DELTA = "thinking_delta"
EVENT_TOOL_PROGRESS = "tool_progress"
EVENT_TOOL_PROGRESS_DONE = "tool_progress_done"
EVENT_STATE = "state"
EVENT_TURN_END = "turn_end"
EVENT_REQUEST_END = "request_end"
EVENT_DONE = "done"
EVENT_WARNINGS = "warnings"
EVENT_SUMMARY = "summary"
EVENT_ERROR = "error"
EVENT_THINKING_FULL = "thinking_full"
EVENT_HEARTBEAT = "heartbeat"
EVENT_SESSION_ID = "session_id"

# --- error codes (the ``code`` field of an ``error`` frame) ------------------
ERRCODE_CONTENT_POLICY = "content_policy"
ERRCODE_INVALID_UPSTREAM = "invalid_upstream"
ERRCODE_INTERRUPTED = "interrupted"
ERRCODE_STREAM_FAILED = "stream_failed"
ERRCODE_CSIP_INVALID_MARKER = "csip_invalid_marker"
