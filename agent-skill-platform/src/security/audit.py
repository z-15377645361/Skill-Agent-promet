"""Audit log + non-blocking PostToolUse / Stop hooks.

The audit logger rotates daily at midnight; retention is configurable via
``AUDIT_LOG_BACKUP_DAYS`` (default 365 days). A size cap
(``AUDIT_LOG_MAX_BYTES``, default 0 = disabled) acts as a fallback for
single-day blowouts (red-team / load spikes). Hook callbacks here are
observation-only; blocking decisions live in ``guard``.
"""

from __future__ import annotations

import json
import logging
import logging.handlers
import os

from _logging import TimedSizeRotatingFileHandler

from .constants import PROJECT_ROOT

# How many rotated audit files to keep. 365 days by default — long enough for
# typical compliance review windows (annual audits, incident retro), short
# enough that the directory doesn't grow unbounded on long-running deployments.
# Set ``AUDIT_LOG_BACKUP_DAYS=0`` to keep forever (legacy behaviour).
_AUDIT_BACKUP_DAYS = int(os.getenv("AUDIT_LOG_BACKUP_DAYS", "365"))

# Intraday size cap (bytes). Default 0 = disabled. Recommended production
# value: 500 MiB or so — a normal day is well under 100 MiB; the cap
# protects against a runaway INJECTION_REJECTED loop or a misbehaving
# hook filling the disk before midnight rotation arrives. Set via env to
# avoid a code change for each deploy-specific value.
_AUDIT_MAX_BYTES = max(0, int(os.getenv("AUDIT_LOG_MAX_BYTES", "0")))

# ---------------------------------------------------------------------------
# Logger
# ---------------------------------------------------------------------------

_AUDIT_LOG_DIR = PROJECT_ROOT / "logs"
_AUDIT_LOG_DIR.mkdir(parents=True, exist_ok=True)

_audit = logging.getLogger("audit")

# Human-only injection review sink. Carries the RAW prompt / tool response that
# triggered the rule, paired by ``prompt_hash`` with the machine-safe entry in
# ``agent_audit.log``. Deliberately separate because:
#
# - ``agent_audit.log`` is read by ``log-auditor`` subagent + Claude Code
#   debug — putting raw injection payloads there turns the audit log itself
#   into a delayed injection corpus (LLM reads its own logs → secondary
#   injection).
# - For human incident review the raw text is essential ("what did the user
#   actually type / what did that web page actually say"). Hash + pattern
#   name alone is not enough to triage a false-positive complaint.
#
# Protections (file-level only — no special directory mode):
# 1. ``_RestrictedTimedRotatingFileHandler`` creates the file with O_CREAT |
#    mode=0o600 and ``os.fchmod(0o600)`` on every open (covers pre-existing
#    files with looser perms from earlier deploys).
# 2. log-auditor subagent's read scope (``.claude/agents/log-auditor.md``)
#    is documented to exclude this file. No machine enforcement — we trust
#    the agent definition + reviewer of any future change.
#
# Raw payloads can be large (a web page that triggered indirect injection
# can be MBs). ``_REVIEW_RAW_CAP`` truncates per record so a runaway page
# can't blow disk before midnight rotation.
_REVIEW_RAW_CAP = 64 * 1024  # 64 KiB per record; truncation marker visible

_review = logging.getLogger("injection_review")


class _RestrictedTimedRotatingFileHandler(logging.handlers.TimedRotatingFileHandler):
    """TimedRotatingFileHandler that creates / reopens files at mode 0o600.

    ``os.open(..., 0o600)`` ensures the file is created restricted (no
    brief 0644 window between ``open()`` and ``chmod()``). ``os.fchmod()``
    on every reopen tightens perms even if a previous deploy / operator
    left the file at a looser mode. On rotation, ``os.rename()`` preserves
    perms — the renamed-to-archive file inherits 0o600 from the live file.

    Production deploys on Linux. Windows is also supported for local teaching:
    ``os.fchmod`` is absent there, so the handler falls back to a best-effort
    path-based ``os.chmod`` without weakening the Linux file-descriptor path.
    """

    def _open(self):  # type: ignore[override]
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT
        fd = os.open(self.baseFilename, flags, 0o600)
        try:
            if hasattr(os, "fchmod"):
                os.fchmod(fd, 0o600)
            else:
                # Windows has no fchmod. chmod is only a best-effort local-dev
                # tightening there; production Linux still uses the opened fd.
                os.chmod(self.baseFilename, 0o600)
        except OSError:
            # Exotic FS / Windows ACL semantics may not support POSIX modes.
            # The O_CREAT mode already protects Linux creation; never make a
            # local teaching server fail merely because chmod is unsupported.
            pass
        return os.fdopen(fd, "a", encoding=self.encoding or "utf-8")


def init_audit_logging() -> None:
    """Configure audit + injection review logging with per-day rotation +
    optional size cap. Idempotent.

    The audit logger is intentionally **isolated** from application logging
    (``propagate=False``) so security events stay in a tamper-evident sink
    that is reviewed separately. Format is minimal and stable so log
    aggregation / forensic tooling can rely on it. ``AUDIT_LOG_MAX_BYTES``
    (default 0 = disabled) bounds the live-day file size for runaway
    protection; when 0 the handler is a no-op extension of
    :class:`TimedRotatingFileHandler`.

    The injection review sink (``logs/injection_review.log``) is set up here
    too so callers only need a single init point. Same rotation cadence as
    audit; file mode is 0o600 via :class:`_RestrictedTimedRotatingFileHandler`.
    """
    if not _audit.handlers:
        handler = TimedSizeRotatingFileHandler(
            _AUDIT_LOG_DIR / "agent_audit.log",
            when="midnight",
            interval=1,
            backupCount=_AUDIT_BACKUP_DAYS,
            encoding="utf-8",
            max_bytes=_AUDIT_MAX_BYTES,
        )
        handler.suffix = "%Y-%m-%d"
        handler.setFormatter(
            logging.Formatter(
                fmt="%(asctime)s %(message)s",
                datefmt="%Y-%m-%dT%H:%M:%S",
            )
        )
        _audit.addHandler(handler)
        _audit.setLevel(logging.INFO)
        _audit.propagate = False  # do not bleed audit events into application logs

    if not _review.handlers:
        review_handler = _RestrictedTimedRotatingFileHandler(
            _AUDIT_LOG_DIR / "injection_review.log",
            when="midnight",
            interval=1,
            backupCount=_AUDIT_BACKUP_DAYS,
            encoding="utf-8",
        )
        review_handler.suffix = "%Y-%m-%d"
        review_handler.setFormatter(
            logging.Formatter(
                fmt="%(asctime)s %(message)s",
                datefmt="%Y-%m-%dT%H:%M:%S",
            )
        )
        _review.addHandler(review_handler)
        _review.setLevel(logging.INFO)
        _review.propagate = False


def get_audit_logger() -> logging.Logger:
    """Return the audit logger (used by ``guard`` to share one sink)."""
    return _audit


def get_review_logger() -> logging.Logger:
    """Return the injection-review logger.

    Direct callers are rare; most code paths go through
    :func:`record_injection_review` which adds the sid / req / hash framing.
    Exposed for tests that need to capture / replace the sink.
    """
    return _review


def record_injection_review(
    *,
    event: str,
    source: str,
    raw: str,
    pattern: str | None = None,
    extra: dict | None = None,
) -> None:
    """Write one record to ``logs/injection_review.log``.

    Captures the raw injection-attempt text + sid / req context for human
    incident review. The matching ``agent_audit.log`` line carries only
    ``prompt_hash`` + pattern name — pair the two via ``prompt_hash`` when
    reviewing an incident:

        grep INJECTION_REJECTED logs/agent_audit.log     # find by pattern / sid
        # → note prompt_hash=<hex>
        grep prompt_hash=<hex>  logs/injection_review.log  # retrieve raw

    The raw payload is JSON-escaped to one line so each record stays
    greppable and multi-line payloads (HTML bodies, code blocks) don't
    break record boundaries. Truncated at ``_REVIEW_RAW_CAP`` (64 KiB)
    with a visible marker so a reviewer knows when truncation happened.

    Best-effort: any exception writing the review record is swallowed so
    a review-sink hiccup never blocks the security path itself (the
    matching audit row is the authoritative trace).
    """
    # Lazy import: ``_logging`` doesn't depend on this module, but importing
    # at module top would still drag ``_logging`` initialization into the
    # security package's import phase — keep it lazy for symmetry with the
    # other lazy imports in this file.
    from _logging import current_request, current_session

    try:
        sid = current_session() or "-"
        req = current_request() or "-"
        if len(raw) > _REVIEW_RAW_CAP:
            raw_capped = raw[:_REVIEW_RAW_CAP] + "…[truncated]"
        else:
            raw_capped = raw
        # JSON-escape just the raw field — keeps newlines / quotes from
        # breaking record boundaries. The wrapping ``raw_json={...}`` makes
        # the field grep-extractable: ``grep -oE 'raw_json=\\{[^}]*\\}'``.
        raw_json = json.dumps({"raw": raw_capped}, ensure_ascii=False)
        parts = [event, f"sid={sid}", f"req={req}", f"source={source}"]
        if pattern is not None:
            parts.append(f"pattern={pattern}")
        if extra:
            for k, v in extra.items():
                parts.append(f"{k}={v}")
        parts.append(f"raw_json={raw_json}")
        _review.info(" ".join(parts))
    except Exception:
        # Fail-soft. The audit log (which always fires alongside) carries
        # the pattern + hash; losing the raw payload for one record is
        # preferable to taking down the security check on a logging bug.
        pass


# ---------------------------------------------------------------------------
# PostToolUse / Stop hooks — observation only
# ---------------------------------------------------------------------------

# ``_safe_observation`` converts unhandled exceptions inside each hook into a
# ``HOOK_OBS_FAILED hook=<name>`` audit row + empty return, matching the
# fail-soft contract (audit failure must never block a tool call). The
# wrappers live in ``_hook_wrappers`` rather than ``guard`` so this module
# can decorate without creating a guard ↔ audit import cycle.
from ._hook_wrappers import _safe_observation  # noqa: E402


@_safe_observation("hook_audit_pre_tool")
async def hook_audit_pre_tool(input_data, tool_use_id, context):
    tool_name = input_data.get("tool_name", "unknown")
    # Lazy import: ``sanitize`` already imports this module's
    # ``get_audit_logger``, so importing at module top would create a
    # circular dependency. Hook fires per tool call (low frequency
    # vs file IO) so the import overhead is negligible after first call.
    from .sanitize import sanitize_text

    summary = {
        k: sanitize_text(str(v))[:120]
        for k, v in input_data.get("tool_input", {}).items()
    }
    _audit.info("PRE  tool=%s input=%s", tool_name, summary)
    return {"async_": True}


@_safe_observation("hook_audit_post_tool")
async def hook_audit_post_tool(input_data, tool_use_id, context):
    _audit.info(
        "POST tool=%s id=%s", input_data.get("tool_name", "unknown"), tool_use_id
    )
    return {"async_": True}


@_safe_observation("hook_log_tool_failure")
async def hook_log_tool_failure(input_data, tool_use_id, context):
    _audit.error(
        "FAIL tool=%s id=%s error=%s",
        input_data.get("tool_name", "unknown"),
        tool_use_id,
        str(input_data.get("error", ""))[:200],
    )
    return {}


@_safe_observation("hook_session_stop")
async def hook_session_stop(input_data, tool_use_id, context):
    _audit.info("STOP reason=%s", input_data.get("stop_reason", "unknown"))
    # Flush any pending per-stage execution counters so a session that
    # ends mid-stage still emits its final STAGE_EXECUTION_PATTERN row.
    # Lazy import: ``execution_pattern`` imports ``get_audit_logger``
    # from this module, so a top-level import would loop.
    from _logging import current_session

    from .execution_pattern import finalize_session_execution

    finalize_session_execution(current_session())
    return {}
