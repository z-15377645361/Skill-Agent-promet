"""SQLite connection helper + DB init.

``_connect`` opens a fresh connection per use and applies the PRAGMAs the
rest of this package relies on. There is no connection pool — see
``ARCHITECTURE.md`` §5.2 for the rationale.
"""

from __future__ import annotations

import contextlib
from pathlib import Path

import aiosqlite

from src.config import DATAVIBE_DB


@contextlib.asynccontextmanager
async def _connect():
    """Open a SQLite connection with the per-connection pragmas we rely on.

    - ``foreign_keys=ON``: SQLite ships with FK enforcement OFF; without
      this the ``ON DELETE CASCADE`` on messages / session_resources is
      silently ignored.
    - ``journal_mode=WAL``: lets readers and writers proceed without
      blocking each other — matters once SSE producers write
      ``session_state`` updates while sidebar GETs read.
    - ``synchronous=NORMAL``: WAL+NORMAL is the standard durability tier
      for non-financial data — committed writes survive process crashes,
      may lose the last few transactions in a power loss.
    - ``busy_timeout=5000``: turn rare write-lock contention into a
      transparent retry instead of an immediate ``SQLITE_BUSY``.

    ``journal_mode`` is persistent on the file but re-issuing it per
    connection is a cheap no-op and keeps the invariant local.
    """
    db = await aiosqlite.connect(DATAVIBE_DB)
    try:
        await db.execute("PRAGMA foreign_keys = ON")
        await db.execute("PRAGMA journal_mode = WAL")
        await db.execute("PRAGMA synchronous = NORMAL")
        await db.execute("PRAGMA busy_timeout = 5000")
        yield db
    finally:
        await db.close()


async def init_db() -> None:
    """Bring the SQLite DB up to the latest schema by running migrations.

    The migration runner records each applied version in
    ``schema_version`` so subsequent ALTER TABLE / data backfill steps
    run exactly once even when the DB already exists.
    """
    from src.migrations import apply_migrations

    Path(DATAVIBE_DB).parent.mkdir(parents=True, exist_ok=True)
    await apply_migrations(DATAVIBE_DB)
