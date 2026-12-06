"""Tiny in-house schema migration runner.

Replaces the previous ``CREATE TABLE IF NOT EXISTS`` pattern that worked
on first install but offered no story for evolving the schema after rows
existed in prod. Each migration is a numbered SQL string; the runner
applies them in order and records progress in ``schema_version`` so the
same migration never runs twice.

Why not alembic? Datavibe's schema is small (2 tables today), the only
SQL dialect is SQLite, and we don't need autogeneration. A 50-line
runner here costs less than wiring alembic + its config + its env into
the project. Swap to alembic if migrations grow past ~20.

Adding a migration:

    MIGRATIONS.append(Migration(
        version=3,
        description="add foo column",
        sql='''
            ALTER TABLE sessions ADD COLUMN foo TEXT;
        ''',
    ))

Migrations MUST be idempotent at the SQLite level (they only run once,
but a partial failure mid-script can leave a half-applied state — wrap
multi-statement migrations in BEGIN/COMMIT if they need atomicity).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import aiosqlite

logger = logging.getLogger("datavibe.migrations")


@dataclass(frozen=True)
class Migration:
    version: int
    description: str
    sql: str


# History of every schema change ever applied. Keep in version order.
# NEVER edit a migration after it has shipped — append a new one instead.
#
# Pre-launch consolidation note: there are no production deploys yet, so
# what would have been v1 (column ``run_id``) → v2 (rename to
# ``platform_session_id``) is collapsed into a single v1 with the final
# column name. Once anyone runs this in prod, all subsequent edits MUST
# go in as new ``Migration`` entries — never touch v1 after that point.
MIGRATIONS: list[Migration] = [
    Migration(
        version=1,
        description="initial sessions + messages tables",
        sql="""
            CREATE TABLE IF NOT EXISTS sessions (
                id          TEXT PRIMARY KEY,
                user_id     INTEGER NOT NULL,
                title       TEXT NOT NULL,
                topic       TEXT NOT NULL,
                project_name TEXT NOT NULL DEFAULT 'datavibe',
                skill_name  TEXT NOT NULL DEFAULT 'datavibe',
                created_at  TEXT NOT NULL,
                updated_at  TEXT NOT NULL,
                done        INTEGER NOT NULL DEFAULT 0,
                platform_session_id TEXT,
                sdk_session_id TEXT,
                session_state_json TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_sessions_user
                ON sessions(user_id, updated_at DESC);

            CREATE TABLE IF NOT EXISTS messages (
                id          TEXT PRIMARY KEY,
                session_id  TEXT NOT NULL,
                role        TEXT NOT NULL,
                content     TEXT NOT NULL,
                timestamp   TEXT NOT NULL,
                FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id);
        """,
    ),
    # v2 was the historical ``run_id → platform_session_id`` rename; it has
    # been collapsed into v1 above per the pre-launch consolidation note,
    # but local DBs created against the pre-collapse codebase still have
    # ``schema_version=2`` recorded. So our next real migration starts at
    # v3 — picking v2 here would be a silent no-op on those local DBs.
    Migration(
        version=3,
        description="drop dead columns; messages composite index",
        sql="""
            -- Backfill is_final into session_state_json from the `done`
            -- column before dropping it, so the workflow-completion bit
            -- survives. _row_to_session now derives ConversationSession.done
            -- from session_state.is_final (single source of truth).
            UPDATE sessions
            SET session_state_json = json_set(
                COALESCE(session_state_json, '{}'),
                '$.is_final',
                json(CASE WHEN done = 1 THEN 'true' ELSE 'false' END)
            );

            ALTER TABLE sessions DROP COLUMN done;
            ALTER TABLE sessions DROP COLUMN sdk_session_id;

            -- Replace single-column index with a composite that also serves
            -- get_messages()'s ORDER BY timestamp ASC scan.
            DROP INDEX IF EXISTS idx_messages_session;
            CREATE INDEX IF NOT EXISTS idx_messages_session_ts
                ON messages(session_id, timestamp);
        """,
    ),
    Migration(
        version=4,
        description="add is_archived to sessions (Library bin persistence)",
        # Previously the frontend's 存档到 Library button only flipped a
        # boolean inside localStorage — cross-device + post-cache-clear it
        # silently vanished. Promote to a real column so the server is the
        # source of truth. Existing rows default to 0 (not archived); the
        # new PATCH /api/sessions/{id} endpoint flips it either way.
        sql="""
            ALTER TABLE sessions
                ADD COLUMN is_archived INTEGER NOT NULL DEFAULT 0;
        """,
    ),
    Migration(
        version=5,
        description="add user_quota table for lifetime report cap",
        # Per-user lifetime cap on completed reports. Deletion of a
        # session DOES NOT free quota — the count persists in a
        # dedicated table so a session-row DELETE can't clear it. Bumped
        # by the streamer when ``is_final`` first flips to true for a
        # session; checked at POST /api/sessions creation time.
        #
        # Backfill: any user whose existing sessions are already
        # ``is_final=true`` gets their cumulative count seeded so they
        # don't suddenly get extra quota when this migration ships.
        sql="""
            CREATE TABLE IF NOT EXISTS user_quota (
                user_id          INTEGER PRIMARY KEY,
                completed_count  INTEGER NOT NULL DEFAULT 0
            );

            INSERT INTO user_quota (user_id, completed_count)
            SELECT user_id, COUNT(*)
            FROM sessions
            WHERE json_extract(session_state_json, '$.is_final') = 1
            GROUP BY user_id;
        """,
    ),
    Migration(
        version=6,
        description="track cumulative token usage per session + per user",
        # Platform's [request-usage] event carries a grand_total tokens-used
        # figure per /chat round-trip; we accumulate it into two counters:
        # session-level (one row per workflow) and user-level (lifetime).
        # Both default to 0 for existing rows — backfilling from log files
        # is impossible (logs roll, totals were never persisted before this
        # migration), so historical sessions show 0 until a fresh turn
        # bumps them. Acceptable: the counter is for observability/quota,
        # not billing source-of-truth.
        sql="""
            ALTER TABLE sessions
                ADD COLUMN cumulative_tokens INTEGER NOT NULL DEFAULT 0;
            ALTER TABLE user_quota
                ADD COLUMN cumulative_tokens INTEGER NOT NULL DEFAULT 0;
        """,
    ),
    Migration(
        version=7,
        description="session_resources table for locally captured reports",
        # Pre-v7 the resource list / download for a session round-tripped
        # the platform on every read. That made archived sessions hostage
        # to platform availability and TTL — when the platform 5xx'd or
        # cleared old runs, the right-side report panel silently went
        # blank with no recovery path. This table stores the per-resource
        # metadata captured at SSE-done time; the actual bytes live on
        # disk under DATAVIBE_RESULTS_DIR. ON DELETE CASCADE on sessions
        # keeps row lifetime aligned with the parent session (the on-disk
        # directory is removed by the API layer alongside the row).
        sql="""
            CREATE TABLE IF NOT EXISTS session_resources (
                session_id     TEXT NOT NULL,
                resource_id    TEXT NOT NULL,
                role           TEXT NOT NULL DEFAULT '',
                original_name  TEXT NOT NULL,
                media_type     TEXT NOT NULL,
                byte_size      INTEGER NOT NULL DEFAULT 0,
                captured_at    TEXT NOT NULL,
                PRIMARY KEY (session_id, resource_id),
                FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_session_resources_session
                ON session_resources(session_id, captured_at);
        """,
    ),
    Migration(
        version=8,
        description="share_links table for short URL sharing",
        sql="""
            CREATE TABLE IF NOT EXISTS share_links (
                hash           TEXT PRIMARY KEY,
                original_uri   TEXT NOT NULL,
                owner_id       INTEGER NOT NULL,
                allowed_user_id INTEGER,
                created_at     TEXT NOT NULL,
                expires_at     TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_share_links_owner
                ON share_links(owner_id);
        """,
    ),
    Migration(
        version=9,
        description="add user_confirmed_done column to sessions",
        sql="""
            ALTER TABLE sessions ADD COLUMN user_confirmed_done INTEGER NOT NULL DEFAULT 0;
        """,
    ),
    Migration(
        version=10,
        description="add content_hash column to session_resources for change-detection capture",
        # Pre-v10 ``capture_resources`` deduped by ``resource_id`` alone,
        # assuming that id was a content identity. Platform actually
        # derives resource_id from ``hash(session_id + filename)`` —
        # constant across re-generations of the same logical artifact —
        # so a continued turn that re-emitted ``final_report.md`` would
        # be silently skipped on the backend side, stranding users on
        # the stale copy. v10 adds ``content_hash`` so capture can
        # compare against the platform's hash and only re-download when
        # the content actually changed. NULL = "captured before v10";
        # capture treats NULL as "unknown, re-download once" so existing
        # rows self-heal on the next workflow_done.
        sql="""
            ALTER TABLE session_resources ADD COLUMN content_hash TEXT;
        """,
    ),
    Migration(
        version=11,
        description="users table — record SSO login identity + audit",
        # One row per SSO user_id, upserted on every successful login via
        # the SDK's ``on_login`` hook (see src/auth.py). Stores the identity
        # the introspected token carries (tenant_id, scopes) plus login
        # audit (first/last login, count, last ip/ua). first_login is
        # derived from login_count==1 on the upsert's RETURNING, so no
        # separate "is new user" flag / read-before-write is needed.
        sql="""
            CREATE TABLE IF NOT EXISTS users (
                user_id         INTEGER PRIMARY KEY,
                tenant_id       INTEGER,
                scopes          TEXT,
                first_login_at  TEXT NOT NULL,
                last_login_at   TEXT NOT NULL,
                login_count     INTEGER NOT NULL DEFAULT 0,
                last_ip         TEXT,
                last_user_agent TEXT
            );
        """,
    ),
    Migration(
        version=12,
        description="per-user quota overrides on user_quota (NULL = global default)",
        # Optional per-user caps that override the global env defaults
        # (CREDITS_PER_USER × TOKENS_PER_CREDIT and DATAVIBE_REPORTS_PER_USER).
        # NULL = "no override, use the global default" — so existing rows and
        # every user who never gets a bump keep the default behaviour. Set
        # manually via SQL to grant an account a bigger pool, e.g.:
        #   UPDATE user_quota SET credit_limit_tokens = 50000000 WHERE user_id = 1001;
        #   INSERT INTO user_quota (user_id, reports_limit) VALUES (1001, 50)
        #     ON CONFLICT(user_id) DO UPDATE SET reports_limit = 50;
        # Read-time resolution (override-if-positive else global) lives in
        # src/credit.py and src/api/sessions.py — same fail-soft posture as
        # the global knobs.
        sql="""
            ALTER TABLE user_quota ADD COLUMN credit_limit_tokens INTEGER;
            ALTER TABLE user_quota ADD COLUMN reports_limit INTEGER;
        """,
    ),
    Migration(
        version=13,
        description="messages.turn_seq + unique(session_id, turn_seq) — restart-resume dedupe backstop",
        # Platform restart-recovery is at-least-once (platform docs §8.5): the
        # same auto-resumed turn can be polled to terminal by more than one
        # trigger (producer stream-break except / startup reconcile / /stream
        # lazy-heal) and — if datavibe ever runs multi-worker — by more than one
        # process. Each path calls add_message, so without a DB guard those
        # produce duplicate assistant rows with distinct uuids, which the
        # frontend's id-dedupe can't collapse → the user sees the same answer
        # twice. ``turn_seq`` is the platform's per-session monotonic key (one
        # per completed turn), surfaced by ``poll_run``; a UNIQUE(session_id,
        # turn_seq) lets the recovery write use INSERT ... ON CONFLICT DO NOTHING
        # and become idempotent. Column is nullable on purpose: live (SSE done,
        # no turn_seq in the frame) and user messages stay NULL, and SQLite
        # treats NULLs as distinct, so they never collide — their behaviour is
        # unchanged, only the recovery path is hardened.
        sql="""
            ALTER TABLE messages ADD COLUMN turn_seq INTEGER;
            CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_session_turn_seq
                ON messages(session_id, turn_seq);
        """,
    ),
]


async def _ensure_version_table(db: aiosqlite.Connection) -> None:
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_version (
            version     INTEGER PRIMARY KEY,
            description TEXT NOT NULL,
            applied_at  TEXT NOT NULL
        )
        """
    )


async def _current_version(db: aiosqlite.Connection) -> int:
    async with db.execute("SELECT MAX(version) FROM schema_version") as cur:
        row = await cur.fetchone()
    return int(row[0]) if row and row[0] is not None else 0


async def apply_migrations(db_path: str) -> None:
    """Bring the SQLite DB at ``db_path`` up to the latest schema.

    Idempotent + concurrency-safe:

    - If the DB is already at the latest version, the call is a cheap
      no-op (one SELECT).
    - Two workers booting simultaneously can both reach the apply loop
      with ``current == 0``. Both will run ``executescript`` (the DDL is
      ``IF NOT EXISTS`` so that's idempotent), and both will try to
      INSERT into ``schema_version``. The PRIMARY KEY constraint makes
      one of those INSERTs fail with ``IntegrityError`` — we treat that
      as "another worker beat us to it" and re-read the version instead
      of crashing the boot.
    """
    import sqlite3
    from datetime import datetime, timedelta, timezone

    async with aiosqlite.connect(db_path) as db:
        await db.execute("PRAGMA foreign_keys = ON")
        await _ensure_version_table(db)
        current = await _current_version(db)

        pending = [m for m in MIGRATIONS if m.version > current]
        if not pending:
            logger.info("schema up to date version=%d", current)
            return

        for m in sorted(pending, key=lambda x: x.version):
            logger.info(
                "migration applying version=%d description=%r",
                m.version,
                m.description,
            )
            await db.executescript(m.sql)
            try:
                await db.execute(
                    "INSERT INTO schema_version (version, description, applied_at) VALUES (?, ?, ?)",
                    (
                        m.version,
                        m.description,
                        datetime.now(timezone(timedelta(hours=8))).isoformat(),
                    ),
                )
                await db.commit()
            except sqlite3.IntegrityError:
                # Another worker recorded this same version first. Re-read
                # to confirm + skip the rest of the loop body for this
                # version. The DDL we just ran was idempotent so no harm
                # done.
                await db.rollback()
                already = await _current_version(db)
                logger.info(
                    "migration race version=%d skipped=true current=%d",
                    m.version,
                    already,
                )
                continue

        latest = await _current_version(db)
        logger.info("schema migrated version=%d", latest)
