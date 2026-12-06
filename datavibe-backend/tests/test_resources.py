"""Tests for the resources flow.

Three layers under test:

1. ``agent.fetch_resource_stream`` — the low-level platform fetcher used
   during capture. Verifies header filtering and 404 handling.

2. ``src.results`` — capture / idempotency / partial-failure semantics
   exercised directly (no HTTP roundtrip), patching the platform stubs.

3. ``/api/sessions/{id}/resources`` + ``/api/sessions/{id}/resources/{rid}`` —
   end-to-end through FastAPI: list reads captured DB rows, downloads
   stream the local file, lazy migration triggers when DB is empty for a
   finished session, cross-user / no-run-id paths return 404.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from httpx import ASGITransport

from src import (
    agent,
    auth,
    main,
    sessions,
)
from src import results as results_module
from src.api import resources as api_resources

# Shared DB path + auth-bypass override come from tests/conftest.py.
from tests.conftest import override_current_user as _override_as

_USER_A = 1
_USER_B = 2


@pytest.fixture
def results_dir(monkeypatch, tmp_path: Path) -> Path:
    """Isolated DATAVIBE_RESULTS_DIR for each test.

    ``src.results`` re-reads the env var on every call (see
    ``_results_root``) so monkeypatching it is enough — no module reload
    dance needed.
    """
    target = tmp_path / "results"
    monkeypatch.setenv("DATAVIBE_RESULTS_DIR", str(target))
    return target


async def _create_owned_session(user_id: int, *, run_id: str = "platform-run-1"):
    s = await sessions.create_session(
        user_id=user_id,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    await sessions.update_session(s.id, platform_session_id=run_id)
    return s


async def _create_done_session(user_id: int, *, run_id: str = "platform-run-1"):
    """Convenience: a session whose workflow has reached ``is_final``."""
    from src.models import SessionState

    s = await _create_owned_session(user_id, run_id=run_id)
    await sessions.update_session(
        s.id,
        session_state=SessionState(is_final=True, status="completed"),
    )
    return s


def _stub_platform_resources(items: list[dict]):
    """Build a ``get_run_resources`` stub that returns the given items."""

    async def _stub(run_id: str) -> dict:
        return {"session_id": run_id, "resources": list(items)}

    return _stub


def _stub_fetch_stream(content: bytes):
    """Build a ``fetch_resource_stream`` stub yielding ``content`` once."""

    async def _stub(run_id: str, resource_id: str):
        async def gen():
            yield content

        return {"content-type": "text/markdown"}, gen()

    return _stub


# ---------------------------------------------------------------------------
# agent.fetch_resource_stream — header filter + 404 mapping (unchanged path)
# ---------------------------------------------------------------------------


async def test_fetch_resource_stream_filters_unsafe_headers():
    """Only content-type / content-disposition pass through.

    content-length is INTENTIONALLY dropped — httpx auto-decompresses
    gzip/br upstream responses, so the bytes we yield don't match the
    upstream-declared length. Forwarding it makes urllib/curl raise
    IncompleteRead.
    """

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=b"# preview",
            headers={
                "content-type": "text/markdown",
                "content-length": "9",
                "content-disposition": 'attachment; filename="x.md"',
                "x-secret-platform-token": "should-not-leak",
                "set-cookie": "platform_session=abc",
            },
        )

    transport = httpx.MockTransport(handler)
    real_client = httpx.AsyncClient

    def fake_client(*args, **kwargs):
        kwargs["transport"] = transport
        return real_client(*args, **kwargs)

    with patch.object(agent.httpx, "AsyncClient", fake_client):
        headers, body_iter = await agent.fetch_resource_stream(
            "platform-run-1",
            "resource-1",
        )
        body = b"".join([chunk async for chunk in body_iter])

    assert body == b"# preview"
    assert set(headers.keys()) <= {"content-type", "content-disposition"}
    assert "content-length" not in headers
    assert "x-secret-platform-token" not in headers
    assert "set-cookie" not in headers


async def test_fetch_resource_stream_dropping_content_length_handles_gzip():
    """Regression: claim a small Content-Length but yield more bytes — the
    proxy must NOT forward the lying CL."""
    decompressed = b"# decompressed body that is way bigger than the CL header lies about"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=decompressed,
            headers={"content-type": "text/markdown", "content-length": "5"},
        )

    transport = httpx.MockTransport(handler)
    real_client = httpx.AsyncClient

    def fake_client(*args, **kwargs):
        kwargs["transport"] = transport
        return real_client(*args, **kwargs)

    with patch.object(agent.httpx, "AsyncClient", fake_client):
        headers, body_iter = await agent.fetch_resource_stream("run-x", "rid-x")
        body = b"".join([chunk async for chunk in body_iter])

    assert "content-length" not in headers
    assert body == decompressed


async def test_fetch_resource_stream_raises_404():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, content=b"")

    transport = httpx.MockTransport(handler)
    real_client = httpx.AsyncClient

    def fake_client(*args, **kwargs):
        kwargs["transport"] = transport
        return real_client(*args, **kwargs)

    with patch.object(agent.httpx, "AsyncClient", fake_client):
        with pytest.raises(agent.ResourceNotFoundError):
            await agent.fetch_resource_stream("run-1", "missing")


# ---------------------------------------------------------------------------
# capture_resources — unit tests against the function directly
# ---------------------------------------------------------------------------


async def test_capture_writes_file_and_row(results_dir: Path):
    """Happy path: a single resource is streamed to disk + recorded in DB."""
    s = await _create_done_session(_USER_A)
    items = [
        {
            "resource_id": "rid-md",
            "role": "artifact",
            "filename": "report.md",
            "media_type": "text/markdown",
        }
    ]

    with (
        patch.object(results_module, "get_run_resources", _stub_platform_resources(items)),
        patch.object(results_module, "fetch_resource_stream", _stub_fetch_stream(b"# Hello")),
    ):
        captured = await results_module.capture_resources(s.id, "platform-run-1")

    assert captured == 1
    on_disk = results_module.result_file_path(s.id, "rid-md")
    assert on_disk.read_bytes() == b"# Hello"
    rows = await results_module.list_captured(s.id)
    assert len(rows) == 1
    assert rows[0].filename == "report.md"
    assert rows[0].media_type == "text/markdown"
    assert rows[0].download_url == f"/api/sessions/{s.id}/resources/rid-md"


async def test_capture_preserves_final_and_intermediate_roles(results_dir: Path):
    """Platform now emits role=final (declared) / intermediate (undeclared).

    Backend stores whatever role the platform reports — no filtering, no
    remap — so both surface verbatim in ``list_captured`` (the frontend
    sorts finals first off this field).
    """
    s = await _create_done_session(_USER_A)
    items = [
        {
            "resource_id": "rid-final",
            "role": "final",
            "filename": "report.html",
            "media_type": "text/html",
        },
        {
            "resource_id": "rid-mid",
            "role": "intermediate",
            "filename": "product_innovation.html",
            "media_type": "text/html",
        },
    ]
    with (
        patch.object(results_module, "get_run_resources", _stub_platform_resources(items)),
        patch.object(results_module, "fetch_resource_stream", _stub_fetch_stream(b"<html/>")),
    ):
        captured = await results_module.capture_resources(s.id, "platform-run-1")

    assert captured == 2
    roles = {r.filename: r.role for r in await results_module.list_captured(s.id)}
    assert roles == {
        "report.html": "final",
        "product_innovation.html": "intermediate",
    }


async def test_capture_is_idempotent_when_hash_matches(results_dir: Path):
    """A second capture call with matching ``content_hash`` is a no-op.

    Backend's diff logic skips when the platform's reported hash matches
    the hash stored on the existing row — that's the cheap path the
    v10 schema bump bought.
    """
    s = await _create_done_session(_USER_A)
    items = [
        {
            "resource_id": "rid-md",
            "role": "artifact",
            "filename": "report.md",
            "media_type": "text/markdown",
            "content_hash": "deadbeef" * 8,
            "byte_size": 7,
        }
    ]
    with (
        patch.object(results_module, "get_run_resources", _stub_platform_resources(items)),
        patch.object(results_module, "fetch_resource_stream", _stub_fetch_stream(b"# Hello")),
    ):
        first = await results_module.capture_resources(s.id, "platform-run-1")
        second = await results_module.capture_resources(s.id, "platform-run-1")

    assert first == 1
    assert second == 0


async def test_capture_refetches_when_hash_changes(results_dir: Path):
    """A regenerated artifact (same ``resource_id``, new ``content_hash``)
    is re-downloaded and the row metadata is refreshed.

    Pre-v10 this was the bug: ``resource_id`` is derived from
    ``hash(session_id + filename)`` so a re-emitted ``final_report.md``
    keeps the same id, and the old dedup-by-id logic silently skipped
    the new bytes — users stayed stuck on the stale copy.
    """
    s = await _create_done_session(_USER_A)
    items_v1 = [
        {
            "resource_id": "rid-md",
            "role": "artifact",
            "filename": "report.md",
            "media_type": "text/markdown",
            "content_hash": "a" * 64,
            "byte_size": 7,
        }
    ]
    items_v2 = [
        {
            "resource_id": "rid-md",
            "role": "artifact",
            "filename": "report.md",
            "media_type": "text/markdown",
            "content_hash": "b" * 64,
            "byte_size": 9,
        }
    ]

    with (
        patch.object(results_module, "get_run_resources", _stub_platform_resources(items_v1)),
        patch.object(results_module, "fetch_resource_stream", _stub_fetch_stream(b"# Hello")),
    ):
        first = await results_module.capture_resources(s.id, "platform-run-1")

    with (
        patch.object(results_module, "get_run_resources", _stub_platform_resources(items_v2)),
        patch.object(results_module, "fetch_resource_stream", _stub_fetch_stream(b"# Updated")),
    ):
        second = await results_module.capture_resources(s.id, "platform-run-1")

    assert first == 1
    assert second == 1
    on_disk = results_module.result_file_path(s.id, "rid-md")
    # The bug this PR is fixing: disk bytes must reflect the LATEST
    # platform contents, not the first capture's frozen copy.
    assert on_disk.read_bytes() == b"# Updated"
    rows = await results_module.list_captured(s.id)
    assert len(rows) == 1


async def test_capture_skips_archived_session_with_existing_rows(results_dir: Path):
    """An archived session that has already been captured locally must
    not be refreshed — the user filed it; new platform content stays
    out.

    The carve-out (pre-v7 archived sessions with zero rows still get a
    one-time backfill) lives in
    ``test_capture_archived_legacy_backfill_in_integration``-style
    integration tests; this unit pins the steady-state behavior.
    """
    s = await _create_done_session(_USER_A)

    # First capture: produces the initial row + on-disk file.
    items_v1 = [
        {
            "resource_id": "rid-md",
            "role": "artifact",
            "filename": "report.md",
            "media_type": "text/markdown",
            "content_hash": "a" * 64,
            "byte_size": 7,
        }
    ]
    with (
        patch.object(results_module, "get_run_resources", _stub_platform_resources(items_v1)),
        patch.object(results_module, "fetch_resource_stream", _stub_fetch_stream(b"# Hello")),
    ):
        await results_module.capture_resources(s.id, "platform-run-1")

    # Now archive the session and try again with regenerated content.
    await sessions.update_session(s.id, is_archived=True)
    items_v2 = [
        {
            "resource_id": "rid-md",
            "role": "artifact",
            "filename": "report.md",
            "media_type": "text/markdown",
            "content_hash": "b" * 64,
            "byte_size": 9,
        }
    ]
    with (
        patch.object(results_module, "get_run_resources", _stub_platform_resources(items_v2)),
        patch.object(results_module, "fetch_resource_stream", _stub_fetch_stream(b"# Updated")),
    ):
        n = await results_module.capture_resources(s.id, "platform-run-1")

    assert n == 0
    # The on-disk file MUST stay at the pre-archive snapshot.
    on_disk = results_module.result_file_path(s.id, "rid-md")
    assert on_disk.read_bytes() == b"# Hello"


async def test_capture_refetches_when_hash_unknown(results_dir: Path):
    """When either side lacks ``content_hash`` (legacy backend row OR
    pre-schema platform response), capture re-fetches once so the row
    self-heals forward.

    Idempotency only kicks back in once both sides have agreed on a
    hash — see ``test_capture_is_idempotent_when_hash_matches``.
    """
    s = await _create_done_session(_USER_A)
    items_no_hash = [
        {
            "resource_id": "rid-md",
            "role": "artifact",
            "filename": "report.md",
            "media_type": "text/markdown",
        }
    ]
    with (
        patch.object(results_module, "get_run_resources", _stub_platform_resources(items_no_hash)),
        patch.object(results_module, "fetch_resource_stream", _stub_fetch_stream(b"# Hello")),
    ):
        first = await results_module.capture_resources(s.id, "platform-run-1")
        second = await results_module.capture_resources(s.id, "platform-run-1")

    assert first == 1
    # No hash on either side → still re-fetched. The downside (extra
    # bandwidth on each re-capture) only persists until the platform
    # deploys the schema bump and starts shipping ``content_hash``;
    # from then on the idempotent path takes over.
    assert second == 1


async def test_capture_skips_items_missing_resource_id(results_dir: Path):
    """Junk shape from platform (no resource_id) is silently filtered."""
    s = await _create_done_session(_USER_A)
    items = [
        {"role": "artifact", "filename": "no-id.md", "media_type": "text/markdown"},
        {"resource_id": "", "filename": "empty.md", "media_type": "text/markdown"},
        {
            "resource_id": "rid-ok",
            "role": "artifact",
            "filename": "ok.md",
            "media_type": "text/markdown",
        },
    ]
    with (
        patch.object(results_module, "get_run_resources", _stub_platform_resources(items)),
        patch.object(results_module, "fetch_resource_stream", _stub_fetch_stream(b"x")),
    ):
        captured = await results_module.capture_resources(s.id, "platform-run-1")

    assert captured == 1
    rows = await results_module.list_captured(s.id)
    assert [r.resource_id for r in rows] == ["rid-ok"]


async def test_capture_continues_on_per_file_404(results_dir: Path):
    """A 404 on one resource doesn't block the rest of the batch."""
    s = await _create_done_session(_USER_A)
    items = [
        {
            "resource_id": "rid-missing",
            "role": "artifact",
            "filename": "gone.md",
            "media_type": "text/markdown",
        },
        {
            "resource_id": "rid-ok",
            "role": "artifact",
            "filename": "ok.md",
            "media_type": "text/markdown",
        },
    ]

    async def fake_fetch(run_id: str, resource_id: str):
        if resource_id == "rid-missing":
            raise agent.ResourceNotFoundError("gone")

        async def gen():
            yield b"ok-bytes"

        return {"content-type": "text/markdown"}, gen()

    with (
        patch.object(results_module, "get_run_resources", _stub_platform_resources(items)),
        patch.object(results_module, "fetch_resource_stream", fake_fetch),
    ):
        captured = await results_module.capture_resources(s.id, "platform-run-1")

    assert captured == 1
    rows = await results_module.list_captured(s.id)
    assert [r.resource_id for r in rows] == ["rid-ok"]
    # The .partial scratch file should not linger after a 404.
    assert not any(p.name.startswith(".") for p in (results_dir / s.id).iterdir())


async def test_capture_tombstones_persistently_missing_resource(results_dir: Path):
    """After _GONE_TOMBSTONE_THRESHOLD consecutive 404s, a platform-side orphan
    is no longer re-fetched — stops the per-list 404 retry/log storm."""
    s = await _create_done_session(_USER_A)
    items = [
        {
            "resource_id": "rid-gone",
            "role": "artifact",
            "filename": "gone.md",
            "media_type": "text/markdown",
        },
    ]

    attempts = 0

    async def fake_fetch(run_id: str, resource_id: str):
        nonlocal attempts
        attempts += 1
        raise agent.ResourceNotFoundError("gone")

    threshold = results_module._GONE_TOMBSTONE_THRESHOLD
    with (
        patch.object(results_module, "get_run_resources", _stub_platform_resources(items)),
        patch.object(results_module, "fetch_resource_stream", fake_fetch),
    ):
        # Each of the first `threshold` lists re-attempts and 404s.
        for _ in range(threshold):
            await results_module.capture_resources(s.id, "platform-run-1")
        attempts_at_tombstone = attempts
        # Subsequent lists must skip the now-tombstoned resource entirely.
        for _ in range(3):
            await results_module.capture_resources(s.id, "platform-run-1")

    assert attempts_at_tombstone == threshold
    assert attempts == threshold, "tombstoned resource was re-fetched after threshold"
    assert await results_module.list_captured(s.id) == []


async def test_capture_miss_count_resets_on_successful_download(results_dir: Path):
    """A transient 404 that later succeeds must not carry toward a tombstone
    (preserves self-heal when the platform file comes back)."""
    s = await _create_done_session(_USER_A)
    items = [
        {
            "resource_id": "rid-flaky",
            "role": "artifact",
            "filename": "flaky.md",
            "media_type": "text/markdown",
        },
    ]

    calls = 0

    async def fake_fetch(run_id: str, resource_id: str):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise agent.ResourceNotFoundError("transient")

        async def gen():
            yield b"recovered-bytes"

        return {"content-type": "text/markdown"}, gen()

    with (
        patch.object(results_module, "get_run_resources", _stub_platform_resources(items)),
        patch.object(results_module, "fetch_resource_stream", fake_fetch),
    ):
        first = await results_module.capture_resources(s.id, "platform-run-1")  # 404, miss=1
        second = await results_module.capture_resources(
            s.id, "platform-run-1"
        )  # succeeds, miss cleared

    assert first == 0
    assert second == 1
    assert (s.id, "rid-flaky") not in results_module._resource_gone_counts
    rows = await results_module.list_captured(s.id)
    assert [r.resource_id for r in rows] == ["rid-flaky"]


async def test_capture_noop_without_run_id(results_dir: Path):
    """Calling capture with an empty run_id is a fast no-op."""
    s = await sessions.create_session(
        user_id=_USER_A,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    captured = await results_module.capture_resources(s.id, "")
    assert captured == 0
    assert await results_module.list_captured(s.id) == []


async def test_capture_swallows_platform_5xx(results_dir: Path):
    """Platform-side HTTP errors during list step → 0 captured, no crash."""
    s = await _create_done_session(_USER_A)

    async def boom(run_id: str) -> dict:
        raise httpx.ConnectError("platform unreachable")

    with patch.object(results_module, "get_run_resources", boom):
        captured = await results_module.capture_resources(s.id, "platform-run-1")

    assert captured == 0


# ---------------------------------------------------------------------------
# GET /api/sessions/{id}/resources — list endpoint
# ---------------------------------------------------------------------------


async def test_list_refreshes_changed_resource_from_platform(
    results_dir: Path,
):
    """List always re-checks the platform and pulls a regenerated deliverable.

    Regression for the 2026-06-01 stale-report incident: the SSE-done capture
    trigger can miss a regenerated report (final CSIP marker only arrived on
    the platform's retry drain → no ``is_final`` frame → ``schedule_capture``
    never fired). The read path is the backstop — every list re-diffs the
    platform's ``content_hash`` and refreshes changed bytes, so the frontend
    never stays pinned to the stale copy.
    """
    s = await _create_done_session(_USER_A)
    # Seed a stale row + file as if a prior capture had landed v1.
    (results_dir / s.id).mkdir(parents=True)
    (results_module.result_file_path(s.id, "rid-md")).write_bytes(b"# old")
    await results_module._insert_row(
        session_id=s.id,
        resource_id="rid-md",
        role="artifact",
        original_name="report.md",
        media_type="text/markdown",
        byte_size=5,
        content_hash="a" * 64,
    )
    # Platform now reports the same id with a new hash → must re-download.
    items_v2 = [
        {
            "resource_id": "rid-md",
            "role": "artifact",
            "filename": "report.md",
            "media_type": "text/markdown",
            "content_hash": "b" * 64,
            "byte_size": 9,
        }
    ]

    _override_as(_USER_A)
    with (
        patch.object(results_module, "get_run_resources", _stub_platform_resources(items_v2)),
        patch.object(results_module, "fetch_resource_stream", _stub_fetch_stream(b"# updated")),
    ):
        async with httpx.AsyncClient(
            transport=ASGITransport(app=main.app),
            base_url="http://test",
        ) as client:
            resp = await client.get(f"/api/sessions/{s.id}/resources")

    assert resp.status_code == 200
    assert len(resp.json()["resources"]) == 1
    # Disk reflects the latest platform bytes, not the frozen v1 copy.
    assert (results_module.result_file_path(s.id, "rid-md")).read_bytes() == b"# updated"


async def test_list_serves_cached_row_when_platform_unavailable(
    results_dir: Path,
):
    """Fail-soft: the always-on freshness check must not couple reads to
    platform availability — a platform 5xx degrades to serving the existing
    local mirror, never to a read failure (module-header decoupling invariant).
    """
    s = await _create_done_session(_USER_A)
    (results_dir / s.id).mkdir(parents=True)
    (results_module.result_file_path(s.id, "rid-md")).write_bytes(b"# cached")
    await results_module._insert_row(
        session_id=s.id,
        resource_id="rid-md",
        role="artifact",
        original_name="report.md",
        media_type="text/markdown",
        byte_size=8,
        content_hash="a" * 64,
    )

    async def boom(run_id: str) -> dict:
        raise httpx.ConnectError("platform down")

    _override_as(_USER_A)
    with patch.object(results_module, "get_run_resources", boom):
        async with httpx.AsyncClient(
            transport=ASGITransport(app=main.app),
            base_url="http://test",
        ) as client:
            resp = await client.get(f"/api/sessions/{s.id}/resources")

    assert resp.status_code == 200
    body = resp.json()
    assert len(body["resources"]) == 1
    assert body["resources"][0]["filename"] == "report.md"
    assert body["resources"][0]["download_url"] == (f"/api/sessions/{s.id}/resources/rid-md")


async def test_list_triggers_lazy_migration_for_done_session(
    results_dir: Path,
):
    """First GET against a done session with no rows pulls from platform."""
    s = await _create_done_session(_USER_A)
    items = [
        {
            "resource_id": "rid-md",
            "role": "artifact",
            "filename": "report.md",
            "media_type": "text/markdown",
        }
    ]

    _override_as(_USER_A)
    with (
        patch.object(results_module, "get_run_resources", _stub_platform_resources(items)),
        patch.object(results_module, "fetch_resource_stream", _stub_fetch_stream(b"# fresh")),
    ):
        async with httpx.AsyncClient(
            transport=ASGITransport(app=main.app),
            base_url="http://test",
        ) as client:
            resp = await client.get(f"/api/sessions/{s.id}/resources")

    assert resp.status_code == 200
    body = resp.json()
    assert len(body["resources"]) == 1
    # File now exists on disk.
    assert (results_module.result_file_path(s.id, "rid-md")).read_bytes() == b"# fresh"


async def test_list_captures_mid_flow_session(results_dir: Path):
    """In-flight session WITH a platform run now lazily captures on list — the
    platform registers deliverables mid-workflow (e.g. a report at the
    report-confirm gate), so a reload mid-flow must surface the file rather
    than wait for the whole workflow to finish."""
    s = await _create_owned_session(_USER_A)  # not done, has platform run
    items = [
        {
            "resource_id": "rid-md",
            "role": "final",
            "filename": "insight-report.md",
            "media_type": "text/markdown",
        }
    ]

    _override_as(_USER_A)
    with (
        patch.object(results_module, "get_run_resources", _stub_platform_resources(items)),
        patch.object(results_module, "fetch_resource_stream", _stub_fetch_stream(b"# report")),
    ):
        async with httpx.AsyncClient(
            transport=ASGITransport(app=main.app),
            base_url="http://test",
        ) as client:
            resp = await client.get(f"/api/sessions/{s.id}/resources")

    assert resp.status_code == 200
    assert [r["filename"] for r in resp.json()["resources"]] == ["insight-report.md"]


async def test_list_no_capture_without_platform_run(results_dir: Path):
    """No platform run id → nothing to capture, empty list, no platform call."""
    s = await sessions.create_session(
        user_id=_USER_A,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )  # never started a platform turn → no platform_session_id

    async def boom(run_id: str) -> dict:
        raise AssertionError("capture must not fire without a platform run")

    _override_as(_USER_A)
    with patch.object(results_module, "get_run_resources", boom):
        async with httpx.AsyncClient(
            transport=ASGITransport(app=main.app),
            base_url="http://test",
        ) as client:
            resp = await client.get(f"/api/sessions/{s.id}/resources")

    assert resp.status_code == 200
    assert resp.json()["resources"] == []


async def test_list_404_for_cross_user(results_dir: Path):
    s = await _create_done_session(_USER_A)
    _override_as(_USER_B)

    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://test",
    ) as client:
        resp = await client.get(f"/api/sessions/{s.id}/resources")

    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# GET /api/sessions/{id}/resources/{rid} — download endpoint
# ---------------------------------------------------------------------------


async def test_download_serves_captured_file_from_disk(results_dir: Path):
    s = await _create_done_session(_USER_A)
    (results_dir / s.id).mkdir(parents=True)
    (results_module.result_file_path(s.id, "rid-md")).write_bytes(b"# preview")
    await results_module._insert_row(
        session_id=s.id,
        resource_id="rid-md",
        role="artifact",
        original_name="report.md",
        media_type="text/markdown",
        byte_size=9,
    )

    _override_as(_USER_A)
    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://test",
    ) as client:
        resp = await client.get(f"/api/sessions/{s.id}/resources/rid-md")

    assert resp.status_code == 200
    assert resp.content == b"# preview"
    assert resp.headers["content-type"].startswith("text/markdown")
    cd = resp.headers["content-disposition"]
    assert cd.startswith("inline")
    assert "report.md" in cd


async def test_download_404_for_cross_user(results_dir: Path):
    s = await _create_done_session(_USER_A)
    _override_as(_USER_B)

    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://test",
    ) as client:
        resp = await client.get(f"/api/sessions/{s.id}/resources/rid-md")

    assert resp.status_code == 404


async def test_download_404_when_not_captured_and_no_run_id(results_dir: Path):
    """No run_id → no platform fetch path, so a missing rid is just 404."""
    s = await sessions.create_session(
        user_id=_USER_A,
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
    )
    _override_as(_USER_A)

    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://test",
    ) as client:
        resp = await client.get(f"/api/sessions/{s.id}/resources/rid-missing")

    assert resp.status_code == 404


async def test_download_triggers_lazy_migration_if_row_missing(
    results_dir: Path,
):
    """Hitting a download URL on a freshly-migrated session pulls + serves."""
    s = await _create_done_session(_USER_A)
    items = [
        {
            "resource_id": "rid-md",
            "role": "artifact",
            "filename": "report.md",
            "media_type": "text/markdown",
        }
    ]

    _override_as(_USER_A)
    with (
        patch.object(results_module, "get_run_resources", _stub_platform_resources(items)),
        patch.object(results_module, "fetch_resource_stream", _stub_fetch_stream(b"# late")),
    ):
        async with httpx.AsyncClient(
            transport=ASGITransport(app=main.app),
            base_url="http://test",
        ) as client:
            resp = await client.get(f"/api/sessions/{s.id}/resources/rid-md")

    assert resp.status_code == 200
    assert resp.content == b"# late"


async def test_download_502_when_row_present_but_file_missing(
    results_dir: Path,
):
    """Inconsistent state surfaces as 502 (operator-visible), not a silent 404."""
    s = await _create_done_session(_USER_A)
    await results_module._insert_row(
        session_id=s.id,
        resource_id="rid-md",
        role="artifact",
        original_name="report.md",
        media_type="text/markdown",
        byte_size=9,
    )
    # Deliberately no file on disk.
    _override_as(_USER_A)

    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://test",
    ) as client:
        resp = await client.get(f"/api/sessions/{s.id}/resources/rid-md")

    assert resp.status_code == 502


async def test_endpoint_401_without_auth(results_dir: Path):
    s = await _create_done_session(_USER_A)
    # No _override_as call, no SSO cookie.
    with patch.object(auth, "SSO_DEV_FAKE_USER_ID", 0):
        async with httpx.AsyncClient(
            transport=ASGITransport(app=main.app),
            base_url="http://test",
        ) as client:
            resp = await client.get(f"/api/sessions/{s.id}/resources/rid-md")

    assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Session-level integration: delete cleans up disk
# ---------------------------------------------------------------------------


async def test_delete_session_removes_results_dir(results_dir: Path):
    s = await _create_done_session(_USER_A)
    (results_dir / s.id).mkdir(parents=True)
    (results_module.result_file_path(s.id, "rid-md")).write_bytes(b"# bye")
    await results_module._insert_row(
        session_id=s.id,
        resource_id="rid-md",
        role="artifact",
        original_name="report.md",
        media_type="text/markdown",
        byte_size=5,
    )

    _override_as(_USER_A)
    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app),
        base_url="http://test",
    ) as client:
        resp = await client.delete(f"/api/sessions/{s.id}")

    assert resp.status_code == 204
    assert not (results_dir / s.id).exists()
    # CASCADE wiped the row too.
    assert await results_module.list_captured(s.id) == []


# ---------------------------------------------------------------------------
# GET /api/sessions/{id} — resources still NOT inlined (no platform call)
# ---------------------------------------------------------------------------


async def test_get_session_does_not_inline_resources(results_dir: Path):
    """GET /api/sessions/{id} must not trigger any resources-related work."""
    s = await _create_done_session(_USER_A)
    _override_as(_USER_A)

    async def boom_list(session_id: str):
        raise AssertionError(
            "GET /api/sessions/{id} must not call list_captured",
        )

    with patch.object(api_resources, "list_captured", boom_list):
        async with httpx.AsyncClient(
            transport=ASGITransport(app=main.app),
            base_url="http://test",
        ) as client:
            resp = await client.get(f"/api/sessions/{s.id}")

    assert resp.status_code == 200
    assert resp.json()["resources"] == []


# ---------------------------------------------------------------------------
# urls helper — unchanged, still relative
# ---------------------------------------------------------------------------


async def test_resource_download_url_helper_is_relative_path():
    from src.urls import resource_download_url

    url = resource_download_url("session-abc", "resource-xyz")
    assert url.startswith("/api/sessions/")
    assert url == "/api/sessions/session-abc/resources/resource-xyz"
    assert "platform" not in url
    assert "://" not in url


# ---------------------------------------------------------------------------
# Per-session capture lock cleanup (memory-leak fix)
# ---------------------------------------------------------------------------


async def test_remove_results_dir_drops_session_lock(monkeypatch, tmp_path):
    """``_lock_for`` creates one asyncio.Lock per session_id and used to
    keep it forever. Deleting a session must reclaim its lock so the dict
    is bounded by live sessions, not by lifetime-distinct session_ids."""
    monkeypatch.setenv("DATAVIBE_RESULTS_DIR", str(tmp_path / "results"))
    sid = "sess-lock-cleanup"

    results_module._lock_for(sid)
    assert sid in results_module._session_locks

    await results_module.remove_results_dir(sid)
    assert sid not in results_module._session_locks


async def test_remove_results_dir_idempotent_without_lock(monkeypatch, tmp_path):
    """Deleting a session that never captured (no lock entry) is a no-op,
    not a KeyError."""
    monkeypatch.setenv("DATAVIBE_RESULTS_DIR", str(tmp_path / "results"))
    # No _lock_for call → no entry. Should not raise.
    await results_module.remove_results_dir("never-captured")
    assert "never-captured" not in results_module._session_locks
