"""Durable SQLite operations for platform sessions."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from typing import Any

from _logging import get_logger

from . import _db
from .storage import cleanup as results_mod

logger = get_logger(__name__)


def connect() -> sqlite3.Connection:
    """Thin wrapper retained for callers/tests that need raw DB access."""

    return _db.connect()


def migrate_legacy_session_map() -> None:
    """One-time import of the old ``_session_map.json`` into SQLite."""

    legacy = results_mod.RESULTS_DIR / "_session_map.json"
    if not legacy.exists():
        return
    try:
        data = json.loads(legacy.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("[migrate] cannot read legacy %s: %s", legacy, exc)
        return
    if not isinstance(data, dict):
        return
    now = datetime.now(UTC).isoformat()
    imported = 0
    with connect() as conn:
        for platform_session_id, sdk_session_id in data.items():
            if not isinstance(platform_session_id, str) or not isinstance(
                sdk_session_id, str
            ):
                continue
            cur = conn.execute(
                "INSERT OR IGNORE INTO sessions "
                "(session_id, sdk_session_id, status, created_at, last_active_at) "
                "VALUES (?, ?, 'active', ?, ?)",
                (platform_session_id, sdk_session_id, now, now),
            )
            imported += cur.rowcount or 0
    legacy.rename(legacy.with_suffix(".json.migrated"))
    logger.info("[migrate] imported %d sessions from legacy session map", imported)


def _parse_ts(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def row_to_meta(row: sqlite3.Row) -> dict:
    state = row["session_state"]
    last_total_tokens = row["last_total_tokens"]
    return {
        "session_id": row["session_id"],
        "sdk_session_id": row["sdk_session_id"],
        "skill_name": row["skill_name"],
        "project_name": row["project_name"],
        "model": row["model"],
        "upstream_label": row["upstream_label"],
        "workspace_dir": row["workspace_dir"],
        "status": row["status"],
        "session_state": json.loads(state) if state else None,
        "last_message": row["last_message"],
        "last_total_tokens": json.loads(last_total_tokens)
        if last_total_tokens
        else None,
        "turn_seq": row["turn_seq"],
        "created_at": _parse_ts(row["created_at"]),
        "last_active_at": _parse_ts(row["last_active_at"]),
    }


def _serialize_value(key: str, value: Any) -> Any:
    """Coerce one update field into a SQLite-compatible scalar."""

    if isinstance(value, datetime):
        return value.isoformat()
    if key == "session_state":
        return json.dumps(value, ensure_ascii=False) if value is not None else None
    return value


_ALLOWED_COLUMNS = {
    "sdk_session_id",
    "skill_name",
    "project_name",
    "model",
    "upstream_label",
    "workspace_dir",
    "status",
    "session_state",
    "created_at",
    "last_active_at",
}


def _filter_update_fields(updates: dict, *, log_tag: str) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    for key, value in updates.items():
        if key not in _ALLOWED_COLUMNS:
            logger.warning("[%s] dropping unknown column %r", log_tag, key)
            continue
        fields[key] = _serialize_value(key, value)
    return fields


def upsert(session_id: str, updates: dict) -> None:
    fields = _filter_update_fields(updates, log_tag="sessions-upsert")

    now = datetime.now(UTC).isoformat()
    with connect() as conn:
        cur = conn.execute("SELECT 1 FROM sessions WHERE session_id=?", (session_id,))
        existing = cur.fetchone() is not None
        if existing:
            if not fields:
                return
            assignments = ", ".join(f"{key}=?" for key in fields)
            params = (*fields.values(), session_id)
            conn.execute(
                f"UPDATE sessions SET {assignments} WHERE session_id=?",  # noqa: S608
                params,
            )
        else:
            row = {
                "session_id": session_id,
                "created_at": now,
                "last_active_at": now,
                "status": "active",
                **fields,
            }
            cols = ", ".join(row.keys())
            placeholders = ", ".join("?" for _ in row)
            conn.execute(
                f"INSERT INTO sessions ({cols}) VALUES ({placeholders})",  # noqa: S608
                tuple(row.values()),
            )


def update(session_id: str, updates: dict) -> bool:
    fields = _filter_update_fields(updates, log_tag="sessions-update")
    if not fields:
        return False
    with connect() as conn:
        cur = conn.execute("SELECT 1 FROM sessions WHERE session_id=?", (session_id,))
        if cur.fetchone() is None:
            return False
        assignments = ", ".join(f"{key}=?" for key in fields)
        params = (*fields.values(), session_id)
        conn.execute(
            f"UPDATE sessions SET {assignments} WHERE session_id=?",  # noqa: S608
            params,
        )
        return True


def bind_sdk_session(session_id: str, sdk_session_id: str) -> None:
    """Insert if missing, else update the platform -> SDK session mapping."""

    now = datetime.now(UTC).isoformat()
    with connect() as conn:
        conn.execute(
            "INSERT INTO sessions (session_id, sdk_session_id, status, created_at, last_active_at) "
            "VALUES (?, ?, 'active', ?, ?) "
            "ON CONFLICT(session_id) DO UPDATE SET sdk_session_id=excluded.sdk_session_id",
            (session_id, sdk_session_id, now, now),
        )


def delete(session_id: str) -> bool:
    with connect() as conn:
        cur = conn.execute("DELETE FROM sessions WHERE session_id=?", (session_id,))
        return (cur.rowcount or 0) > 0


def cleanup_expired(cutoff_iso: str) -> list[str]:
    """Delete TTL-expired completed sessions and return evicted IDs."""

    with connect() as conn:
        cur = conn.execute(
            "DELETE FROM sessions "
            "WHERE status = 'completed' AND last_active_at < ? "
            "RETURNING session_id",
            (cutoff_iso,),
        )
        return [row[0] for row in cur.fetchall()]


def get(session_id: str) -> dict | None:
    with connect() as conn:
        cur = conn.execute("SELECT * FROM sessions WHERE session_id=?", (session_id,))
        row = cur.fetchone()
    return row_to_meta(row) if row else None


def list_all() -> list[dict]:
    with connect() as conn:
        cur = conn.execute("SELECT * FROM sessions ORDER BY last_active_at DESC")
        rows = cur.fetchall()
    return [row_to_meta(row) for row in rows]


def get_sdk_session(session_id: str) -> str | None:
    with connect() as conn:
        cur = conn.execute(
            "SELECT sdk_session_id FROM sessions WHERE session_id=?",
            (session_id,),
        )
        row = cur.fetchone()
    return row["sdk_session_id"] if row else None


def select_async(session_id: str) -> sqlite3.Row | None:
    with connect() as conn:
        cur = conn.execute(
            "SELECT turn_status, turn_error, turn_error_code FROM sessions WHERE session_id=?",
            (session_id,),
        )
        return cur.fetchone()


def persist_async(
    session_id: str, status: str, error: str | None, error_code: int | None
) -> None:
    """Mirror the durable async lifecycle subset onto the session row."""

    with connect() as conn:
        conn.execute(
            "UPDATE sessions SET turn_status=?, turn_error=?, turn_error_code=? WHERE session_id=?",
            (status, error, error_code, session_id),
        )


def reconcile_orphaned_turns(
    max_resume_attempts: int,
    max_total: int,
) -> list[str]:
    with connect() as conn:
        resumable = [
            row["session_id"]
            for row in conn.execute(
                "SELECT session_id FROM sessions "
                "WHERE turn_status IN ('queued', 'running', 'interrupted_resumable') "
                "AND sdk_session_id IS NOT NULL AND sdk_session_id != '' "
                "AND COALESCE(turn_resume_attempts, 0) < ? "
                "ORDER BY last_active_at DESC",
                (max_resume_attempts,),
            ).fetchall()
        ]
        conn.execute(
            "UPDATE sessions SET turn_status='error', turn_error=? "
            "WHERE turn_status IN ('queued', 'running', 'interrupted_resumable') "
            "AND (sdk_session_id IS NULL OR sdk_session_id = '' "
            "     OR COALESCE(turn_resume_attempts, 0) >= ?)",
            ("interrupted_by_restart", max_resume_attempts),
        )
        if max_total > 0 and len(resumable) > max_total:
            overflow = resumable[max_total:]
            resumable = resumable[:max_total]
            conn.executemany(
                "UPDATE sessions SET turn_status='error', turn_error=? "
                "WHERE session_id = ?",
                [("interrupted_by_restart", sid) for sid in overflow],
            )
        return resumable


def mark_inflight_interrupted_resumable() -> int:
    with connect() as conn:
        cur = conn.execute(
            "UPDATE sessions SET turn_status='interrupted_resumable' "
            "WHERE turn_status IN ('queued', 'running')"
        )
        return cur.rowcount or 0


def bump_resume_attempt(session_id: str) -> None:
    with connect() as conn:
        conn.execute(
            "UPDATE sessions SET turn_resume_attempts = "
            "COALESCE(turn_resume_attempts, 0) + 1 WHERE session_id = ?",
            (session_id,),
        )


def record_turn_result(
    session_id: str,
    message: str,
    total_tokens: dict | None = None,
) -> int:
    total_tokens_json = json.dumps(total_tokens) if total_tokens is not None else None
    with connect() as conn:
        cur = conn.execute(
            "UPDATE sessions SET turn_seq = COALESCE(turn_seq, 0) + 1, "
            "last_message = ?, last_total_tokens = ? WHERE session_id = ? RETURNING turn_seq",
            (message, total_tokens_json, session_id),
        )
        row = cur.fetchone()
        return int(row[0]) if row else 0
