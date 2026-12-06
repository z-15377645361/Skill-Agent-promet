"""Health endpoints — split into liveness vs readiness.

``/health`` is the **liveness** probe: the process responds to TCP and
returns a fixed body. K8s / load balancers should restart the pod when
this fails. It MUST NOT depend on downstream services — a flapping
upstream would otherwise loop us into a CrashLoopBackOff.

``/ready`` is the **readiness** probe: returns 200 only when the process
can actually serve user traffic. That means (a) the SQLite file opens and
answers a trivial query, and (b) the results dir is present and writable.
(b) catches the documented split-volume failure mode where ``DATAVIBE_DB``
and ``DATAVIBE_RESULTS_DIR`` drift apart (CLAUDE.md §3): the DB answers
fine but resource capture / download 502s because the mount is gone or
read-only. Probing it here pulls the pod out of rotation instead of
serving broken downloads. We deliberately do NOT probe the
agent-skill-platform from /ready — a transient platform outage would
otherwise pull this service out of rotation, even though we'd still
serve cached session lists / login flows perfectly fine. (Add it later
as a soft signal if telemetry shows it's worth it.)

Neither endpoint is rate-limited or auth-gated — they need to be hittable
from probes that don't carry credentials. They also intentionally don't
leak environment info (e.g. the platform URL); /debug/info would be a
better home for that, gated behind auth.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import uuid

import aiosqlite
from fastapi import APIRouter
from fastapi.responses import JSONResponse

from src.config import DATAVIBE_DB
from src.results import _results_root

router = APIRouter()
logger = logging.getLogger("datavibe.health")


def _probe_results_dir() -> None:
    """Raise if the results dir is missing or not writable.

    Blocking (filesystem syscalls) — call via ``asyncio.to_thread``.
    Re-reads the dir via ``_results_root`` so it tracks the same env the
    capture path uses. Touch-and-remove a unique temp file rather than
    trusting ``os.access`` (which can report writable on read-only mounts
    / can be fooled by ACLs)."""
    root = _results_root()
    root.mkdir(parents=True, exist_ok=True)
    probe = root / f".readyprobe-{uuid.uuid4().hex}"
    try:
        probe.write_bytes(b"")
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(probe)


@router.get("/health")
async def health() -> dict:
    return {"status": "ok"}


@router.get("/ready")
async def ready() -> JSONResponse:
    """Readiness — process can actually serve traffic.

    Returns 503 (not 500) on failure so probes can distinguish "out of
    rotation" from "broken process". The body's ``checks`` field tells
    operators which dependency failed.
    """
    checks: dict[str, str] = {}
    healthy = True

    try:
        async with aiosqlite.connect(DATAVIBE_DB) as db, db.execute("SELECT 1") as cur:
            await cur.fetchone()
        checks["sqlite"] = "ok"
    except Exception as exc:
        logger.warning("readiness: sqlite check failed: %s", exc)
        checks["sqlite"] = f"fail: {exc.__class__.__name__}"
        healthy = False

    # Results dir must exist AND be writable — a missing/read-only mount
    # is the split-volume failure mode (CLAUDE.md §3). ``os.access`` alone
    # lies on some filesystems, so probe with a real create+unlink in a
    # thread (the walk/syscalls are blocking).
    try:
        await asyncio.to_thread(_probe_results_dir)
        checks["results_dir"] = "ok"
    except Exception as exc:
        logger.warning("readiness: results_dir check failed: %s", exc)
        checks["results_dir"] = f"fail: {exc.__class__.__name__}"
        healthy = False

    body = {"status": "ok" if healthy else "degraded", "checks": checks}
    return JSONResponse(body, status_code=200 if healthy else 503)
