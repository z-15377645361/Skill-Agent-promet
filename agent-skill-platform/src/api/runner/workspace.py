"""Per-session workspace provisioning.

Each ``session_id`` gets its own copy of ``projects/<project>/`` under
``results/<session_id>/workspace`` so the SDK subprocess can run with that
directory as cwd without touching the read-only project source. Symlinks
are dereferenced so the SDK never sees a symlink it might fail to follow.
"""

from __future__ import annotations

import shutil
import time
from pathlib import Path

from _logging import get_logger
from _request_timing import record_stage
from config import resolve_project_cwd

from ..storage import cleanup as results_mod

logger = get_logger(__name__)


def workspace_for(session_id: str) -> Path:
    return results_mod.RESULTS_DIR / session_id / "workspace"


def provision_workspace(session_id: str, project_name: str) -> Path:
    """Copy projects/{project} (deref symlinks) into per-session workspace.

    Uses ``shutil.copytree`` instead of ``cp -R`` because ``cp``'s
    trailing-slash semantics differ between BSD (macOS dev) and GNU
    (Linux/podman prod): BSD cp with ``src/`` copies contents into an
    existing dst; GNU cp ignores the trailing slash and nests ``src``
    under dst as ``dst/src/``. The latter broke skill discovery in
    production (``workspace/datavibe/.claude/...`` instead of
    ``workspace/.claude/...``). ``symlinks=False`` matches the previous
    ``cp -L``/``--dereference`` behaviour.

    Times the copy explicitly because it can dominate first-turn latency
    on large projects (datavibe carries tens of MB of bundled assets).
    The duration also feeds the request's ``[request-summary]`` line as
    ``workspace_provision_ms`` so the breakdown stays in one grep.
    """
    workspace = workspace_for(session_id)
    workspace.mkdir(parents=True, exist_ok=True)
    # Resolve via the shared helper so unknown projects surface as the typed
    # ``ProjectNotFoundError`` with sanitized message (→ 404 at the routes
    # layer), instead of leaking the absolute path through copytree's bare
    # ``FileNotFoundError`` (LEAK-API-1, 2026-05-17 §5 跑测).
    source = resolve_project_cwd(project_name)
    start = time.monotonic()
    shutil.copytree(source, workspace, symlinks=False, dirs_exist_ok=True)
    duration_ms = (time.monotonic() - start) * 1000
    logger.info(
        "[workspace-provision] project=%s duration_ms=%.0f",
        project_name,
        duration_ms,
    )
    record_stage("workspace_provision", duration_ms)
    return workspace


def ensure_workspace(
    session_id: str, project_name: str | None, workspace: str | Path | None = None
) -> Path:
    """Resume-path guard: re-provision a reaped workspace + refresh its TTL clock.

    First-turn paths (``run_skill`` / ``_stream_skill``) always call
    :func:`provision_workspace`. Resume paths (``batch.chat`` /
    ``stream._stream_producer``) historically trusted the DB
    ``workspace_dir`` to still exist on disk. But the TTL janitor
    (``storage.cleanup.cleanup_expired_results``) reaps ``results/<sid>/``
    by directory mtime, independently of DB retention which has no TTL — so
    a session idle past ``RESULTS_TTL_HOURS`` resumes with a missing cwd and
    the SDK aborts at ``connect()`` with ``CLIConnectionError`` *before* the
    orphan-``--resume`` fallback can see it (and ``csip.load_catalog`` /
    ``read_skill_raw`` fail even earlier, reading from the gone workspace).

    Calling this right after computing the workspace path:

    - **re-provisions** when the directory is gone, restoring SKILL.md +
      project source so the conversation can continue (intermediate
      artifacts from the original run are already lost with the directory);
    - **touches** ``results/<sid>`` mtime otherwise, so the janitor measures
      idle time from last activity rather than session creation. Deep writes
      under ``workspace/`` don't bubble mtime up to the ``results/<sid>``
      dir the sweep stats, so an actively-resumed session would otherwise be
      reaped on its creation-time clock (DB ``last_active_at`` ←→ disk mtime
      drift). This is the cheaper half of aligning the two retentions.
    """
    ws = Path(workspace) if workspace else workspace_for(session_id)
    if not ws.exists():
        if not project_name:
            # A resumable session with no project can't be rebuilt — the
            # copytree source is unknown. Fail loud rather than connect the
            # SDK to a non-existent cwd (same CLIConnectionError, but with a
            # message that names the real cause).
            raise ValueError(
                f"Cannot re-provision reaped workspace for {session_id}: "
                "session has no project_name"
            )
        logger.warning(
            "[workspace-reprovision] session=%s missing cwd — re-provisioning",
            session_id,
        )
        return provision_workspace(session_id, project_name)
    results_mod.touch_session(session_id)
    return ws


def workspace_from_options(options) -> Path | None:
    cwd = getattr(options, "cwd", None)
    return Path(cwd) if cwd else None
