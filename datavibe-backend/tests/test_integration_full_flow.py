"""End-to-end integration tests.

Drives a session through the same HTTP surface the frontend uses, with
platform calls stubbed at the boundary (``streaming.start_stream`` /
``streaming.stream_thinking`` / ``results.get_run_resources`` /
``results.fetch_resource_stream`` / ``api_sessions.cancel_run``).

What the unit tests don't catch and this file does:

- The fire-and-forget capture spawned from the SSE done frame actually
  reaches the disk + DB before the next read endpoint is called.
- POST /messages → producer task → translator → schedule_capture →
  on-disk file → list endpoint → download endpoint composes without
  resource leaks (pubsub registry, _inflight, _pending_tasks all clean).
- Once captured, the read path is entirely free of platform calls — the
  central guarantee the post-refactor architecture promises.
- Lazy migration patches legacy sessions on first list/download.
- Delete cleans BOTH the cascade-deleted DB rows AND the on-disk
  directory; reads survive a fully-down platform after capture.

These tests are slower than the unit suite (each opens a real SSE
stream) but still finish in <2s thanks to the mocked platform.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest
from httpx import ASGITransport

from src import main, sessions, streaming
from src import results as results_module
from src.api import sessions as api_sessions
from src.models import SessionState

# tests/conftest.py forces DATAVIBE_DB to a temp file and disables the
# dev auth bypass; importing it first is how every other test in the
# suite makes ``src.*`` imports safe.
from tests.conftest import override_current_user as _override_as

_USER = 1


# ---------------------------------------------------------------------------
# Fixtures + helpers
# ---------------------------------------------------------------------------


@pytest.fixture
def results_dir(monkeypatch, tmp_path: Path) -> Path:
    """Isolated DATAVIBE_RESULTS_DIR per test (results.py re-reads the env
    on every call so monkeypatch.setenv is enough — no module reload)."""
    target = tmp_path / "results"
    monkeypatch.setenv("DATAVIBE_RESULTS_DIR", str(target))
    return target


def _parse_sse_body(body: str) -> list[tuple[str, object]]:
    """Parse an accumulated SSE stream into ``[(event, payload), ...]``.

    Robust against ``id:`` / ``retry:`` / comment lines that sse-starlette
    interleaves; only ``event:`` + ``data:`` pairs are returned. Blank line
    terminates an event.
    """
    out: list[tuple[str, object]] = []
    event_name: str | None = None
    data_lines: list[str] = []
    for raw in body.splitlines():
        if raw == "":
            if event_name is not None:
                data_str = "\n".join(data_lines)
                try:
                    payload = json.loads(data_str) if data_str else None
                except json.JSONDecodeError:
                    payload = data_str
                out.append((event_name, payload))
            event_name = None
            data_lines = []
            continue
        if raw.startswith("event:"):
            event_name = raw.split(":", 1)[1].strip()
        elif raw.startswith("data:"):
            data_lines.append(raw.split(":", 1)[1].lstrip())
        # Other line kinds (``id:``, ``retry:``, comments starting with
        # ":") are intentionally ignored.
    return out


async def _drain_pending_captures() -> None:
    """Await any fire-and-forget capture tasks scheduled by the SSE done
    handler. ``_pending_tasks`` self-drains via add_done_callback, but
    tests need the work to be settled before asserting on DB/disk."""
    pending = list(results_module._pending_tasks)
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)


def _platform_first_turn_events() -> list[tuple[str, dict]]:
    """Canonical happy-path frames for ``/start/stream``.

    Mirrors what unit-tested run_skill_streamer expects: the first frame
    carries the platform-allocated session_id, a workflow that completes
    with ``is_final=True``, one resource emission via ``warnings``, a
    clean ``summary``, then ``done``.
    """
    return [
        ("session_id", {"session_id": "platform-run-1"}),
        ("phase", {"phase": "thinking"}),
        ("text_chunk", {"text": "answering "}),
        ("text_chunk", {"text": "you"}),
        (
            "state",
            {
                "stage_id": "s1",
                "stage_label": "Stage 1",
                "gate_id": "g1",
                "gate_label": "Gate 1",
                "status": "completed",
                "user_action_required": "none",
                "is_final": True,
            },
        ),
        (
            "warnings",
            {
                "warnings": [],
                "resources": [
                    {
                        "resource_id": "rid-md",
                        "filename": "report.md",
                        "media_type": "text/markdown",
                        "role": "primary",
                    },
                ],
            },
        ),
        ("summary", {"summary": "Final answer."}),
        ("done", {}),
    ]


# ---------------------------------------------------------------------------
# 1. Full happy path: create → message → SSE → capture → reads → archive → delete
# ---------------------------------------------------------------------------


async def test_full_session_lifecycle_with_capture_on_done(
    monkeypatch,
    results_dir: Path,
):
    """Walk the entire user-visible lifecycle for a session that produces
    one report, asserting (a) reads serve from local store after capture
    and (b) delete cleans both DB rows and the on-disk mirror."""
    _override_as(_USER)

    platform_calls = {
        "start_stream": 0,
        "stream_thinking": 0,
        "get_run_resources": 0,
        "fetch_resource_stream": 0,
        "cancel_run": 0,
    }

    async def stub_start_stream(skill_name, topic, project_name, lang="zh"):
        platform_calls["start_stream"] += 1
        for evt, data in _platform_first_turn_events():
            yield {"event": evt, "data": data}

    async def stub_stream_thinking(run_id, lang="zh"):
        platform_calls["stream_thinking"] += 1
        # Empty reasoning sidecar; _consume_thinking exits cleanly.
        if False:
            yield
        return

    async def stub_get_run_resources(run_id):
        platform_calls["get_run_resources"] += 1
        return {
            "session_id": run_id,
            "resources": [
                {
                    "resource_id": "rid-md",
                    "filename": "report.md",
                    "role": "primary",
                    "media_type": "text/markdown",
                    # Stable hash so the read-path freshness check (which now runs
                    # on every list) matches the captured row and skips re-download.
                    "content_hash": "c" * 64,
                    "byte_size": 28,
                }
            ],
        }

    async def stub_fetch_resource_stream(run_id, resource_id):
        platform_calls["fetch_resource_stream"] += 1

        async def gen():
            yield b"# Final report\n\nContent here."

        return {"content-type": "text/markdown"}, gen()

    async def stub_cancel_run(run_id):
        platform_calls["cancel_run"] += 1
        return True

    monkeypatch.setattr(streaming, "start_stream", stub_start_stream)
    monkeypatch.setattr(streaming, "stream_thinking", stub_stream_thinking)
    monkeypatch.setattr(
        results_module,
        "get_run_resources",
        stub_get_run_resources,
    )
    monkeypatch.setattr(
        results_module,
        "fetch_resource_stream",
        stub_fetch_resource_stream,
    )
    monkeypatch.setattr(api_sessions, "cancel_run", stub_cancel_run)

    transport = ASGITransport(app=main.app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as client:
        # 1) Create the session
        resp = await client.post(
            "/api/sessions",
            json={"topic": "integration test"},
        )
        assert resp.status_code == 201
        session_id = resp.json()["session_id"]

        # 2) Subscribe to the SSE stream BEFORE posting the message — if
        #    we POST first the producer can finish before our subscriber
        #    is registered and we'd hang reading an empty queue.
        sse_body_chunks: list[str] = []

        async def consume_sse():
            async with client.stream(
                "GET",
                f"/api/sessions/{session_id}/stream",
                timeout=10.0,
            ) as resp:
                async for chunk in resp.aiter_text():
                    sse_body_chunks.append(chunk)

        sse_task = asyncio.create_task(consume_sse())
        # Give the SSE endpoint a tick to reach ``pubsub.subscribe`` —
        # EventSourceResponse starts its generator lazily on first ASGI
        # send, not at construction time.
        await asyncio.sleep(0.1)

        # 3) Send the first user message → spawns the first-turn producer
        resp = await client.post(
            f"/api/sessions/{session_id}/messages",
            json={"content": "hello"},
        )
        assert resp.status_code == 200
        assert resp.json()["status"] == "queued"

        # 4) Wait for the SSE stream to close on the producer's done frame
        await asyncio.wait_for(sse_task, timeout=10.0)

        # 5) Verify the SSE wire matches contract
        sse_events = _parse_sse_body("".join(sse_body_chunks))
        names = [n for n, _ in sse_events]
        assert names[-1] == "done"
        assert "session_state" in names
        assert "message" in names  # final assistant turn persisted
        assert [d for n, d in sse_events if n == "text_delta"] == [
            {"delta": "answering "},
            {"delta": "you"},
        ]

        # 6) Drain the fire-and-forget capture spawned at the done frame
        await _drain_pending_captures()

        # Capture should have cost exactly one list call + one file fetch.
        assert platform_calls["get_run_resources"] == 1
        assert platform_calls["fetch_resource_stream"] == 1

        # 7) GET /resources runs an always-on freshness check (one more
        #    get_run_resources), but the platform hash matches the captured
        #    row so nothing is re-downloaded — bytes still served from disk.
        resp = await client.get(f"/api/sessions/{session_id}/resources")
        assert resp.status_code == 200
        items = resp.json()["resources"]
        assert len(items) == 1
        assert items[0]["filename"] == "report.md"
        assert items[0]["download_url"] == (f"/api/sessions/{session_id}/resources/rid-md")
        assert platform_calls["get_run_resources"] == 2
        assert platform_calls["fetch_resource_stream"] == 1

        # 8) GET /resources/{rid} serves bytes from the on-disk mirror
        resp = await client.get(
            f"/api/sessions/{session_id}/resources/rid-md",
        )
        assert resp.status_code == 200
        assert resp.content == b"# Final report\n\nContent here."
        assert resp.headers["content-type"].startswith("text/markdown")
        cd = resp.headers["content-disposition"]
        assert cd.startswith("inline")
        assert "report.md" in cd
        assert platform_calls["fetch_resource_stream"] == 1
        # And the file genuinely exists at the layout we expect
        assert (results_dir / session_id / "rid-md").is_file()

        # 9) GET /sessions/{id} returns transcript but never inlines resources
        resp = await client.get(f"/api/sessions/{session_id}")
        assert resp.status_code == 200
        body = resp.json()
        assert body["session_id"] == session_id
        assert body["done"] is True
        assert body["resources"] == []
        assert any(m["role"] == "user" for m in body["messages"])
        assert any(m["content"] == "Final answer." for m in body["messages"])

        # 10) Archive flips, list endpoint still serves (the original bug)
        resp = await client.patch(
            f"/api/sessions/{session_id}",
            json={"is_archived": True},
        )
        assert resp.status_code == 200
        assert resp.json()["is_archived"] is True

        resp = await client.get(f"/api/sessions/{session_id}/resources")
        assert resp.status_code == 200
        assert len(resp.json()["resources"]) == 1

        # 11) Sidebar listing reflects the archive flag
        resp = await client.get("/api/sessions")
        assert resp.status_code == 200
        payload = resp.json()
        assert len(payload["sessions"]) == 1
        assert payload["sessions"][0]["is_archived"] is True

        # 12) Delete cleans DB row AND on-disk directory
        resp = await client.delete(f"/api/sessions/{session_id}")
        assert resp.status_code == 204
        assert platform_calls["cancel_run"] == 1
        assert not (results_dir / session_id).exists()
        assert await results_module.list_captured(session_id) == []
        assert (
            await sessions.get_session(
                session_id,
                user_id=_USER,
            )
            is None
        )

        # Final accounting: exactly one platform turn. get_run_resources ran
        # twice (SSE-done capture + one read-path freshness check at step 7);
        # the archived-list at step 10 short-circuits before any platform call.
        # fetch_resource_stream stayed at 1 — the freshness check matched the
        # hash and never re-downloaded.
        assert platform_calls["start_stream"] == 1
        assert platform_calls["get_run_resources"] == 2
        assert platform_calls["fetch_resource_stream"] == 1


# ---------------------------------------------------------------------------
# 2. Lazy migration: a "done" session with no captured rows backfills on
#    first hit, never again after that.
# ---------------------------------------------------------------------------


async def test_lazy_migration_for_legacy_archived_session(
    monkeypatch,
    results_dir: Path,
):
    _override_as(_USER)

    # Seed: a finished + archived session whose resources were never captured
    # (the exact shape of the legacy data this refactor was designed to heal).
    s = await sessions.create_session(
        user_id=_USER,
        topic="legacy",
        project_name="datavibe",
        skill_name="datavibe",
    )
    await sessions.update_session(s.id, platform_session_id="legacy-run-1")
    await sessions.update_session(
        s.id,
        session_state=SessionState(is_final=True, status="completed"),
    )
    await sessions.set_archive_flag(s.id, user_id=_USER, archived=True)

    calls = {"list": 0, "fetch": 0}

    async def stub_get(run_id):
        calls["list"] += 1
        return {
            "session_id": run_id,
            "resources": [
                {
                    "resource_id": "rid-legacy",
                    "filename": "old.md",
                    "role": "primary",
                    "media_type": "text/markdown",
                }
            ],
        }

    async def stub_fetch(run_id, resource_id):
        calls["fetch"] += 1

        async def gen():
            yield b"# Legacy content"

        return {"content-type": "text/markdown"}, gen()

    monkeypatch.setattr(results_module, "get_run_resources", stub_get)
    monkeypatch.setattr(results_module, "fetch_resource_stream", stub_fetch)

    transport = ASGITransport(app=main.app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as client:
        # First list triggers the lazy migration (sync inside the request)
        resp = await client.get(f"/api/sessions/{s.id}/resources")
        assert resp.status_code == 200
        assert len(resp.json()["resources"]) == 1
        assert calls == {"list": 1, "fetch": 1}

        # Second list is a pure DB read — no further platform contact
        resp = await client.get(f"/api/sessions/{s.id}/resources")
        assert resp.status_code == 200
        assert calls == {"list": 1, "fetch": 1}

        # Download also reads from disk; no extra platform contact
        resp = await client.get(
            f"/api/sessions/{s.id}/resources/rid-legacy",
        )
        assert resp.status_code == 200
        assert resp.content == b"# Legacy content"
        assert calls == {"list": 1, "fetch": 1}

        # File landed on disk under the configured results dir
        assert (results_dir / s.id / "rid-legacy").read_bytes() == (b"# Legacy content")


# ---------------------------------------------------------------------------
# 3. Reads survive a fully-down platform once data is captured.
# ---------------------------------------------------------------------------


async def test_reads_survive_platform_outage_after_capture(
    monkeypatch,
    results_dir: Path,
):
    """Captured rows + on-disk bytes mean list/download/delete keep working
    when the platform is unreachable. This is the load-bearing reason for
    the whole refactor — reads must never depend on platform availability."""
    _override_as(_USER)

    s = await sessions.create_session(
        user_id=_USER,
        topic="cached",
        project_name="datavibe",
        skill_name="datavibe",
    )
    await sessions.update_session(s.id, platform_session_id="run-cached")
    await sessions.update_session(
        s.id,
        session_state=SessionState(is_final=True, status="completed"),
    )

    # Pre-seed the local mirror as if a prior capture had succeeded.
    (results_dir / s.id).mkdir(parents=True)
    (results_dir / s.id / "rid-cached").write_bytes(b"# cached payload")
    await results_module._insert_row(
        session_id=s.id,
        resource_id="rid-cached",
        role="primary",
        original_name="cached.md",
        media_type="text/markdown",
        byte_size=16,
    )

    async def boom(*args, **kwargs):
        raise httpx.ConnectError("platform down")

    monkeypatch.setattr(results_module, "get_run_resources", boom)
    monkeypatch.setattr(results_module, "fetch_resource_stream", boom)
    monkeypatch.setattr(api_sessions, "cancel_run", boom)

    transport = ASGITransport(app=main.app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as client:
        # List: served from DB
        resp = await client.get(f"/api/sessions/{s.id}/resources")
        assert resp.status_code == 200
        items = resp.json()["resources"]
        assert items[0]["filename"] == "cached.md"

        # Download: served from disk
        resp = await client.get(f"/api/sessions/{s.id}/resources/rid-cached")
        assert resp.status_code == 200
        assert resp.content == b"# cached payload"

        # Delete: cancel_run blows up internally but is swallowed — DB row
        # + disk dir still get cleaned up.
        resp = await client.delete(f"/api/sessions/{s.id}")
        assert resp.status_code == 204
        assert not (results_dir / s.id).exists()
        assert await results_module.list_captured(s.id) == []
