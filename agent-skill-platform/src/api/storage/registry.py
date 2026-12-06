"""Per-session resource registry, SQLite-backed.

Resources are opaque ``sha256(session_id:filename)[:16]`` ids. The registry
maps each id to the canonical path on disk (always inside ``RESULTS_DIR``).
The DB lives at the same SQLite file as ``sessions`` (``_sessions.db``);
shared persistence + WAL mode handles concurrent readers/writers cleanly.

A filesystem fallback rebuilds entries when the DB is missing (e.g. after
manual file recovery or a fresh deployment with leftover ``results/`` data).
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from _logging import get_logger
from security.constants import BLOCKED_PATH_PREFIXES

from .. import _db
from . import cleanup as results_mod
from .media import media_type
from .scanner import collect_declared_outputs, scan_output_files

# ---------------------------------------------------------------------------
# Hard-coded layout for the session-side resource directory
#
# Files copied into the session-result tree always land under this subdir
# rather than flat at the session root. Clients see download URLs of the
# shape ``/api/v1/sessions/{sid}/resources/{rid}`` so this layout is an
# internal storage decision; it keeps deliverables separate from the
# legacy result directory's other artefacts (logs, archived workspace
# copies in the future, etc.).
# ---------------------------------------------------------------------------

SESSION_RESULTS_SUBDIR = "results"

logger = get_logger(__name__)
_SAFE_RELATIVE_FILENAME_RE = re.compile(r"[A-Za-z0-9._/ -]+")


# ---------------------------------------------------------------------------
# Path helpers
# ---------------------------------------------------------------------------


def _results_dir() -> Path:
    return results_mod.RESULTS_DIR


def _is_path_safe(path: Path) -> bool:
    """Allow anything inside RESULTS_DIR; otherwise reject sensitive prefixes."""
    resolved = path.resolve()
    try:
        resolved.relative_to(_results_dir().resolve())
        return True
    except ValueError:
        # Outside RESULTS_DIR: continue into sensitive-prefix denylist below.
        pass
    return not any(str(resolved).startswith(p) for p in BLOCKED_PATH_PREFIXES)


def _make_resource_id(session_id: str, filename: str) -> str:
    return hashlib.sha256(f"{session_id}:{filename}".encode()).hexdigest()[:16]


def _safe_relative_filename(filename: str) -> Path | None:
    if not _SAFE_RELATIVE_FILENAME_RE.fullmatch(filename):
        return None
    rel = Path(filename)
    if rel.is_absolute() or ".." in rel.parts or "." in rel.parts or not rel.parts:
        return None
    return rel


def _hash_file(path: Path) -> tuple[str, int]:
    """Return ``(sha256_hex, byte_size)`` for ``path``.

    Streams the file in 64 KiB chunks so a multi-MB report doesn't blow
    memory. Used at registration time so consumers (e.g. the datavibe
    capture loop) can compare ``content_hash`` against their own copy
    and skip re-downloading when nothing changed.

    Raises:
        OSError: Re-raised with file path context when reading fails.
    """
    h = hashlib.sha256()
    size = 0
    try:
        with open(path, "rb") as fh:
            while True:
                chunk = fh.read(64 * 1024)
                if not chunk:
                    break
                h.update(chunk)
                size += len(chunk)
    except OSError as exc:
        detail = exc.strerror or str(exc)
        raise OSError(f"Failed to hash file '{path}': {detail}") from exc
    return h.hexdigest(), size


# ---------------------------------------------------------------------------
# Registry entry (returned to callers; not directly tied to a row)
# ---------------------------------------------------------------------------


@dataclass
class ResourceEntry:
    role: str
    path: Path
    session_id: str
    filename: str
    media_type: str = "application/octet-stream"


def _row_to_entry(row: sqlite3.Row) -> ResourceEntry | None:
    """Build an entry from a DB row; reject paths that escape RESULTS_DIR."""
    path = Path(row["path"])
    try:
        path.relative_to(_results_dir())
    except ValueError:
        logger.warning("[registry-skip] path traversal: %s", path)
        return None
    return ResourceEntry(
        role=row["role"],
        path=path,
        session_id=row["session_id"],
        filename=row["filename"],
        media_type=row["media_type"],
    )


# ---------------------------------------------------------------------------
# DB ops
# ---------------------------------------------------------------------------


def _insert_resource(
    *,
    resource_id: str,
    session_id: str,
    role: str,
    filename: str,
    path: Path,
    mime: str,
    byte_size: int = 0,
    content_hash: str | None = None,
) -> None:
    """Upsert a resource row. Same id → overwrite (path/role may change).

    ``byte_size`` / ``content_hash`` reflect the current contents at
    ``path`` (computed by the caller via ``_hash_file``). They participate
    in the UPSERT so a regenerated deliverable (same filename, new bytes)
    refreshes the metadata that downstream consumers diff against.
    """
    with _db.connect() as conn:
        conn.execute(
            "INSERT INTO resources (resource_id, session_id, role, filename, path, media_type, created_at, byte_size, content_hash) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(resource_id) DO UPDATE SET "
            "session_id=excluded.session_id, role=excluded.role, "
            "filename=excluded.filename, path=excluded.path, "
            "media_type=excluded.media_type, "
            "byte_size=excluded.byte_size, content_hash=excluded.content_hash",
            (
                resource_id,
                session_id,
                role,
                filename,
                str(path),
                mime,
                datetime.now(UTC).isoformat(),
                byte_size,
                content_hash,
            ),
        )


def _select_resource(resource_id: str) -> sqlite3.Row | None:
    with _db.connect() as conn:
        cur = conn.execute(
            "SELECT * FROM resources WHERE resource_id=?", (resource_id,)
        )
        return cur.fetchone()


def _select_session_resources(session_id: str) -> list[sqlite3.Row]:
    with _db.connect() as conn:
        cur = conn.execute(
            "SELECT * FROM resources WHERE session_id=? ORDER BY created_at",
            (session_id,),
        )
        return cur.fetchall()


# ---------------------------------------------------------------------------
# Public registration + lookup
# ---------------------------------------------------------------------------


def _session_results_dir(session_id: str) -> Path:
    """``results/{session_id}/results/`` — fixed deliverable layout."""
    return _results_dir() / session_id / SESSION_RESULTS_SUBDIR


def register_file_resource(
    session_id: str,
    source_path: Path,
    *,
    role: str = "artifact",
    media_type_override: str | None = None,
    filename_override: str | None = None,
) -> str | None:
    """Copy ``source_path`` into ``results/{session_id}/results/`` and register it.

    ``filename_override`` lets the output scanner preserve paths relative
    to ``workspace/output/`` (for example ``steps/report.md``) while direct
    callers keep the historical basename behavior. The resource URL stays
    opaque (``/api/v1/sessions/{sid}/resources/{rid}``).

    Returns the ``resource_id``, or ``None`` when the source is missing or
    located inside a blocked path.
    """
    if not _is_path_safe(source_path):
        logger.warning("[resource-skip] sensitive path=%s", source_path)
        return None
    if not source_path.exists():
        logger.warning("[resource-skip] missing path=%s", source_path)
        return None

    dest_dir = _session_results_dir(session_id)
    filename = filename_override or source_path.name
    rel_dest = _safe_relative_filename(filename)
    if rel_dest is None:
        logger.warning("[resource-skip] unsafe filename=%s", filename)
        return None
    dest_path = dest_dir / rel_dest
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source_path, dest_path)

    # Hash the canonical copy (not the source) so the row reflects what
    # actually lives under ``results/`` and serves future GET requests.
    try:
        content_hash, byte_size = _hash_file(dest_path)
    except OSError as exc:
        logger.exception(
            "[resource-hash-fail] path=%s err=%s — aborting registration",
            dest_path,
            exc,
        )
        raise OSError(f"Failed to hash copied resource: {dest_path}") from exc

    rid = _make_resource_id(session_id, filename)
    mime = media_type_override or media_type(filename)
    _insert_resource(
        resource_id=rid,
        session_id=session_id,
        role=role,
        filename=filename,
        path=dest_path,
        mime=mime,
        byte_size=byte_size,
        content_hash=content_hash,
    )
    logger.info(
        "[resource-registered] role=%s rid=%s file=%s",
        role,
        rid,
        filename,
    )
    return rid


def get_resource_entry(resource_id: str) -> ResourceEntry | None:
    row = _select_resource(resource_id)
    return _row_to_entry(row) if row else None


def get_resource_path(resource_id: str, session_id: str | None = None) -> Path | None:
    """Resolve ``resource_id`` to a file path.

    Two paths tried, in order:
    1. SQLite registry lookup.
    2. Filesystem fallback: scan a session's deliverables subdir for a
       file whose hash matches (used after fresh deploy / manual file
       recovery). On hit the entry is rebuilt in the DB so subsequent
       lookups are warm.

    ``session_id`` scopes resolution to a single session — the download
    route passes it so a caller can never reach another session's file via
    the fallback (the DB path already enforces ownership; without this the
    fallback would resolve any session's resource regardless of the URL).
    Because ``resource_id`` is ``sha256(session_id:filename)``, scoping the
    scan to ``session_id`` also means a mismatched id simply never matches.
    When ``None`` (no caller currently), the fallback scans every session.
    """
    entry = get_resource_entry(resource_id)
    if entry is not None and entry.path.exists():
        if session_id is not None and entry.session_id != session_id:
            return None
        return entry.path

    results = _results_dir()
    if not results.exists():
        return None
    if session_id is not None:
        session_dirs = [results / session_id]
    else:
        session_dirs = [d for d in results.iterdir() if d.is_dir()]
    for session_dir in session_dirs:
        deliverables_dir = session_dir / SESSION_RESULTS_SUBDIR
        if not deliverables_dir.is_dir():
            continue
        for fp in deliverables_dir.rglob("*"):
            if (
                fp.is_file()
                and _make_resource_id(
                    session_dir.name,
                    fp.relative_to(deliverables_dir).as_posix(),
                )
                == resource_id
            ):
                filename = fp.relative_to(deliverables_dir).as_posix()
                _insert_resource(
                    resource_id=resource_id,
                    session_id=session_dir.name,
                    role="artifact",
                    filename=filename,
                    path=fp,
                    mime=media_type(filename),
                )
                return fp
    return None


# ---------------------------------------------------------------------------
# Listing
# ---------------------------------------------------------------------------


def list_session_resources(session_id: str) -> list[dict]:
    """List a session's resources (DB first, filesystem fallback).

    Filesystem fallback only walks ``results/{sid}/results/`` — that is the
    fixed deliverable layout. Files left elsewhere under the session dir
    (audit logs, archived workspace copies, etc.) are not surfaced as
    deliverables.
    """

    def _entry(
        *,
        resource_id: str,
        role: str,
        filename: str,
        mime: str,
        byte_size: int,
        content_hash: str | None,
    ) -> dict:
        # ``content_hash=None`` is the documented "unknown — please
        # re-fetch" signal (see ``_db.py``'s ``resources`` schema note).
        return {
            "resource_id": resource_id,
            "role": role,
            "filename": filename,
            "media_type": mime,
            "byte_size": byte_size,
            "content_hash": content_hash,
        }

    rows = _select_session_resources(session_id)
    if rows:
        return [
            _entry(
                resource_id=r["resource_id"],
                role=r["role"],
                filename=r["filename"],
                mime=r["media_type"],
                byte_size=r["byte_size"],
                content_hash=r["content_hash"],
            )
            for r in rows
        ]

    deliverables_dir = _session_results_dir(session_id)
    if not (deliverables_dir.exists() and deliverables_dir.is_dir()):
        return []
    fallback = []
    for fp in deliverables_dir.rglob("*"):
        if not fp.is_file():
            continue
        filename = fp.relative_to(deliverables_dir).as_posix()
        # FS fallback runs when the DB row was evicted (post session-TTL).
        # Hashing every file on every request would punch through the
        # endpoint's 100/min rate limit on cold polling clients, so
        # report ``content_hash=None`` and let consumers re-fetch — same
        # contract the DB path uses for pre-migration rows. ``byte_size``
        # comes from ``stat`` cheaply.
        try:
            file_size = fp.stat().st_size
        except OSError as exc:
            logger.warning(
                "[resource-fallback-stat-fail] path=%s err=%s",
                fp,
                exc,
            )
            file_size = 0
        fallback.append(
            _entry(
                resource_id=_make_resource_id(session_id, filename),
                role="artifact",
                filename=filename,
                mime=media_type(filename),
                byte_size=file_size,
                content_hash=None,
            )
        )
    return fallback


# ---------------------------------------------------------------------------
# Orchestration: manifest-driven collection (called by runner)
# ---------------------------------------------------------------------------


@dataclass
class _SaveResult:
    artifacts: list[str] = field(default_factory=list)
    missing_required: list[str] = field(default_factory=list)


def save_result(
    session_id: str,
    text: str,
    *,
    workspace_dir: str | None = None,
    outputs: list | None = None,
) -> tuple[str, _SaveResult]:
    """Manifest-driven artifact registration.

    ``outputs`` is the iterable of ``OutputSpec`` instances from the skill
    catalog (passed in to avoid the csip → storage import cycle). Only the
    files declared in the manifest are picked up from
    ``workspace/output/``; everything else in the workspace is ignored.

    Returns ``(text, summary)`` for backward compatibility with the
    previous shape; ``text`` is now returned unchanged because there is
    no longer a prose-path → ``resource://`` rewrite (manifest is the only
    registration channel).
    """
    from _logging import timing

    with timing("save_result", logger_name=__name__):
        return _save_result_impl(
            session_id,
            text,
            workspace_dir=workspace_dir,
            outputs=outputs,
        )


def _save_result_impl(
    session_id: str,
    text: str,
    *,
    workspace_dir: str | None = None,
    outputs: list | None = None,
) -> tuple[str, _SaveResult]:
    (_results_dir() / session_id).mkdir(parents=True, exist_ok=True)
    summary = _SaveResult()

    if not outputs or not workspace_dir:
        return text, summary

    workspace = Path(workspace_dir)

    # Registration channel: every displayable file in ``output/`` — declared
    # outputs as ``role="final"``, undeclared whitelisted files as
    # ``role="intermediate"``. Finals come first so created_at order pins
    # them ahead of intermediates (see ``scan_output_files``).
    for scanned in scan_output_files(workspace, outputs):
        rid = register_file_resource(
            session_id,
            scanned.source_path,
            role=scanned.role,
            media_type_override=scanned.media_type,
            filename_override=scanned.name,
        )
        if rid and rid not in summary.artifacts:
            summary.artifacts.append(rid)

    # Validation channel (unchanged semantics): only *declared required*
    # outputs that are absent drive the client's missing_required warning;
    # the in-conversation retry already ran upstream against the same
    # manifest (see runner.outputs_retry.collect_with_outputs_retry).
    for collected in collect_declared_outputs(workspace, outputs):
        if collected.exists:
            continue
        if collected.required:
            summary.missing_required.append(collected.name)
        else:
            logger.info(
                "[manifest] optional output missing: %s (skipped)",
                collected.name,
            )

    return text, summary


# ---------------------------------------------------------------------------
# One-time migration from legacy _registry.json
# ---------------------------------------------------------------------------


def migrate_legacy_registry() -> None:
    """Import old ``results/_registry.json`` into SQLite, then rename it."""
    legacy = results_mod.REGISTRY_FILE
    if not legacy.exists():
        return
    try:
        data = json.loads(legacy.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("[migrate] cannot read legacy %s: %s", legacy, exc)
        return
    if not isinstance(data, dict):
        return

    imported = 0
    for rid, payload in data.items():
        if not isinstance(payload, dict):
            continue
        path_str = payload.get("path", "")
        path = Path(path_str)
        try:
            path.relative_to(_results_dir())
        except ValueError:
            logger.warning("[migrate] skipping path traversal entry: %s", path)
            continue
        try:
            _insert_resource(
                resource_id=rid,
                session_id=payload["session_id"],
                role=payload.get("role", "attachment"),
                filename=payload["filename"],
                path=path,
                mime=payload.get("media_type", "application/octet-stream"),
            )
            imported += 1
        except (KeyError, sqlite3.Error) as exc:
            logger.warning("[migrate] skipping invalid entry %s: %s", rid, exc)

    legacy.rename(legacy.with_suffix(".json.migrated"))
    logger.info("[migrate] imported %d resources from legacy registry", imported)


# Test-compatibility shim: storage tests monkeypatch this symbol directly.
# Runtime code intentionally ignores it; remove only after tests migrate to
# supported storage APIs.
_resources: dict = {}

__all__ = [
    "ResourceEntry",
    "_resources",
    "get_resource_entry",
    "get_resource_path",
    "list_session_resources",
    "migrate_legacy_registry",
    "register_file_resource",
    "save_result",
]
