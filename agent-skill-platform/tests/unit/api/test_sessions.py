"""Session metadata store (SQLite-backed), sdk mapping, async status, cleanup."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

import _load_metrics
from api import sessions as sessions_mod

# ---------------------------------------------------------------------------
# Metadata API
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_upsert_creates_then_merges():
    sid = sessions_mod.new_session_id()
    await sessions_mod.upsert(sid, {"skill_name": "demo"})
    snapshot = sessions_mod.get(sid)
    assert snapshot is not None
    assert snapshot["skill_name"] == "demo"
    assert snapshot["created_at"] is not None

    await sessions_mod.upsert(sid, {"status": "completed"})
    merged = sessions_mod.get(sid)
    assert merged is not None
    assert merged["skill_name"] == "demo"
    assert merged["status"] == "completed"


@pytest.mark.asyncio
async def test_update_only_when_session_exists():
    sid = sessions_mod.new_session_id()
    updated = await sessions_mod.update(sid, {"skill_name": "ghost"})
    assert updated is False
    await sessions_mod.upsert(sid, {"skill_name": "demo"})
    updated = await sessions_mod.update(sid, {"status": "completed"})
    assert updated is True


@pytest.mark.asyncio
async def test_close_removes_state():
    sid = sessions_mod.new_session_id()
    await sessions_mod.upsert(sid, {"skill_name": "demo"})
    await sessions_mod.bind_sdk_session(sid, "sdk-xyz")
    assert sessions_mod.get_sdk_session(sid) == "sdk-xyz"

    closed = await sessions_mod.close(sid)
    assert closed is True
    assert sessions_mod.get(sid) is None
    assert sessions_mod.get_sdk_session(sid) is None
    # Closing a missing session returns False.
    closed = await sessions_mod.close(sid)
    assert closed is False


def test_new_session_id_is_16_hex():
    sid = sessions_mod.new_session_id()
    assert len(sid) == 16
    int(sid, 16)  # parse must succeed


@pytest.mark.asyncio
async def test_session_state_round_trips_through_db():
    """JSON-encoded session_state must come back identical."""
    sid = sessions_mod.new_session_id()
    state = {"stage_id": "s1", "status": "in_progress", "blocking_reason": None}
    await sessions_mod.upsert(sid, {"skill_name": "demo", "session_state": state})
    snapshot = sessions_mod.get(sid)
    assert snapshot is not None
    assert snapshot["session_state"] == state


@pytest.mark.asyncio
async def test_list_all_orders_by_last_active_desc():
    older = sessions_mod.new_session_id()
    newer = sessions_mod.new_session_id()
    base = datetime.now(UTC)
    await sessions_mod.upsert(
        older, {"skill_name": "old", "last_active_at": base - timedelta(minutes=5)}
    )
    await sessions_mod.upsert(newer, {"skill_name": "new", "last_active_at": base})

    listed = sessions_mod.list_all()
    assert [r["session_id"] for r in listed][:2] == [newer, older]


# ---------------------------------------------------------------------------
# Async status registry (in-memory by design)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_set_turn_status_round_trip():
    sid = sessions_mod.new_session_id()
    await sessions_mod.set_turn_status(sid, sessions_mod.TurnStatus.QUEUED)
    snapshot = sessions_mod.get_turn_status(sid)
    assert snapshot is not None
    assert snapshot["status"] == "queued"
    assert snapshot["error"] is None


@pytest.mark.asyncio
async def test_set_turn_status_records_result_and_error():
    sid = sessions_mod.new_session_id()
    await sessions_mod.set_turn_status(
        sid,
        sessions_mod.TurnStatus.DONE,
        result={"ok": True},
    )
    assert sessions_mod.get_turn_status(sid)["result"] == {"ok": True}  # type: ignore[index]

    await sessions_mod.set_turn_status(
        sid,
        sessions_mod.TurnStatus.ERROR,
        error="boom",
    )
    assert sessions_mod.get_turn_status(sid)["error"] == "boom"  # type: ignore[index]


@pytest.mark.asyncio
async def test_cancel_marks_status_and_returns_true():
    sid = sessions_mod.new_session_id()

    async def _idle():
        await asyncio.sleep(60)

    task = asyncio.create_task(_idle())
    await sessions_mod.register_task(sid, task)
    cancelled = await sessions_mod.cancel(sid)
    assert cancelled is True
    snapshot = sessions_mod.get_turn_status(sid)
    assert snapshot is not None
    assert snapshot["status"] == "cancelled"
    await asyncio.sleep(0)
    with pytest.raises(asyncio.CancelledError):
        task.result()


@pytest.mark.asyncio
async def test_cancel_returns_false_for_unknown_session():
    cancelled = await sessions_mod.cancel("missing-id")
    assert cancelled is False


# ---------------------------------------------------------------------------
# TTL cleanup
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cleanup_evicts_old_completed_sessions(monkeypatch):
    monkeypatch.setattr(sessions_mod, "SESSION_TTL_HOURS", 1)

    sid = sessions_mod.new_session_id()
    old = datetime.now(UTC) - timedelta(hours=2)
    await sessions_mod.upsert(
        sid,
        {
            "skill_name": "demo",
            "status": "completed",
            "last_active_at": old,
            "created_at": old,
        },
    )

    evicted = await sessions_mod.cleanup_expired()
    assert evicted == 1
    assert sessions_mod.get(sid) is None


@pytest.mark.asyncio
async def test_cleanup_keeps_active_sessions(monkeypatch):
    monkeypatch.setattr(sessions_mod, "SESSION_TTL_HOURS", 1)

    sid = sessions_mod.new_session_id()
    old = datetime.now(UTC) - timedelta(hours=2)
    await sessions_mod.upsert(
        sid,
        {
            "skill_name": "demo",
            "status": "active",
            "last_active_at": old,
        },
    )
    cleaned = await sessions_mod.cleanup_expired()
    assert cleaned == 0
    assert sessions_mod.get(sid) is not None


@pytest.mark.asyncio
async def test_cleanup_evicts_in_memory_turn_status_in_lockstep_with_sqlite(
    monkeypatch,
):
    """When the SQLite row is TTL-evicted, the matching ``_turn_status``
    entry must be dropped in the same sweep — otherwise the result dict
    outlives its persisted row and leaks memory."""
    monkeypatch.setattr(sessions_mod, "SESSION_TTL_HOURS", 1)

    sid = sessions_mod.new_session_id()
    old = datetime.now(UTC) - timedelta(hours=2)
    await sessions_mod.upsert(
        sid,
        {
            "skill_name": "demo",
            "status": "completed",
            "last_active_at": old,
            "created_at": old,
        },
    )
    # Seed an in-memory async-status entry as if a finished async turn left
    # its full result dict sitting in RAM.
    sessions_mod._turn_status[sid] = {
        "status": sessions_mod.TurnStatus.DONE.value,
        "result": {"message": "done", "resources": []},
        "error": None,
        "updated_at": datetime.now(UTC).isoformat(),
    }

    cleaned = await sessions_mod.cleanup_expired()
    assert cleaned == 1
    assert sessions_mod.get(sid) is None
    assert sid not in sessions_mod._turn_status


@pytest.mark.asyncio
async def test_cleanup_drops_stale_turn_status_even_when_session_active(
    monkeypatch,
):
    """A live session may carry an old async result from a prior turn.
    The independent in-memory TTL sweep should drop it without touching the
    SQLite row."""
    monkeypatch.setattr(sessions_mod, "ASYNC_RESULT_TTL_HOURS", 1)

    sid = sessions_mod.new_session_id()
    # Active session row (no TTL trigger).
    await sessions_mod.upsert(
        sid,
        {
            "skill_name": "demo",
            "status": "active",
            "last_active_at": datetime.now(UTC),
        },
    )
    # Stale in-memory async result (updated_at 2h ago).
    stale_ts = (datetime.now(UTC) - timedelta(hours=2)).isoformat()
    sessions_mod._turn_status[sid] = {
        "status": sessions_mod.TurnStatus.DONE.value,
        "result": {"message": "old"},
        "error": None,
        "updated_at": stale_ts,
    }

    evicted = await sessions_mod.cleanup_expired()
    assert evicted == 0, "SQLite row was active — must not be deleted"
    assert sessions_mod.get(sid) is not None
    assert sid not in sessions_mod._turn_status


@pytest.mark.asyncio
async def test_cleanup_keeps_fresh_turn_status(monkeypatch):
    """A recently-updated async entry must survive the sweep."""
    monkeypatch.setattr(sessions_mod, "ASYNC_RESULT_TTL_HOURS", 1)

    sid = sessions_mod.new_session_id()
    await sessions_mod.upsert(
        sid,
        {
            "skill_name": "demo",
            "status": "active",
            "last_active_at": datetime.now(UTC),
        },
    )
    sessions_mod._turn_status[sid] = {
        "status": sessions_mod.TurnStatus.DONE.value,
        "result": {"message": "fresh"},
        "error": None,
        "updated_at": datetime.now(UTC).isoformat(),
    }

    await sessions_mod.cleanup_expired()
    assert sid in sessions_mod._turn_status


@pytest.mark.asyncio
async def test_cleanup_keeps_running_turn_status_even_when_timestamp_stale(
    monkeypatch,
):
    """RUNNING tasks must NEVER be swept, even when their updated_at is
    older than the TTL.

    Long-running turns (e.g. pptx generation, request_timeout_seconds=3600)
    legitimately keep one ``_turn_status`` entry in RUNNING state with
    a stale updated_at — the only writes between QUEUED→RUNNING and
    RUNNING→DONE are nothing. Sweeping it would orphan the matching
    ``_tasks`` cancel handle while the task keeps running.
    """
    monkeypatch.setattr(sessions_mod, "ASYNC_RESULT_TTL_HOURS", 1)

    sid = sessions_mod.new_session_id()
    await sessions_mod.upsert(
        sid,
        {
            "skill_name": "demo",
            "status": "active",
            "last_active_at": datetime.now(UTC),
        },
    )
    # RUNNING + 2h-old timestamp — a long-running turn pattern.
    stale_ts = (datetime.now(UTC) - timedelta(hours=2)).isoformat()
    sessions_mod._turn_status[sid] = {
        "status": sessions_mod.TurnStatus.RUNNING.value,
        "result": None,
        "error": None,
        "updated_at": stale_ts,
    }

    await sessions_mod.cleanup_expired()
    assert sid in sessions_mod._turn_status, "RUNNING entry must not be swept"


@pytest.mark.asyncio
async def test_cleanup_drops_tasks_alongside_turn_status_for_evicted_sessions(
    monkeypatch,
):
    """``_tasks`` is paired with ``_turn_status``: a TTL-evicted SQLite
    row must drop both in-memory entries in lockstep."""
    monkeypatch.setattr(sessions_mod, "SESSION_TTL_HOURS", 1)

    sid = sessions_mod.new_session_id()
    old = datetime.now(UTC) - timedelta(hours=2)
    await sessions_mod.upsert(
        sid,
        {
            "skill_name": "demo",
            "status": "completed",
            "last_active_at": old,
            "created_at": old,
        },
    )

    # A completed task that nobody close()'d. ``asyncio.create_task`` needs
    # a coroutine; an already-finished one works fine for testing dict
    # cleanup since we only care about the pop, not the task's state.
    async def _done():
        return None

    task = asyncio.create_task(_done())
    task_result = await task  # ensure done() before the sweep
    assert task_result is None
    sessions_mod._tasks[sid] = task
    sessions_mod._turn_status[sid] = {
        "status": sessions_mod.TurnStatus.DONE.value,
        "result": {"message": "done"},
        "error": None,
        "updated_at": datetime.now(UTC).isoformat(),
    }

    cleaned = await sessions_mod.cleanup_expired()
    assert cleaned == 1
    assert sid not in sessions_mod._turn_status
    assert sid not in sessions_mod._tasks


@pytest.mark.asyncio
async def test_cleanup_drops_tasks_alongside_stale_turn_status(monkeypatch):
    """Stale-sweep path must drop the matching ``_tasks`` entry too,
    not just ``_turn_status``."""
    monkeypatch.setattr(sessions_mod, "ASYNC_RESULT_TTL_HOURS", 1)

    sid = sessions_mod.new_session_id()
    await sessions_mod.upsert(
        sid,
        {
            "skill_name": "demo",
            "status": "active",
            "last_active_at": datetime.now(UTC),
        },
    )

    async def _done():
        return None

    task = asyncio.create_task(_done())
    task_result = await task
    assert task_result is None
    sessions_mod._tasks[sid] = task

    stale_ts = (datetime.now(UTC) - timedelta(hours=2)).isoformat()
    sessions_mod._turn_status[sid] = {
        "status": sessions_mod.TurnStatus.DONE.value,
        "result": {"message": "old"},
        "error": None,
        "updated_at": stale_ts,
    }

    await sessions_mod.cleanup_expired()
    assert sid not in sessions_mod._turn_status
    assert sid not in sessions_mod._tasks


@pytest.fixture
def reset_session_skill():
    """Snapshot + restore the module-level skill binding dict so leaks /
    cross-test contamination don't accumulate."""
    snapshot = dict(_load_metrics._session_skill)
    _load_metrics._session_skill.clear()
    yield
    _load_metrics._session_skill.clear()
    _load_metrics._session_skill.update(snapshot)


@pytest.mark.asyncio
async def test_close_unbinds_session_skill(reset_session_skill):
    """``sessions.close`` must drop the ``_load_metrics._session_skill``
    row that ``bind_session`` set at request entry. Without this, sessions
    that close without entering the pool (pool eviction is the only other
    unbind site) leak the binding until process exit."""
    sid = sessions_mod.new_session_id()
    await sessions_mod.upsert(sid, {"skill_name": "demo"})
    _load_metrics.bind_session(sid, "demo")
    assert sid in _load_metrics._session_skill

    closed = await sessions_mod.close(sid)
    assert closed is True
    assert sid not in _load_metrics._session_skill


@pytest.mark.asyncio
async def test_cleanup_unbinds_session_skill_for_evicted_sessions(
    monkeypatch,
    reset_session_skill,
):
    """SQLite TTL eviction path must unbind ``_session_skill`` alongside
    the existing ``_turn_status`` / ``_tasks`` pop."""
    monkeypatch.setattr(sessions_mod, "SESSION_TTL_HOURS", 1)

    sid = sessions_mod.new_session_id()
    old = datetime.now(UTC) - timedelta(hours=2)
    await sessions_mod.upsert(
        sid,
        {
            "skill_name": "demo",
            "status": "completed",
            "last_active_at": old,
            "created_at": old,
        },
    )
    _load_metrics.bind_session(sid, "demo")

    cleaned = await sessions_mod.cleanup_expired()
    assert cleaned == 1
    assert sid not in _load_metrics._session_skill


@pytest.mark.asyncio
async def test_cleanup_unbinds_session_skill_for_stale_async_entries(
    monkeypatch,
    reset_session_skill,
):
    """Stale-async sweep path must also unbind ``_session_skill`` — the
    session row may still be live, but the binding ages out with the
    paired in-memory state."""
    monkeypatch.setattr(sessions_mod, "ASYNC_RESULT_TTL_HOURS", 1)

    sid = sessions_mod.new_session_id()
    await sessions_mod.upsert(
        sid,
        {
            "skill_name": "demo",
            "status": "active",
            "last_active_at": datetime.now(UTC),
        },
    )
    _load_metrics.bind_session(sid, "demo")
    stale_ts = (datetime.now(UTC) - timedelta(hours=2)).isoformat()
    sessions_mod._turn_status[sid] = {
        "status": sessions_mod.TurnStatus.DONE.value,
        "result": {"message": "old"},
        "error": None,
        "updated_at": stale_ts,
    }

    await sessions_mod.cleanup_expired()
    assert sid not in _load_metrics._session_skill


# ---------------------------------------------------------------------------
# Persistence — survives module reload (simulates uvicorn restart)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_metadata_persists_across_simulated_restart(monkeypatch, tmp_path):
    """TD-008 regression: re-init against the same DB file, metadata must reload."""
    db_path = tmp_path / "persist.db"
    from api import _db

    monkeypatch.setattr(_db, "DB_FILE", db_path)
    sessions_mod.init()

    sid = sessions_mod.new_session_id()
    await sessions_mod.upsert(
        sid,
        {
            "skill_name": "demo",
            "project_name": "datavibe",
            "model": "claude-sonnet-4-6",
            "workspace_dir": "/tmp/ws",
        },
    )
    await sessions_mod.bind_sdk_session(sid, "sdk-restart-test")

    # Simulate restart: re-init the DB module against the same file. (No
    # process restart needed — re-running ``init`` is idempotent and the
    # subsequent reads go through the same SQLite file.)
    sessions_mod._turn_status.clear()
    sessions_mod._tasks.clear()
    sessions_mod.init()

    survived = sessions_mod.get(sid)
    assert survived is not None
    assert survived["skill_name"] == "demo"
    assert survived["project_name"] == "datavibe"
    assert survived["model"] == "claude-sonnet-4-6"
    assert survived["workspace_dir"] == "/tmp/ws"
    assert sessions_mod.get_sdk_session(sid) == "sdk-restart-test"


@pytest.mark.asyncio
async def test_legacy_async_columns_renamed_to_turn_preserving_data(
    monkeypatch, tmp_path
):
    """不丢数据 regression (2026-06-04 axis-2 正名): an old DB carrying
    ``async_status`` / ``async_error`` / ``async_resume_attempts`` is renamed
    in place to ``turn_*`` on init, with row data preserved."""
    import sqlite3

    from api import _db

    db_path = tmp_path / "legacy.db"
    now = datetime.now(UTC).isoformat()
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE sessions (
            session_id TEXT PRIMARY KEY, sdk_session_id TEXT, skill_name TEXT,
            project_name TEXT, model TEXT, upstream_label TEXT, workspace_dir TEXT,
            status TEXT NOT NULL DEFAULT 'active', session_state TEXT,
            async_status TEXT, async_error TEXT,
            created_at TEXT NOT NULL, last_active_at TEXT NOT NULL,
            async_resume_attempts INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE resources (
            resource_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, role TEXT NOT NULL,
            filename TEXT NOT NULL, path TEXT NOT NULL, media_type TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        """
    )
    conn.execute(
        "INSERT INTO sessions (session_id, sdk_session_id, status, "
        "async_status, async_error, async_resume_attempts, created_at, last_active_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        ("old1", "sdk-old", "active", "running", "boom", 2, now, now),
    )
    conn.commit()
    conn.close()

    monkeypatch.setattr(_db, "DB_FILE", db_path)
    sessions_mod.init()  # runs _rename_legacy_columns + ADD migrations

    with _db.connect() as c:
        cols = {row[1] for row in c.execute("PRAGMA table_info(sessions)")}
    assert {"turn_status", "turn_error", "turn_resume_attempts"} <= cols
    assert not ({"async_status", "async_error", "async_resume_attempts"} & cols)

    # Row data survives the in-place rename.
    turn = sessions_mod.get_turn_status("old1")
    assert turn is not None and turn["status"] == "running" and turn["error"] == "boom"
    assert sessions_mod.get_sdk_session("old1") == "sdk-old"


@pytest.mark.asyncio
async def test_legacy_session_map_migrated_to_sqlite(monkeypatch, tmp_path):
    """TD-008/TD-018: existing _session_map.json is imported once and renamed."""
    import json

    from api.storage import cleanup as results_mod

    monkeypatch.setattr(results_mod, "RESULTS_DIR", tmp_path)
    legacy = tmp_path / "_session_map.json"
    legacy.write_text(
        json.dumps({"abcd1234": "sdk-legacy-1", "ef567890": "sdk-legacy-2"})
    )

    from api import _db

    monkeypatch.setattr(_db, "DB_FILE", tmp_path / "_sessions.db")
    sessions_mod.init()

    assert sessions_mod.get_sdk_session("abcd1234") == "sdk-legacy-1"
    assert sessions_mod.get_sdk_session("ef567890") == "sdk-legacy-2"
    # Legacy file is renamed so we don't re-import on next startup.
    assert not legacy.exists()
    assert (tmp_path / "_session_map.json.migrated").exists()


@pytest.mark.asyncio
async def test_bind_sdk_session_creates_row_when_absent():
    """The mapping endpoint should still work for sessions that were never upserted."""
    sid = sessions_mod.new_session_id()
    await sessions_mod.bind_sdk_session(sid, "sdk-fresh")
    assert sessions_mod.get_sdk_session(sid) == "sdk-fresh"
    # Inserted row should have default status.
    meta = sessions_mod.get(sid)
    assert meta is not None
    assert meta["status"] == "active"


# ---------------------------------------------------------------------------
# Async task lifecycle: SQLite persistence + restart reconciliation
# (each test uses an isolated DB file — reconcile is a global UPDATE)
# ---------------------------------------------------------------------------


def _isolate_db(monkeypatch, tmp_path):
    from api import _db

    monkeypatch.setattr(_db, "DB_FILE", tmp_path / "async.db")
    sessions_mod.init()


@pytest.mark.asyncio
async def test_turn_status_persists_across_restart(monkeypatch, tmp_path):
    _isolate_db(monkeypatch, tmp_path)
    sid = sessions_mod.new_session_id()
    await sessions_mod.upsert(
        sid, {"skill_name": "pptx-generator", "project_name": "pptx"}
    )
    await sessions_mod.set_turn_status(sid, sessions_mod.TurnStatus.DONE)

    # Simulate restart: in-memory snapshot gone.
    sessions_mod._turn_status.clear()
    sessions_mod._tasks.clear()

    st = sessions_mod.get_turn_status(sid)
    assert st is not None
    assert st["status"] == "done"
    # Rich result dict isn't persisted; callers fetch deliverables via /resources.
    assert st["result"] is None


@pytest.mark.asyncio
async def test_turn_error_persists_across_restart(monkeypatch, tmp_path):
    _isolate_db(monkeypatch, tmp_path)
    sid = sessions_mod.new_session_id()
    await sessions_mod.upsert(sid, {"skill_name": "x", "project_name": "pptx"})
    await sessions_mod.set_turn_status(sid, sessions_mod.TurnStatus.ERROR, error="boom")

    sessions_mod._turn_status.clear()

    st = sessions_mod.get_turn_status(sid)
    assert st is not None
    assert st["status"] == "error"
    assert st["error"] == "boom"


@pytest.mark.asyncio
async def test_in_memory_full_result_wins_over_sqlite(monkeypatch, tmp_path):
    _isolate_db(monkeypatch, tmp_path)
    sid = sessions_mod.new_session_id()
    await sessions_mod.upsert(sid, {"skill_name": "x", "project_name": "pptx"})
    await sessions_mod.set_turn_status(
        sid,
        sessions_mod.TurnStatus.DONE,
        result={"resources": [1, 2]},
    )
    # Live entry carries the full result dict (not just the persisted subset).
    st = sessions_mod.get_turn_status(sid)
    assert st is not None
    assert st["result"] == {"resources": [1, 2]}


@pytest.mark.asyncio
async def test_reconcile_orphaned_no_sdk_session_is_errored(monkeypatch, tmp_path):
    """An orphan that never bound an sdk_session_id can't be resumed → error."""
    _isolate_db(monkeypatch, tmp_path)
    running = sessions_mod.new_session_id()
    done = sessions_mod.new_session_id()
    await sessions_mod.upsert(running, {"skill_name": "x", "project_name": "pptx"})
    await sessions_mod.set_turn_status(running, sessions_mod.TurnStatus.RUNNING)
    await sessions_mod.upsert(done, {"skill_name": "x", "project_name": "pptx"})
    await sessions_mod.set_turn_status(done, sessions_mod.TurnStatus.DONE)

    # Restart: in-memory gone, then reconcile orphans.
    sessions_mod._turn_status.clear()
    sessions_mod._tasks.clear()
    resumable = await sessions_mod.reconcile_orphaned_turns(3)
    assert resumable == []  # no sdk_session_id → nothing to resume

    st_running = sessions_mod.get_turn_status(running)
    assert st_running is not None
    assert st_running["status"] == "error"
    assert st_running["error"] == "interrupted_by_restart"
    # A terminal status is left untouched.
    st_done = sessions_mod.get_turn_status(done)
    assert st_done is not None
    assert st_done["status"] == "done"


@pytest.mark.asyncio
async def test_reconcile_orphaned_with_sdk_session_is_resumable(monkeypatch, tmp_path):
    """An orphan with a bound sdk_session_id is returned resumable, NOT errored."""
    _isolate_db(monkeypatch, tmp_path)
    sid = sessions_mod.new_session_id()
    await sessions_mod.upsert(sid, {"skill_name": "x", "project_name": "pptx"})
    await sessions_mod.bind_sdk_session(sid, "sdk-abc")
    await sessions_mod.set_turn_status(sid, sessions_mod.TurnStatus.RUNNING)

    sessions_mod._turn_status.clear()
    sessions_mod._tasks.clear()
    resumable = await sessions_mod.reconcile_orphaned_turns(3)
    assert resumable == [sid]
    # Left running (about to be re-enqueued by runner.resume_orphaned_turns).
    st = sessions_mod.get_turn_status(sid)
    assert st is not None
    assert st["status"] == "running"


@pytest.mark.asyncio
async def test_reconcile_max_total_caps_resume_and_errors_overflow(
    monkeypatch, tmp_path
):
    """A per-boot ceiling keeps the most-recently-active N resumable and
    terminally-errors the overflow (most-stale first) so a poll resolves."""
    _isolate_db(monkeypatch, tmp_path)
    # Three resumable orphans, made distinguishable by last_active_at order.
    sids = []
    base = datetime.now(UTC)
    for i in range(3):
        sid = sessions_mod.new_session_id()
        await sessions_mod.upsert(
            sid,
            {
                "skill_name": "x",
                "project_name": "pptx",
                # Ascending last_active_at: sids[0] is oldest, sids[2] newest.
                "last_active_at": base - timedelta(minutes=(2 - i)),
            },
        )
        await sessions_mod.bind_sdk_session(sid, f"sdk-{i}")
        await sessions_mod.set_turn_status(sid, sessions_mod.TurnStatus.RUNNING)
        sids.append(sid)

    sessions_mod._turn_status.clear()
    sessions_mod._tasks.clear()
    # Cap at 2 → the two newest resume, the oldest is errored.
    resumable = await sessions_mod.reconcile_orphaned_turns(3, 2)
    assert set(resumable) == {sids[2], sids[1]}

    st_old = sessions_mod.get_turn_status(sids[0])
    assert st_old is not None
    assert st_old["status"] == "error"
    assert st_old["error"] == "interrupted_by_restart"
    # The kept two stay running (about to be re-enqueued).
    for sid in (sids[1], sids[2]):
        assert sessions_mod.get_turn_status(sid)["status"] == "running"


# ---------------------------------------------------------------------------
# Turn result persistence: last_message + monotonic turn_seq (idempotency)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_record_turn_result_persists_message_and_bumps_seq(monkeypatch, tmp_path):
    """Each completed turn persists its message + increments turn_seq, and
    both survive a restart (read back from SQLite, in-memory cleared)."""
    _isolate_db(monkeypatch, tmp_path)
    sid = sessions_mod.new_session_id()
    await sessions_mod.upsert(sid, {"skill_name": "x", "project_name": "pptx"})

    seq1 = await sessions_mod.record_turn_result(sid, "first answer")
    seq2 = await sessions_mod.record_turn_result(sid, "second answer")
    assert (seq1, seq2) == (1, 2)

    # Simulate restart: nothing in memory, read straight from SQLite.
    sessions_mod._turn_status.clear()
    meta = sessions_mod.get(sid)
    assert meta is not None
    assert meta["turn_seq"] == 2
    assert meta["last_message"] == "second answer"


@pytest.mark.asyncio
async def test_record_turn_result_persists_total_tokens(monkeypatch, tmp_path):
    _isolate_db(monkeypatch, tmp_path)
    sid = sessions_mod.new_session_id()
    await sessions_mod.upsert(sid, {"skill_name": "x", "project_name": "pptx"})

    await sessions_mod.record_turn_result(sid, "answer", {"total": 456, "llm_turns": 2})

    sessions_mod._turn_status.clear()
    meta = sessions_mod.get(sid)
    assert meta is not None
    assert meta["last_total_tokens"] == {"total": 456, "llm_turns": 2}


# ---------------------------------------------------------------------------
# Phase 2: graceful-shutdown drain → interrupted_resumable
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_mark_inflight_interrupted_resumable_flips_running(monkeypatch, tmp_path):
    """Shutdown drain reclassifies in-flight (running/queued) turns to
    interrupted_resumable; terminal rows are left untouched."""
    _isolate_db(monkeypatch, tmp_path)
    running = sessions_mod.new_session_id()
    queued = sessions_mod.new_session_id()
    done = sessions_mod.new_session_id()
    for sid, st in [
        (running, sessions_mod.TurnStatus.RUNNING),
        (queued, sessions_mod.TurnStatus.QUEUED),
        (done, sessions_mod.TurnStatus.DONE),
    ]:
        await sessions_mod.upsert(sid, {"skill_name": "x", "project_name": "pptx"})
        await sessions_mod.set_turn_status(sid, st)

    n = await sessions_mod.mark_inflight_interrupted_resumable()
    assert n == 2

    sessions_mod._turn_status.clear()
    assert sessions_mod.get_turn_status(running)["status"] == "interrupted_resumable"
    assert sessions_mod.get_turn_status(queued)["status"] == "interrupted_resumable"
    assert sessions_mod.get_turn_status(done)["status"] == "done"


@pytest.mark.asyncio
async def test_shutdown_guard_suppresses_terminal_overwrite(monkeypatch, tmp_path):
    """Once shutdown begins, a dying task's ERROR/CANCELLED write is suppressed
    so a drained (interrupted_resumable) turn stays resumable; DONE still lands."""
    _isolate_db(monkeypatch, tmp_path)
    sid = sessions_mod.new_session_id()
    done = sessions_mod.new_session_id()
    for s in (sid, done):
        await sessions_mod.upsert(s, {"skill_name": "x", "project_name": "pptx"})
        await sessions_mod.set_turn_status(s, sessions_mod.TurnStatus.RUNNING)
    await sessions_mod.mark_inflight_interrupted_resumable()

    sessions_mod.begin_shutdown()
    try:
        # A racing task tears down with an exception → ERROR write suppressed.
        await sessions_mod.set_turn_status(
            sid, sessions_mod.TurnStatus.ERROR, error="boom"
        )
        # A turn that genuinely finished mid-drain → DONE still allowed through.
        await sessions_mod.set_turn_status(done, sessions_mod.TurnStatus.DONE)
    finally:
        sessions_mod._shutting_down = False

    sessions_mod._turn_status.clear()
    assert sessions_mod.get_turn_status(sid)["status"] == "interrupted_resumable"
    assert sessions_mod.get_turn_status(done)["status"] == "done"


@pytest.mark.asyncio
async def test_reconcile_resumes_interrupted_resumable(monkeypatch, tmp_path):
    """interrupted_resumable is treated like running by the reconciler:
    resumable with sdk_session_id, errored without."""
    _isolate_db(monkeypatch, tmp_path)
    resumable_sid = sessions_mod.new_session_id()
    orphan_sid = sessions_mod.new_session_id()
    await sessions_mod.upsert(
        resumable_sid, {"skill_name": "x", "project_name": "pptx"}
    )
    await sessions_mod.bind_sdk_session(resumable_sid, "sdk-xyz")
    await sessions_mod.upsert(orphan_sid, {"skill_name": "x", "project_name": "pptx"})
    for s in (resumable_sid, orphan_sid):
        await sessions_mod.set_turn_status(s, sessions_mod.TurnStatus.RUNNING)
    await sessions_mod.mark_inflight_interrupted_resumable()

    sessions_mod._turn_status.clear()
    sessions_mod._tasks.clear()
    resumable = await sessions_mod.reconcile_orphaned_turns(3)
    assert resumable == [resumable_sid]
    assert sessions_mod.get_turn_status(orphan_sid)["status"] == "error"


@pytest.mark.asyncio
async def test_reconcile_resume_attempts_exhausted_is_errored(monkeypatch, tmp_path):
    """Hitting the attempt cap stops the crash-loop: give up → error."""
    _isolate_db(monkeypatch, tmp_path)
    sid = sessions_mod.new_session_id()
    await sessions_mod.upsert(sid, {"skill_name": "x", "project_name": "pptx"})
    await sessions_mod.bind_sdk_session(sid, "sdk-abc")
    await sessions_mod.set_turn_status(sid, sessions_mod.TurnStatus.RUNNING)
    for _ in range(3):
        await sessions_mod.bump_resume_attempt(sid)

    sessions_mod._turn_status.clear()
    resumable = await sessions_mod.reconcile_orphaned_turns(3)
    assert resumable == []  # attempts == cap → not resumable
    st = sessions_mod.get_turn_status(sid)
    assert st is not None
    assert st["status"] == "error"
