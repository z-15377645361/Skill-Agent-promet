"""SQLite persistence layer — shared by ``sessions`` and ``storage.registry``.

One DB file (``results/_sessions.db``), two tables (``sessions``, ``resources``).
Sharing a file means:

- Both modules participate in the same WAL log → consistent durability semantics.
- Tests can wipe everything by monkey-patching one path.
- A single startup ``init()`` call bootstraps the schema.

This module only owns connection plumbing + schema. Each table's queries and
migration helpers live in their respective modules (``sessions`` for sessions,
``storage.registry`` for resources).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from .storage import cleanup as results_mod

# Module-level so tests can monkeypatch ``_db.DB_FILE`` to a tmp path.
DB_FILE: Path = results_mod.RESULTS_DIR / "_sessions.db"


_SCHEMA = """
-- Sessions metadata + sdk_session_id mapping.
CREATE TABLE IF NOT EXISTS sessions (
    session_id     TEXT PRIMARY KEY,
    sdk_session_id TEXT,
    skill_name     TEXT,
    project_name   TEXT,
    model          TEXT,
    upstream_label TEXT,
    workspace_dir  TEXT,
    status         TEXT NOT NULL DEFAULT 'active',
    session_state  TEXT,
    turn_status    TEXT,
    turn_error     TEXT,
    turn_error_code INTEGER,
    last_message   TEXT,
    last_total_tokens TEXT,
    turn_seq       INTEGER NOT NULL DEFAULT 0,
    created_at     TEXT NOT NULL,
    last_active_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sessions_status_last_active
    ON sessions(status, last_active_at);

-- Resource registry: opaque resource_id → on-disk file path.
-- ``byte_size`` + ``content_hash`` (sha256) are used by downstream
-- consumers (e.g. datavibe-backend's capture loop) to skip re-downloading
-- unchanged files when a continued turn re-emits the same logical
-- deliverable. ``content_hash`` is NULL for pre-migration rows.
CREATE TABLE IF NOT EXISTS resources (
    resource_id  TEXT PRIMARY KEY,
    session_id   TEXT NOT NULL,
    role         TEXT NOT NULL,
    filename     TEXT NOT NULL,
    path         TEXT NOT NULL,
    media_type   TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    byte_size    INTEGER NOT NULL DEFAULT 0,
    content_hash TEXT
);
CREATE INDEX IF NOT EXISTS idx_resources_session ON resources(session_id);
"""


# ALTER statements applied after ``executescript`` so that DBs created
# before the schema bump pick up the new columns. SQLite's ``ALTER TABLE
# ADD COLUMN`` lacks an ``IF NOT EXISTS`` form, so we swallow the
# "duplicate column" error and rely on the explicit name match.
# Legacy ``async_*`` → canonical ``turn_*`` column renames (axis-2 正名,
# 2026-06-04). Applied before the ADD-COLUMN migrations below: an old DB
# carries ``async_status`` / ``async_error`` / ``async_resume_attempts``;
# rename them in place (data-preserving) so the ADDs that follow become
# no-op duplicates. Guarded by a column-existence check in ``_rename_legacy_
# columns`` (SQLite has no ``RENAME COLUMN IF EXISTS``). Why renamed: the
# lifecycle column is written by ALL call modes (sync / streaming / async),
# not async-only — the old name was a half-truth. See docs/05 §"状态模型".
_COLUMN_RENAMES: tuple[tuple[str, str], ...] = (
    ("async_status", "turn_status"),
    ("async_error", "turn_error"),
    ("async_resume_attempts", "turn_resume_attempts"),
)


_COLUMN_MIGRATIONS: tuple[str, ...] = (
    "ALTER TABLE resources ADD COLUMN byte_size INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE resources ADD COLUMN content_hash TEXT",
    # Turn lifecycle persisted on the session row so a poll after a restart
    # returns a definitive terminal state (not a None/ghost). NULL for a
    # session whose turn never wrote a lifecycle (legacy rows). These ADDs are
    # the fallback for ancient DBs that predate the column entirely; an old DB
    # with ``async_*`` gets there via ``_COLUMN_RENAMES`` above (ADD → dup → swallowed).
    "ALTER TABLE sessions ADD COLUMN turn_status TEXT",
    "ALTER TABLE sessions ADD COLUMN turn_error TEXT",
    "ALTER TABLE sessions ADD COLUMN turn_error_code INTEGER",
    "ALTER TABLE sessions ADD COLUMN upstream_label TEXT",
    # How many times this session's turn has been auto-resumed after a restart
    # interruption. Capped by ``ASYNC_RESUME_MAX_ATTEMPTS`` so a crash-loop
    # can't re-run (and re-bill) a job forever — see
    # ``runner.resume_orphaned_turns`` / ``sessions.reconcile_orphaned_turns``.
    "ALTER TABLE sessions ADD COLUMN turn_resume_attempts INTEGER NOT NULL DEFAULT 0",
    # Latest completed turn's clean message text + a monotonic per-session
    # turn counter. Persisting the message means a poll after restart / in-memory
    # eviction still returns it (was in-memory-only before). ``turn_seq`` is the
    # idempotency key consumers dedupe on (re-runs after a restart-resume don't
    # double-increment: an interrupted turn never commits a seq).
    "ALTER TABLE sessions ADD COLUMN last_message TEXT",
    "ALTER TABLE sessions ADD COLUMN last_total_tokens TEXT",
    "ALTER TABLE sessions ADD COLUMN turn_seq INTEGER NOT NULL DEFAULT 0",
)


def _rename_legacy_columns(conn: sqlite3.Connection) -> None:
    """Rename pre-2026-06-04 ``async_*`` session columns to ``turn_*`` in place.

    Only renames when the old column exists AND the new one doesn't, so it's
    idempotent across boots and a no-op on fresh DBs (which get ``turn_*``
    from ``_SCHEMA`` directly).
    """
    cols = {row[1] for row in conn.execute("PRAGMA table_info(sessions)")}
    for old, new in _COLUMN_RENAMES:
        if old in cols and new not in cols:
            conn.execute(f"ALTER TABLE sessions RENAME COLUMN {old} TO {new}")


def connect() -> sqlite3.Connection:
    """Open a fresh autocommit connection in WAL mode."""
    DB_FILE.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_FILE, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    # FULL (not NORMAL) so a committed turn-lifecycle / session-state write
    # survives not just an application crash but a power loss / OS kernel
    # crash too — the platform's contract is "restart doesn't lose data"
    # (docs/06 §8.5), and under NORMAL+WAL the last transactions before a
    # power cut can roll back. The fsync-per-commit cost is affordable here:
    # every write runs in a worker thread (``asyncio.to_thread``) off the
    # event loop, and is per-turn (not per-token), so it's never on a hot path.
    conn.execute("PRAGMA synchronous=FULL")
    return conn


def init() -> None:
    """Create both tables. Idempotent — safe to call repeatedly."""
    with connect() as conn:
        conn.executescript(_SCHEMA)
        # Rename legacy async_* → turn_* BEFORE the ADD-COLUMN migrations so
        # the renamed columns satisfy them (ADD → duplicate → swallowed).
        _rename_legacy_columns(conn)
        for stmt in _COLUMN_MIGRATIONS:
            try:
                conn.execute(stmt)
            except sqlite3.OperationalError as exc:
                # "duplicate column name" → column already exists from
                # a previous boot; any other OperationalError is genuine
                # and should surface.
                if "duplicate column name" not in str(exc).lower():
                    raise
