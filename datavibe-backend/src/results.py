"""Local mirror of platform-produced session resources.

Architecture invariant: datavibe-backend is the system of record for
finished sessions; the platform is just the compute that produces them.
Once a workflow reaches ``is_final=true`` we capture every resource the
platform emitted into ``DATAVIBE_RESULTS_DIR/{session_id}/{resource_id}``
and record metadata in the ``session_resources`` table. Subsequent reads
serve from disk + DB, so platform 5xx / TTL cleanup / cross-deploy
migration no longer make a user's report vanish.

Three entry points:

* ``schedule_capture`` — fire-and-forget from the SSE done frame; holds a
  strong task reference so asyncio doesn't GC the coroutine.
* ``capture_resources`` — awaited variant used by the lazy-migration path
  when a list/download request hits a session that has no captured rows
  yet (typically: an old archived session that finished before this
  feature shipped).
* ``list_captured`` / ``get_captured`` — DB readers for the API layer.

Concurrency: ``_session_locks`` ensures at most one capture runs per
session_id at a time. Same-session callers (SSE done + frontend click)
serialize and re-query DB after acquisition, so the second caller is
effectively a cheap idempotent confirmation.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import IO

import aiosqlite
import httpx

from src import metrics
from src.agent import (
    ResourceNotFoundError,
    fetch_resource_stream,
    get_run_resources,
)
from src.config import DATAVIBE_RESULTS_DIR
from src.models import ResourceInfo
from src.sessions import _connect, get_session
from src.urls import resource_download_url

logger = logging.getLogger("datavibe.results")


# ---------------------------------------------------------------------------
# Filesystem layout
# ---------------------------------------------------------------------------


def _results_root() -> Path:
    # Re-read the env each call — tests rewrite DATAVIBE_RESULTS_DIR
    # between cases via monkeypatch and a captured-at-import-time value
    # would lock them to the first one. Cheap (one Path construction).
    return Path(os.getenv("DATAVIBE_RESULTS_DIR", DATAVIBE_RESULTS_DIR))


def results_dir_for(session_id: str) -> Path:
    return _results_root() / session_id


def result_file_path(session_id: str, resource_id: str) -> Path:
    return results_dir_for(session_id) / resource_id


def init_results_dir() -> None:
    """Ensure the results root exists. Called from app lifespan startup."""
    _results_root().mkdir(parents=True, exist_ok=True)


# ---------------------------------------------------------------------------
# DB readers
# ---------------------------------------------------------------------------


async def list_captured(session_id: str) -> list[ResourceInfo]:
    """Return captured resources for ``session_id`` in capture order."""
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """SELECT resource_id, role, original_name, media_type
               FROM session_resources
               WHERE session_id = ?
               ORDER BY captured_at ASC, resource_id ASC""",
            (session_id,),
        ) as cur:
            rows = await cur.fetchall()
    return [
        ResourceInfo(
            resource_id=row["resource_id"],
            role=row["role"],
            filename=row["original_name"],
            media_type=row["media_type"],
            download_url=resource_download_url(session_id, row["resource_id"]),
        )
        for row in rows
    ]


async def get_captured(
    session_id: str,
    resource_id: str,
) -> dict | None:
    """Return the row dict for ``(session_id, resource_id)`` or ``None``."""
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """SELECT resource_id, role, original_name, media_type, byte_size
               FROM session_resources
               WHERE session_id = ? AND resource_id = ?""",
            (session_id, resource_id),
        ) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def _existing_hashes(session_id: str) -> dict[str, str | None]:
    """Return ``{resource_id: content_hash}`` for already-captured rows.

    Pre-v10 rows have ``content_hash IS NULL`` — callers treat ``None``
    as "unknown, re-download once" so the row self-heals on the first
    workflow_done after the migration.
    """
    async with (
        _connect() as db,
        db.execute(
            "SELECT resource_id, content_hash FROM session_resources WHERE session_id = ?",
            (session_id,),
        ) as cur,
    ):
        rows = await cur.fetchall()
    return {row[0]: row[1] for row in rows}


async def _insert_row(
    *,
    session_id: str,
    resource_id: str,
    role: str,
    original_name: str,
    media_type: str,
    byte_size: int,
    content_hash: str | None = None,
) -> None:
    """Upsert one captured-resource row.

    UPSERT (vs the pre-v10 ``INSERT OR IGNORE``) is required because a
    re-emitted artifact keeps the same ``resource_id`` (platform derives
    it from ``hash(session_id + filename)``) but changes ``content_hash``
    and ``byte_size``. ``ON CONFLICT DO UPDATE`` lets the new metadata
    overwrite the stale row, mirroring the new bytes the caller just
    wrote to disk.
    """
    now = datetime.now(UTC).isoformat()
    async with _connect() as db:
        await db.execute(
            """INSERT INTO session_resources
               (session_id, resource_id, role, original_name, media_type,
                byte_size, captured_at, content_hash)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(session_id, resource_id) DO UPDATE SET
                   role          = excluded.role,
                   original_name = excluded.original_name,
                   media_type    = excluded.media_type,
                   byte_size     = excluded.byte_size,
                   captured_at   = excluded.captured_at,
                   content_hash  = excluded.content_hash""",
            (
                session_id,
                resource_id,
                role,
                original_name,
                media_type,
                byte_size,
                now,
                content_hash,
            ),
        )
        await db.commit()


# ---------------------------------------------------------------------------
# Capture
# ---------------------------------------------------------------------------

# Per-session asyncio.Lock. A second caller for the same session blocks
# behind the first; on lock acquisition it re-queries the DB and skips
# already-captured ids — so the contention path is a near no-op rather
# than a duplicate platform fetch.
_session_locks: dict[str, asyncio.Lock] = {}

# Strong refs for fire-and-forget tasks. ``asyncio.create_task`` produces
# a task that may be garbage-collected before completion if no caller
# holds a reference — RuntimeWarning + silent drop. Track them here and
# discard via ``add_done_callback``.
_pending_tasks: set[asyncio.Task] = set()

# Tombstone for resources the platform persistently 404s on. The platform's
# run manifest can keep listing a resource whose underlying file it has
# already deleted; without this, every ``list`` re-attempts the download,
# 404s, and re-logs — forever, per orphan. We count consecutive misses per
# ``(session_id, resource_id)`` and, once a resource crosses
# ``_GONE_TOMBSTONE_THRESHOLD``, stop re-attempting it (skip it in the diff
# loop) and stop logging. A single transient 404 (platform briefly down)
# does NOT tombstone — it takes ``_GONE_TOMBSTONE_THRESHOLD`` consecutive
# misses. The map is in-memory only: a process restart clears it and re-probes
# every orphan once, so a resource that genuinely comes back self-heals on the
# next restart. A successful download clears the counter immediately.
_GONE_TOMBSTONE_THRESHOLD = 3
_resource_gone_counts: dict[tuple[str, str], int] = {}


def _lock_for(session_id: str) -> asyncio.Lock:
    lock = _session_locks.get(session_id)
    if lock is None:
        lock = asyncio.Lock()
        _session_locks[session_id] = lock
    return lock


async def capture_resources(session_id: str, run_id: str) -> int:
    """Mirror platform-side resources for ``session_id`` to local storage.

    Skips per-resource work when ``content_hash`` from the platform
    matches the row we already have — that's the cheap path for the
    common case where a continued turn left the deliverable untouched.
    Re-downloads + UPSERTs when the hash differs (or is missing on
    either side, e.g. pre-v10 backend rows or pre-schema-bump platform
    responses) so a regenerated ``final_report.md`` actually overwrites
    the stale bytes on disk + refreshes the row metadata.

    Atomic per file (write to ``.partial`` then ``os.replace``).
    Returns the number of rows captured *or refreshed* in this call.

    Per-file failures are logged and skipped — a partial capture beats
    no capture, and the next call retries the missing ones.
    """
    if not run_id:
        return 0

    # Archived sessions are conceptually closed — the user has filed
    # them into Library. Re-pulling platform-side artifacts at that
    # point would just resurrect work the user already shelved, plus
    # rack up wasted bandwidth if a continued turn somehow fires after
    # archive (race / debug client). Gate at the chokepoint so both
    # callers (SSE ``workflow_done`` and the lazy resource-GET path)
    # are covered without each having to duplicate the check.
    #
    # Carve-out: a pre-v7 archived session may have NO captured rows
    # yet (lazy-migration territory — see ``_ensure_captured`` in
    # ``api.resources``). For those we let the one-time backfill run so
    # the right-side report panel stops being held hostage to the
    # platform's TTL. Once any row exists we refuse to refresh.
    session = await get_session(session_id)
    if session is not None and session.is_archived:
        # Re-queried inside the lock below for non-archived sessions —
        # this pre-lock read is cheap and only feeds the archive
        # short-circuit, not the diff loop, so the two queries can't
        # race into a TOCTOU window.
        existing_for_skip = await _existing_hashes(session_id)
        if existing_for_skip:
            logger.info(
                "capture skipped (archived) session=%s run=%s",
                session_id,
                run_id,
            )
            return 0

    async with _lock_for(session_id):
        try:
            payload = await get_run_resources(run_id)
        except httpx.HTTPError as exc:
            logger.info(
                "platform resources unavailable session=%s run=%s: %s",
                session_id,
                run_id,
                exc,
            )
            return 0

        candidates = [
            r
            for r in (payload.get("resources") or [])
            if isinstance(r, dict) and r.get("resource_id")
        ]
        if not candidates:
            return 0

        existing = await _existing_hashes(session_id)

        # Diff candidates by content_hash. A candidate is "todo" when:
        #   - we have no row for it yet (new artifact), or
        #   - either side's hash is missing (legacy row OR pre-schema
        #     platform response) — treat as unknown, re-fetch once, and
        #     the resulting upsert lets the row self-heal forward, or
        #   - hashes differ (regenerated content).
        # Identical hashes are the optimised path — we keep both the
        # disk file and the row exactly as they are. That's the win
        # this whole refactor is buying.
        todo: list[dict] = []
        for r in candidates:
            rid = r["resource_id"]
            # Skip resources tombstoned as persistently-gone — re-attempting
            # them only re-404s and re-logs. Cleared on process restart (re-probe)
            # or on any successful download below.
            if _resource_gone_counts.get((session_id, rid), 0) >= _GONE_TOMBSTONE_THRESHOLD:
                continue
            remote_hash = r.get("content_hash")
            local_hash = existing.get(rid)
            if (
                rid not in existing
                or remote_hash is None
                or local_hash is None
                or remote_hash != local_hash
            ):
                todo.append(r)
        if not todo:
            return 0

        dir_path = results_dir_for(session_id)
        dir_path.mkdir(parents=True, exist_ok=True)

        captured = 0
        new_report = False  # 本次是否新捕获到 final 报告（多格式只算一份）
        for r in todo:
            rid = r["resource_id"]
            try:
                byte_size = await _stream_to_disk(
                    run_id,
                    rid,
                    dir_path / rid,
                )
            except ResourceNotFoundError:
                misses = _resource_gone_counts.get((session_id, rid), 0) + 1
                _resource_gone_counts[(session_id, rid)] = misses
                if misses >= _GONE_TOMBSTONE_THRESHOLD:
                    # Crossed the threshold: log once that we're giving up, then
                    # the diff loop skips it on every subsequent list (no more
                    # re-fetch, no more log spam) until a process restart.
                    logger.warning(
                        "platform 404 for resource session=%s run=%s rid=%s — "
                        "tombstoned after %d consecutive misses, skipping until restart",
                        session_id,
                        run_id,
                        rid,
                        misses,
                    )
                else:
                    logger.warning(
                        "platform 404 for resource session=%s run=%s rid=%s (miss %d/%d)",
                        session_id,
                        run_id,
                        rid,
                        misses,
                        _GONE_TOMBSTONE_THRESHOLD,
                    )
                continue
            except httpx.HTTPError as exc:
                logger.warning(
                    "platform download failed session=%s rid=%s: %s",
                    session_id,
                    rid,
                    exc,
                )
                continue
            except OSError as exc:
                logger.error(
                    "disk write failed session=%s rid=%s: %s",
                    session_id,
                    rid,
                    exc,
                )
                continue

            # Download succeeded — clear any prior miss count so a resource that
            # comes back (transient 404 earlier) isn't carried toward a tombstone.
            _resource_gone_counts.pop((session_id, rid), None)

            await _insert_row(
                session_id=session_id,
                resource_id=rid,
                role=str(r.get("role") or ""),
                original_name=str(r.get("filename") or rid),
                media_type=str(r.get("media_type") or "application/octet-stream"),
                byte_size=byte_size,
                # Prefer the hash the platform reported (authoritative
                # source). When the platform didn't include one (older
                # deployment), fall back to ``None`` — the row will
                # re-download next round-trip, which is the safe choice
                # over storing a hash we can't trust.
                content_hash=r.get("content_hash"),
            )
            captured += 1
            # 报告份数口径：仅 final 角色算「报告」（artifact 等附件不算）；同一份报告的
            # 多格式（html+markdown 都是 final）在本次捕获里只算一份 → 这里只置标志，
            # 循环后 +1 一次。re-emit（同 rid，内容变化）走 upsert，不计。
            if rid not in existing and str(r.get("role") or "") == "final":
                new_report = True

        if new_report:
            metrics.biz_report()  # 业务指标：本次产出一份最终报告（去格式去重）

        if captured:
            logger.info(
                "captured %d resource(s) session=%s run=%s",
                captured,
                session_id,
                run_id,
            )
        return captured


def _flush_and_sync(fh: IO[bytes]) -> None:
    fh.flush()
    os.fsync(fh.fileno())


async def _stream_to_disk(
    run_id: str,
    resource_id: str,
    dest: Path,
) -> int:
    """Stream a single platform resource into ``dest`` atomically.

    Writes to ``.{resource_id}.partial`` and ``os.replace``s to the final
    name only after fsync. Removes the partial on any exception so a
    retried capture starts from a clean slate. Returns the byte size
    written.

    Every blocking filesystem syscall (``write`` / ``fsync`` / ``replace``)
    is pushed to a thread via ``asyncio.to_thread``: this runs as a
    fire-and-forget capture task on the single event loop that also drives
    every live SSE producer, and an ``fsync`` on a slow volume would
    otherwise stall the whole loop (every user's stream) for its duration.
    The chunk iteration itself stays on the loop — it's network-bound.
    """
    tmp = dest.with_name(f".{dest.name}.partial")
    _, body_iter = await fetch_resource_stream(run_id, resource_id)
    total = 0
    try:
        fh = await asyncio.to_thread(open, tmp, "wb")
        try:
            async for chunk in body_iter:
                await asyncio.to_thread(fh.write, chunk)
                total += len(chunk)
            await asyncio.to_thread(_flush_and_sync, fh)
        finally:
            await asyncio.to_thread(fh.close)
        await asyncio.to_thread(os.replace, tmp, dest)
    except BaseException:
        with contextlib.suppress(OSError):
            await asyncio.to_thread(tmp.unlink)
        raise
    return total


# ---------------------------------------------------------------------------
# Fire-and-forget scheduler (used by SSE done handler)
# ---------------------------------------------------------------------------


def schedule_capture(session_id: str, run_id: str) -> None:
    """Spawn a background capture; safe to call from inside an SSE producer.

    Keeps a strong reference to the spawned Task so asyncio doesn't GC
    the coroutine mid-flight; the ref is discarded when the task
    finishes (success or exception).
    """
    if not run_id:
        return
    task = asyncio.create_task(_capture_safe(session_id, run_id))
    _pending_tasks.add(task)
    task.add_done_callback(_pending_tasks.discard)


async def _capture_safe(session_id: str, run_id: str) -> None:
    try:
        await capture_resources(session_id, run_id)
    except Exception:
        # Never let a bg task escape with an exception — the asyncio
        # default-handler would log a giant "Task exception was never
        # retrieved" and the SSE producer would see a noisy stderr blip.
        logger.exception(
            "capture_resources crashed session=%s run=%s",
            session_id,
            run_id,
        )


# ---------------------------------------------------------------------------
# Filesystem cleanup (called from delete_session API path)
# ---------------------------------------------------------------------------


async def remove_results_dir(session_id: str) -> None:
    """Remove the on-disk results directory for ``session_id``.

    Best-effort. DB rows in ``session_resources`` go away via ON DELETE
    CASCADE when the parent session row is dropped; this complements the
    cascade by reclaiming the disk bytes.

    ``rmtree`` is a blocking syscall walk; pushed to a thread so a session
    with many captured files can't stall the event loop (and every live
    SSE producer on it) during the delete request.
    """
    # Drop the per-session capture lock too. ``_lock_for`` creates one
    # Lock per session_id and never removed it, so over a long-running
    # single process the dict grew by every session ever captured. Tying
    # removal to session deletion bounds it to live sessions (= table
    # rows). Safe: the session is gone, so no new capture can race; a
    # capture already mid-flight holds its own reference to the Lock
    # object and finishes fine even after we drop the dict entry.
    _session_locks.pop(session_id, None)

    # Drop any tombstone counters for this session — same unbounded-growth
    # rationale as the lock dict above. Session is gone, so no capture races.
    for key in [k for k in _resource_gone_counts if k[0] == session_id]:
        _resource_gone_counts.pop(key, None)

    target = results_dir_for(session_id)
    try:
        await asyncio.to_thread(shutil.rmtree, target)
    except FileNotFoundError:
        # Captured nothing, or already cleaned. Both fine.
        return
    except OSError as exc:
        logger.warning(
            "results dir cleanup failed session=%s path=%s: %s",
            session_id,
            target,
            exc,
        )
