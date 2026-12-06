"""End-to-end runner orchestration with the SDK client mocked."""

import asyncio
from typing import Any
from unittest.mock import AsyncMock

import pytest

import config as platform_config
from api import runner, sessions
from api.runner import (
    batch as runner_batch,
)
from api.runner import outputs_retry as runner_outputs_retry
from api.runner import (
    workspace as runner_workspace,
)
from tests.unit.api.conftest import make_stub_provision_workspace, stub_skill_md

# ---------------------------------------------------------------------------
# Fake SDK client — connect/disconnect counted, query recorded.
# ---------------------------------------------------------------------------


class _FakeClient:
    instances: list["_FakeClient"] = []

    def __init__(self, options: Any = None):
        self.options = options
        self.connected = False
        self.disconnected = False
        self.queries: list[str] = []
        _FakeClient.instances.append(self)

    async def connect(self):
        self.connected = True

    async def disconnect(self):
        self.disconnected = True

    async def query(self, prompt: str):
        self.queries.append(prompt)

    interrupt_calls: int = 0
    interrupt_raises: Exception | None = None

    async def interrupt(self):
        type(self).interrupt_calls += 1
        if type(self).interrupt_raises is not None:
            raise type(self).interrupt_raises

    def receive_response(self):
        raise NotImplementedError


@pytest.fixture(autouse=True)
def _reset_fake_clients():
    _FakeClient.instances.clear()
    _FakeClient.interrupt_calls = 0
    _FakeClient.interrupt_raises = None
    runner._pool.clear()
    runner._pool_last_use.clear()
    runner._in_use.clear()
    yield
    _FakeClient.instances.clear()
    runner._pool.clear()
    runner._pool_last_use.clear()
    runner._in_use.clear()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _patch_run_dependencies(monkeypatch, *, collect_result: dict, project_root):
    """Patch the SDK client + collect_turn so runner.run_skill is hermetic."""
    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)

    async def _fake_collect(
        client, catalog, *, timeout, allow_retry=True, on_sdk_session_id=None
    ):
        return collect_result

    monkeypatch.setattr(runner_outputs_retry, "collect_turn", _fake_collect)
    monkeypatch.setattr(
        runner_workspace,
        "provision_workspace",
        make_stub_provision_workspace(project_root),
    )


# ---------------------------------------------------------------------------
# run_skill
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_run_skill_persists_session_and_sdk_mapping(monkeypatch, tmp_path):
    collect_result = {
        "message": "ok",
        "skill_loaded": True,
        "sdk_session_id": "sdk-abc",
        "session_state": {"status": "in_progress", "stage_id": "s1"},
        "done": False,
        "duration_ms": 12,
        "cost_usd": 0.001,
    }
    _patch_run_dependencies(
        monkeypatch, collect_result=collect_result, project_root=tmp_path
    )

    sid = sessions.new_session_id()
    result = await runner.run_skill(
        session_id=sid,
        skill_name="demo",
        topic="research X",
        project_name="datavibe",
    )

    assert result["session_id"] == sid
    assert sessions.get_sdk_session(sid) == "sdk-abc"
    meta = sessions.get(sid)
    assert meta is not None
    assert meta["skill_name"] == "demo"
    assert meta["project_name"] == "datavibe"
    assert meta["status"] == "active"


@pytest.mark.asyncio
async def test_run_skill_marks_completed_status_when_done(
    monkeypatch, tmp_path, tmp_results_dir
):
    collect_result = {
        "message": "report.md is ready.",
        "skill_loaded": True,
        "sdk_session_id": "sdk-abc",
        "session_state": {"status": "completed", "stage_id": "final"},
        "done": True,
        "duration_ms": 30,
        "cost_usd": 0.002,
    }
    _patch_run_dependencies(
        monkeypatch, collect_result=collect_result, project_root=tmp_path
    )

    # Disable LLM summary call so the test stays hermetic.
    monkeypatch.setattr(
        runner_batch, "generate_clean_summary", AsyncMock(return_value="summary text")
    )

    sid = sessions.new_session_id()
    result = await runner.run_skill(
        session_id=sid,
        skill_name="demo",
        topic="x",
        project_name="datavibe",
    )

    assert result["done"] is True
    assert result["message"] == "summary text"
    assert sessions.get(sid)["status"] == "completed"  # type: ignore[index]


@pytest.mark.asyncio
async def test_run_skill_finalizes_resources_even_when_message_empty(
    monkeypatch, tmp_path, tmp_results_dir
):
    """Regression: marker-only completion (empty message) must still register
    declared outputs that the skill wrote to ``workspace/output/``.

    Manifest-driven semantics: only files declared in ``csip.outputs`` and
    actually present under ``workspace/output/<name>`` are collected. The
    skill's ``status=completed`` body can be empty — registration runs
    regardless because it's driven by the manifest, not the prose.
    """
    collect_result = {
        "message": "",  # ← empty body, marker-only turn
        "skill_loaded": True,
        "sdk_session_id": "sdk-empty",
        "session_state": {"status": "completed", "stage_id": "final_report"},
        "done": True,
        "duration_ms": 5,
        "cost_usd": 0.001,
    }

    sid = sessions.new_session_id()
    workspace = tmp_path / sid / "workspace"
    skill_dir = workspace / ".claude" / "skills" / "demo"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        """---
name: demo
description: test fixture
csip:
  mode: conversation
  stages:
    - id: final_report
      label: Final
  outputs:
    - name: final_report.md
      type: text/markdown
      required: true
    - name: report.html
      type: text/html
      required: true
---

# Demo skill body
""",
        encoding="utf-8",
    )

    output_dir = workspace / "output"
    output_dir.mkdir(parents=True)
    (output_dir / "final_report.md").write_text(
        "# 最终报告\n详细内容。",
        encoding="utf-8",
    )
    (output_dir / "report.html").write_text("<html></html>", encoding="utf-8")

    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(
        runner_workspace,
        "provision_workspace",
        lambda sid, project: stub_skill_md(workspace),
    )

    async def _fake_collect(
        client, catalog, *, timeout, allow_retry=True, on_sdk_session_id=None
    ):
        return collect_result

    monkeypatch.setattr(runner_outputs_retry, "collect_turn", _fake_collect)
    monkeypatch.setattr(
        runner_batch, "generate_clean_summary", AsyncMock(return_value="ignored")
    )

    result = await runner.run_skill(
        session_id=sid,
        skill_name="demo",
        topic="x",
        project_name="datavibe",
    )

    resources = result.get("resources") or []
    filenames = sorted(r["filename"] for r in resources)
    assert filenames == ["final_report.md", "report.html"], (
        f"manifest-declared outputs not registered. resources: {resources}"
    )
    assert result.get("message"), "fallback message should be non-empty"
    assert "完成" in result["message"]


def _write_skill_with_outputs(workspace, *, outputs_block: str) -> None:
    skill_dir = workspace / ".claude" / "skills" / "demo"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\n"
        "name: demo\n"
        "description: test fixture\n"
        "csip:\n"
        "  mode: conversation\n"
        "  stages:\n"
        "    - id: final\n"
        "      label: Final\n"
        f"  outputs:\n{outputs_block}"
        "---\n\n# body\n",
        encoding="utf-8",
    )


@pytest.mark.asyncio
async def test_run_skill_retries_once_when_required_output_missing(
    monkeypatch, tmp_path, tmp_results_dir
):
    """First turn declares done with required output absent → platform issues
    one retry prompt; on retry the LLM writes the file and the response
    surfaces no warnings."""
    sid = sessions.new_session_id()
    workspace = tmp_path / sid / "workspace"
    workspace.mkdir(parents=True)
    _write_skill_with_outputs(
        workspace,
        outputs_block="    - name: final_report.md\n      type: text/markdown\n",
    )
    (workspace / "output").mkdir(parents=True)

    turns = iter(
        [
            {  # first turn — done but file missing
                "message": "ready",
                "skill_loaded": True,
                "sdk_session_id": "sdk-1",
                "session_state": {"status": "completed", "stage_id": "final"},
                "done": True,
                "duration_ms": 10,
                "cost_usd": 0.001,
            },
            {  # retry turn — assistant writes the file then acknowledges
                "message": "wrote it",
                "skill_loaded": True,
                "sdk_session_id": "sdk-1",
                "session_state": {"status": "completed", "stage_id": "final"},
                "done": True,
                "duration_ms": 5,
                "cost_usd": 0.0005,
            },
        ]
    )

    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(
        runner_workspace, "provision_workspace", lambda s, p: stub_skill_md(workspace)
    )
    monkeypatch.setattr(
        runner_batch, "generate_clean_summary", AsyncMock(return_value="summary")
    )

    call_count = {"n": 0}

    async def _fake_collect(
        client, catalog, *, timeout, allow_retry=True, on_sdk_session_id=None
    ):
        call_count["n"] += 1
        # Side-effect: between the first turn (which "completed" but with the
        # file missing) and the second collect, the assistant writes the file.
        if call_count["n"] == 2:
            (workspace / "output" / "final_report.md").write_text(
                "# final", encoding="utf-8"
            )
        return next(turns)

    monkeypatch.setattr(runner_outputs_retry, "collect_turn", _fake_collect)

    result = await runner.run_skill(
        session_id=sid,
        skill_name="demo",
        topic="x",
        project_name="datavibe",
    )

    assert call_count["n"] == 2, "expected exactly one retry collect"
    assert result.get("warnings") == []
    filenames = sorted(r["filename"] for r in result["resources"])
    assert filenames == ["final_report.md"]


@pytest.mark.asyncio
async def test_run_skill_retries_in_conversation_when_output_empty(
    monkeypatch, tmp_path, tmp_results_dir
):
    """Format issue (empty file) triggers the same conversational retry as
    missing files — the LLM gets a `[平台校验]` nudge on the same SDK
    session and overwrites the empty file with real content."""
    sid = sessions.new_session_id()
    workspace = tmp_path / sid / "workspace"
    workspace.mkdir(parents=True)
    _write_skill_with_outputs(
        workspace,
        outputs_block="    - name: final_report.md\n      type: text/markdown\n",
    )
    out_dir = workspace / "output"
    out_dir.mkdir(parents=True)
    # Pre-populate an EMPTY file — exists but format_issue=empty.
    (out_dir / "final_report.md").write_text("", encoding="utf-8")

    completed_turn = {
        "message": "ready",
        "skill_loaded": True,
        "sdk_session_id": "sdk-1",
        "session_state": {"status": "completed", "stage_id": "final"},
        "done": True,
        "duration_ms": 10,
        "cost_usd": 0.001,
    }

    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(
        runner_workspace, "provision_workspace", lambda s, p: stub_skill_md(workspace)
    )
    monkeypatch.setattr(
        runner_batch, "generate_clean_summary", AsyncMock(return_value="summary")
    )

    call_count = {"n": 0}

    async def _fake_collect(
        client, catalog, *, timeout, allow_retry=True, on_sdk_session_id=None
    ):
        call_count["n"] += 1
        if call_count["n"] == 2:
            # Retry round: assistant overwrites the empty file with real content.
            (out_dir / "final_report.md").write_text("# real report", encoding="utf-8")
        return completed_turn

    monkeypatch.setattr(runner_outputs_retry, "collect_turn", _fake_collect)

    result = await runner.run_skill(
        session_id=sid,
        skill_name="demo",
        topic="x",
        project_name="datavibe",
    )

    assert call_count["n"] == 2, "platform should re-collect once after the retry nudge"
    # The retry happened inside _run_turn (same SDK session), and on success
    # there should be no warning surfaced to the client.
    assert result.get("warnings") == []
    filenames = sorted(r["filename"] for r in result["resources"])
    assert filenames == ["final_report.md"]


@pytest.mark.asyncio
async def test_run_skill_retry_uses_same_pooled_client(
    monkeypatch, tmp_path, tmp_results_dir
):
    """Conversational retry must reuse the existing SDK client — that's the
    contract that puts the corrective prompt in the same conversation, not
    a new one. Asserts the cached client receives a second ``query`` call."""
    sid = sessions.new_session_id()
    workspace = tmp_path / sid / "workspace"
    workspace.mkdir(parents=True)
    _write_skill_with_outputs(
        workspace,
        outputs_block="    - name: final_report.md\n      type: text/markdown\n",
    )
    (workspace / "output").mkdir(parents=True)

    completed_turn = {
        "message": "ready",
        "skill_loaded": True,
        "sdk_session_id": "sdk-1",
        "session_state": {"status": "completed", "stage_id": "final"},
        "done": True,
        "duration_ms": 10,
        "cost_usd": 0.001,
    }

    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(
        runner_workspace, "provision_workspace", lambda s, p: stub_skill_md(workspace)
    )
    monkeypatch.setattr(
        runner_batch, "generate_clean_summary", AsyncMock(return_value="summary")
    )

    async def _fake_collect(
        client, catalog, *, timeout, allow_retry=True, on_sdk_session_id=None
    ):
        # Second call writes the file so retry succeeds.
        if len(client.queries) == 2:
            (workspace / "output" / "final_report.md").write_text(
                "# ok", encoding="utf-8"
            )
        return completed_turn

    monkeypatch.setattr(runner_outputs_retry, "collect_turn", _fake_collect)

    await runner.run_skill(
        session_id=sid,
        skill_name="demo",
        topic="x",
        project_name="datavibe",
    )

    # Exactly one client was instantiated (no second connect for the retry)
    # and it received TWO ``query`` calls — the original prompt and the
    # ``[平台校验]`` corrective prompt.
    assert len(_FakeClient.instances) == 1
    queries = _FakeClient.instances[0].queries
    assert len(queries) == 2
    assert "[平台校验]" in queries[1]
    assert "final_report.md" in queries[1]


@pytest.mark.asyncio
async def test_run_skill_blocks_when_required_output_still_missing_after_retry(
    monkeypatch, tmp_path, tmp_results_dir
):
    """If the one nudge doesn't produce the required file either, the platform
    must NOT lock the workflow as complete — that false-complete strands the
    user with no ``role=final`` deliverable (no report, no PPT button). The
    turn is demoted to a blocked, non-final state so the conversation stays
    open and the user can re-prompt. Still exactly one retry (no auto-loop)."""
    sid = sessions.new_session_id()
    workspace = tmp_path / sid / "workspace"
    workspace.mkdir(parents=True)
    _write_skill_with_outputs(
        workspace,
        outputs_block="    - name: final_report.md\n      type: text/markdown\n",
    )
    (workspace / "output").mkdir(parents=True)

    completed_turn = {
        "message": "ready",
        "skill_loaded": True,
        "sdk_session_id": "sdk-1",
        "session_state": {"status": "completed", "stage_id": "final"},
        "done": True,
        "duration_ms": 10,
        "cost_usd": 0.001,
    }

    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(
        runner_workspace, "provision_workspace", lambda s, p: stub_skill_md(workspace)
    )
    monkeypatch.setattr(
        runner_batch, "generate_clean_summary", AsyncMock(return_value="summary")
    )

    call_count = {"n": 0}

    async def _fake_collect(
        client, catalog, *, timeout, allow_retry=True, on_sdk_session_id=None
    ):
        call_count["n"] += 1
        # File never gets written, even on retry.
        return completed_turn

    monkeypatch.setattr(runner_outputs_retry, "collect_turn", _fake_collect)

    result = await runner.run_skill(
        session_id=sid,
        skill_name="demo",
        topic="x",
        project_name="datavibe",
    )

    assert call_count["n"] == 2, "platform should retry exactly once (no auto-loop)"
    assert result["done"] is False, (
        "must not complete while a required output is missing"
    )
    assert result["session_state"]["status"] == "blocked"
    assert result["session_state"]["is_final"] is False
    assert "final_report.md" in result["session_state"]["blocking_reason"]
    assert "missing_required_output:final_report.md" in result.get("warnings", [])


@pytest.mark.asyncio
async def test_run_skill_blocks_when_stage_output_missing_at_gate(
    monkeypatch, tmp_path, tmp_results_dir
):
    """Per-step gate guard (batch path): a turn pausing at step1's gate without
    that stage's declared file demotes to blocked — the intermediate artifact
    can't slip past its step narrated only in chat. No retry (a gate hands back
    to the user regardless), unlike the terminal path's one-nudge."""
    sid = sessions.new_session_id()
    workspace = tmp_path / sid / "workspace"
    skill_dir = workspace / ".claude" / "skills" / "demo"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\n"
        "name: demo\n"
        "description: test fixture\n"
        "csip:\n"
        "  mode: conversation\n"
        "  stages:\n"
        "    - id: step1\n"
        "      label: One\n"
        "      gate: { id: gate_step1, kind: provide_info }\n"
        "  outputs:\n"
        "    - name: step1-map.html\n"
        "      type: text/html\n"
        "      stage: step1\n"
        "---\n\n# body\n",
        encoding="utf-8",
    )
    (workspace / "output").mkdir(parents=True)

    gate_turn = {
        "message": "Step 1 done, pick next",
        "skill_loaded": True,
        "sdk_session_id": "sdk-1",
        "session_state": {
            "status": "waiting_for_input",
            "stage_id": "step1",
            "gate_id": "gate_step1",
            "is_final": False,
        },
        "done": False,
        "duration_ms": 10,
        "cost_usd": 0.001,
    }

    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(
        runner_workspace, "provision_workspace", lambda s, p: stub_skill_md(workspace)
    )
    monkeypatch.setattr(
        runner_batch, "generate_clean_summary", AsyncMock(return_value="summary")
    )

    call_count = {"n": 0}

    async def _fake_collect(
        client, catalog, *, timeout, allow_retry=True, on_sdk_session_id=None
    ):
        call_count["n"] += 1
        return gate_turn

    monkeypatch.setattr(runner_outputs_retry, "collect_turn", _fake_collect)

    result = await runner.run_skill(
        session_id=sid,
        skill_name="demo",
        topic="x",
        project_name="datavibe",
    )

    assert call_count["n"] == 1, (
        "per-gate guard does not nudge (a gate hands back regardless)"
    )
    assert result["done"] is False
    assert result["session_state"]["status"] == "blocked"
    assert "step1-map.html" in result["session_state"]["blocking_reason"]
    assert "missing_stage_output:step1-map.html" in result.get("warnings", [])


@pytest.mark.asyncio
async def test_run_skill_disconnects_client_even_on_collect_failure(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(
        runner_workspace, "provision_workspace", make_stub_provision_workspace(tmp_path)
    )

    async def _boom(*args, **kwargs):
        raise RuntimeError("collect failed")

    monkeypatch.setattr(runner_outputs_retry, "collect_turn", _boom)
    sid = sessions.new_session_id()
    with pytest.raises(RuntimeError, match="collect failed"):
        await runner.run_skill(
            session_id=sid,
            skill_name="demo",
            topic="x",
            project_name="datavibe",
        )

    assert _FakeClient.instances, "SDK client was never instantiated"
    assert _FakeClient.instances[-1].disconnected is True


@pytest.mark.asyncio
async def test_run_skill_warns_when_sdk_session_id_missing(monkeypatch, tmp_path):
    collect_result = {
        "message": "ok",
        "skill_loaded": False,
        "sdk_session_id": None,  # SDK never produced one
        "session_state": {"status": "in_progress"},
        "done": False,
        "duration_ms": 10,
        "cost_usd": 0.0,
    }
    _patch_run_dependencies(
        monkeypatch, collect_result=collect_result, project_root=tmp_path
    )
    sid = sessions.new_session_id()
    await runner.run_skill(
        session_id=sid, skill_name="demo", topic="x", project_name="datavibe"
    )
    # Mapping must NOT be written when SDK didn't return a session id.
    assert sessions.get_sdk_session(sid) is None


# ---------------------------------------------------------------------------
# chat
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_chat_raises_when_session_unknown():
    with pytest.raises(ValueError, match="Session not found"):
        await runner.chat(session_id="missing", feedback="hi")


@pytest.mark.asyncio
async def test_chat_raises_when_sdk_session_unbound(monkeypatch, tmp_path):
    """A session that started but never produced an SDK session_id can't be resumed."""
    sid = sessions.new_session_id()
    await sessions.upsert(
        sid,
        {
            "skill_name": "demo",
            "project_name": "datavibe",
            "model": None,
            "workspace_dir": str(tmp_path / sid),
        },
    )
    with pytest.raises(ValueError, match="no SDK resume id"):
        await runner.chat(session_id=sid, feedback="hi")


@pytest.mark.asyncio
async def test_chat_uses_stored_workspace(monkeypatch, tmp_path):
    sid = sessions.new_session_id()
    workspace = tmp_path / sid
    workspace.mkdir(parents=True)
    await sessions.upsert(
        sid,
        {
            "skill_name": "demo",
            "project_name": "datavibe",
            "model": None,
            "workspace_dir": str(workspace),
        },
    )
    await sessions.bind_sdk_session(sid, "sdk-xyz")

    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)

    captured: dict = {}

    async def _capture(
        client, catalog, *, timeout, allow_retry=True, on_sdk_session_id=None
    ):
        captured["client_options"] = client.options
        return {
            "message": "ok",
            "skill_loaded": False,
            "sdk_session_id": "sdk-xyz",
            "session_state": {"status": "in_progress"},
            "done": False,
            "duration_ms": 10,
            "cost_usd": 0.0,
        }

    monkeypatch.setattr(runner_outputs_retry, "collect_turn", _capture)
    await runner.chat(session_id=sid, feedback="continue")

    options = captured["client_options"]
    assert options.cwd == str(workspace)
    assert options.resume == "sdk-xyz"


def test_build_resume_nudge_anchors_on_committed_state():
    """A structured prior state is injected as a localisation anchor."""
    nudge = runner._build_resume_nudge(
        {
            "status": "waiting_for_confirmation",
            "stage_id": "research_outline",
            "gate_id": "gate_summary",
        },
    )
    assert "interrupted by a platform restart" in nudge
    assert "stage=research_outline" in nudge
    assert "status=waiting_for_confirmation" in nudge
    assert "gate=gate_summary" in nudge
    assert "[STATE: ...]" in nudge


def test_build_resume_nudge_degrades_without_structured_state():
    """No/unstructured state → anchor clause omitted, no noise injected."""
    for state in (
        None,
        {},
        {"status": "unstructured", "stage_id": None, "gate_id": None},
    ):
        nudge = runner._build_resume_nudge(state)
        assert "last committed workflow state" not in nudge
        assert "status=unstructured" not in nudge
        assert "stage=None" not in nudge
        # Base instruction is always present.
        assert "interrupted by a platform restart" in nudge
        assert "[STATE: ...]" in nudge


@pytest.mark.asyncio
async def test_resume_orphaned_turns_caps_fan_out_concurrency(monkeypatch, tmp_path):
    """Boot resume never runs more than RESUME_CONCURRENCY turns at once, even
    with more orphans than the cap — the rest queue behind the semaphore."""
    cap = 2
    monkeypatch.setattr(runner, "_RESUME_CONCURRENCY", cap)

    sids = []
    for _ in range(5):
        sid = sessions.new_session_id()
        await sessions.upsert(sid, {"skill_name": "demo", "project_name": "datavibe"})
        await sessions.bind_sdk_session(sid, f"sdk-{sid}")
        sids.append(sid)

    live = 0
    peak = 0
    release = asyncio.Event()

    async def _fake_chat_task(session_id, feedback):
        nonlocal live, peak
        live += 1
        peak = max(peak, live)
        # Hold the slot until the test lets the whole cohort drain, so peak
        # concurrency reflects the gate width rather than scheduling luck.
        await release.wait()
        live -= 1

    monkeypatch.setattr(runner, "_async_chat_task", _fake_chat_task)

    n = await runner.resume_orphaned_turns(sids)
    assert n == 5  # all scheduled + registered up front
    # Let the gated cohort fill the semaphore; bounded spin so the assertion
    # doesn't ride on a single scheduler tick.
    for _ in range(20):
        if live >= cap:
            break
        await asyncio.sleep(0)
    # The semaphore caps live turns at `cap` even though 5 orphans are queued.
    assert live == cap, f"expected exactly {cap} concurrent resumes, saw {live}"
    assert peak == cap
    release.set()
    await asyncio.gather(*(sessions._tasks[s] for s in sids))


@pytest.mark.asyncio
async def test_resume_orphaned_turns_reenqueues_with_nudge(monkeypatch, tmp_path):
    """resume_orphaned_turns re-enqueues a continuation with the resume nudge
    and bumps the per-session attempt counter (crash-loop cap input)."""
    sid = sessions.new_session_id()
    await sessions.upsert(
        sid,
        {
            "skill_name": "demo",
            "project_name": "datavibe",
            "workspace_dir": str(tmp_path / sid),
        },
    )
    await sessions.bind_sdk_session(sid, "sdk-xyz")

    seen: list = []

    async def _fake_chat_task(session_id, feedback):
        seen.append((session_id, feedback))

    monkeypatch.setattr(runner, "_async_chat_task", _fake_chat_task)

    n = await runner.resume_orphaned_turns([sid])
    assert n == 1

    task = sessions._tasks.get(sid)
    assert task is not None
    task_result = await task
    assert task_result is None
    # No prior session_state on this session → nudge degrades to the base form.
    assert seen == [(sid, runner._build_resume_nudge(None))]

    with sessions._connect() as conn:
        row = conn.execute(
            "SELECT turn_resume_attempts FROM sessions WHERE session_id=?",
            (sid,),
        ).fetchone()
    assert row["turn_resume_attempts"] == 1


@pytest.mark.asyncio
async def test_restart_resume_end_to_end(monkeypatch, tmp_path):
    """End-to-end (hermetic SDK): a mid-flight async task survives a simulated
    restart — reconcile flags it resumable, resume_orphaned_turns re-drives it
    through the REAL chat() path with a state-anchored nudge, and it reaches a
    terminal DONE. This is the full restart-recovery sequence app.py lifespan
    runs, minus the live Claude subprocess.
    """
    # 1. A session that already committed ≥1 turn before the "restart": bound
    #    sdk_session_id + a committed CSIP state + turn_status=running.
    sid = sessions.new_session_id()
    workspace = tmp_path / sid
    stub_skill_md(workspace, skill_name="demo")
    await sessions.upsert(
        sid,
        {
            "skill_name": "demo",
            "project_name": "datavibe",
            "workspace_dir": str(workspace),
            "session_state": {
                "status": "waiting_for_confirmation",
                "stage_id": "research_outline",
                "gate_id": "gate_summary",
            },
        },
    )
    await sessions.bind_sdk_session(sid, "sdk-mid")
    await sessions.set_turn_status(sid, sessions.TurnStatus.RUNNING)

    # 2. Simulate restart: the in-memory async snapshot + task registry are gone
    #    (module-level dicts don't survive a process restart).
    sessions._turn_status.clear()
    sessions._tasks.clear()

    # 3. Hermetic SDK: capture the prompt the resumed turn sends; return a
    #    terminal DONE so the resumed turn "finishes" the work.
    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)

    async def _fake_collect(
        client, catalog, *, timeout, allow_retry=True, on_sdk_session_id=None
    ):
        return {
            "message": "resumed and finished",
            "skill_loaded": True,
            "sdk_session_id": "sdk-mid",
            "session_state": {"status": "completed", "stage_id": "final_report"},
            "done": True,
            "duration_ms": 5,
            "cost_usd": 0.0,
        }

    monkeypatch.setattr(runner_outputs_retry, "collect_turn", _fake_collect)

    # 4. Drive the lifespan restart-recovery sequence.
    resumable = await sessions.reconcile_orphaned_turns(
        runner._ASYNC_RESUME_MAX_ATTEMPTS
    )
    assert resumable == [sid]  # flagged resumable (has sdk_session_id), not errored
    resumed = await runner.resume_orphaned_turns(resumable)
    assert resumed == 1
    await sessions._tasks[sid]  # let the resumed task run to completion

    # 5a. The resumed turn went through the real chat() path and sent the
    #     state-anchored resume nudge to the SDK (``_run_turn`` appends the
    #     marker reanchor, so assert containment, not equality).
    assert _FakeClient.instances, "no SDK client was created on resume"
    sent = "\n".join(q for c in _FakeClient.instances for q in c.queries)
    assert "interrupted by a platform restart" in sent
    assert "stage=research_outline" in sent  # anchored to the committed state
    assert "gate=gate_summary" in sent

    # 5b. Seamless from the client's view: it polls and lands on a terminal DONE.
    st = sessions.get_turn_status(sid)
    assert st is not None and st["status"] == "done"

    # 5c. Attempt counter bumped (crash-loop accounting input).
    with sessions._connect() as conn:
        row = conn.execute(
            "SELECT turn_resume_attempts FROM sessions WHERE session_id=?",
            (sid,),
        ).fetchone()
    assert row["turn_resume_attempts"] == 1


@pytest.mark.asyncio
async def test_resume_registers_inflight_so_reconnect_conflicts(monkeypatch, tmp_path):
    """After a restart auto-resume, the resumed turn is registered in the
    in-flight registry, so a client reconnecting during the resume window is
    told the session is busy (conflict → 409 → poll) instead of racing a SECOND
    turn on the same sdk session. Covers BOTH reconnect paths: /chat (same
    registry) and /chat/stream (cross-type guard)."""
    sid = sessions.new_session_id()
    await sessions.upsert(
        sid,
        {
            "skill_name": "demo",
            "project_name": "datavibe",
            "workspace_dir": str(tmp_path / sid),
        },
    )
    await sessions.bind_sdk_session(sid, "sdk-mid")
    await sessions.set_turn_status(sid, sessions.TurnStatus.RUNNING)
    # Simulate restart: in-memory task/status + inflight registries wiped.
    sessions._turn_status.clear()
    sessions._tasks.clear()
    runner.inflight.reset_for_tests()

    blocker = asyncio.Event()

    async def _blocking_chat_task(session_id, feedback):
        await blocker.wait()  # keep the resumed turn in flight while we probe

    monkeypatch.setattr(runner, "_async_chat_task", _blocking_chat_task)

    resumable = await sessions.reconcile_orphaned_turns(
        runner._ASYNC_RESUME_MAX_ATTEMPTS
    )
    assert resumable == [sid]
    await runner.resume_orphaned_turns(resumable)

    # The resumed turn now holds the in-flight slot.
    assert runner.inflight.get(sid) is not None, "resume must register in-flight"

    # /chat reconnect with a (different) user prompt → conflict, factory unran.
    verdict, _ = await runner.inflight.acquire(
        sid,
        runner.inflight.fingerprint("a user message"),
        lambda: pytest.fail("must NOT start a second /chat turn during resume"),
    )
    assert verdict == "conflict"

    # /chat/stream reconnect → conflict via the cross-type guard.
    sverdict, _ = await runner.inflight.acquire_stream(
        sid,
        runner.inflight.fingerprint("a user message"),
        lambda: pytest.fail("must NOT start a second stream turn during resume"),
    )
    assert sverdict == "conflict"

    blocker.set()
    task = sessions._tasks.get(sid)
    if task is not None:
        task_result = await task
        assert task_result is None


# ---------------------------------------------------------------------------
# Async wrappers
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_start_async_lifecycle_completes(monkeypatch, tmp_path):
    monkeypatch.setattr(
        runner,
        "run_skill",
        AsyncMock(
            return_value={
                "session_id": "ignored",
                "message": "done",
                "done": True,
                "session_state": {"status": "completed"},
            }
        ),
    )
    sid = await runner.start_async(
        skill_name="demo", topic="x", project_name="datavibe"
    )
    # Wait for the background task to finish.
    for _ in range(50):
        await asyncio.sleep(0.01)
        status = sessions.get_turn_status(sid)
        if status and status["status"] == sessions.TurnStatus.DONE.value:
            break
    final = sessions.get_turn_status(sid)
    assert final is not None
    assert final["status"] == "done"
    assert final["result"]["done"] is True


@pytest.mark.asyncio
async def test_start_async_records_error_on_exception(monkeypatch):
    async def _boom(**kwargs):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(runner, "run_skill", _boom)
    sid = await runner.start_async(
        skill_name="demo", topic="x", project_name="datavibe"
    )
    for _ in range(50):
        await asyncio.sleep(0.01)
        status = sessions.get_turn_status(sid)
        if status and status["status"] == sessions.TurnStatus.ERROR.value:
            break
    final = sessions.get_turn_status(sid)
    assert final is not None
    assert final["status"] == "error"
    # Unclassified (RuntimeError) → masked generic message; the raw exception
    # text must NOT leak into the polled status (it's logged server-side via
    # [async-task-failed]). error_code is None (unclassifiable).
    assert "kaboom" not in (final.get("error") or "")
    assert final["error"] == "Service temporarily unavailable. Please retry."
    assert final.get("error_code") is None


@pytest.mark.asyncio
async def test_continue_async_rejects_unknown_session():
    with pytest.raises(ValueError):
        await runner.continue_async(session_id="missing", feedback="hi")


# ---------------------------------------------------------------------------
# SDK client pool — best-effort cache around _run_turn
# ---------------------------------------------------------------------------


def _basic_collect_result(sdk_session_id: str = "sdk-pool") -> dict:
    return {
        "message": "ok",
        "skill_loaded": True,
        "sdk_session_id": sdk_session_id,
        "session_state": {"status": "in_progress", "stage_id": "s1"},
        "done": False,
        "duration_ms": 1,
        "cost_usd": 0.0,
    }


@pytest.mark.asyncio
async def test_pool_caches_client_after_successful_run(monkeypatch, tmp_path):
    _patch_run_dependencies(
        monkeypatch,
        collect_result=_basic_collect_result(),
        project_root=tmp_path,
    )
    sid = sessions.new_session_id()
    await runner.run_skill(
        session_id=sid,
        skill_name="demo",
        topic="x",
        project_name="datavibe",
    )
    # First turn populates the pool — client must NOT be disconnected.
    assert sid in runner._pool
    cached = runner._pool[sid]
    assert isinstance(cached, _FakeClient)
    assert cached.disconnected is False, "cached client should stay connected"


@pytest.mark.asyncio
async def test_pool_hit_skips_connect_on_chat(monkeypatch, tmp_path):
    """Second turn for the same session reuses the cached client — no second connect()."""
    _patch_run_dependencies(
        monkeypatch,
        collect_result=_basic_collect_result(),
        project_root=tmp_path,
    )
    sid = sessions.new_session_id()
    await runner.run_skill(
        session_id=sid,
        skill_name="demo",
        topic="x",
        project_name="datavibe",
    )
    instances_after_start = len(_FakeClient.instances)
    cached = runner._pool[sid]

    # Second call: chat() — should hit the pool, not build a new client.
    await runner.chat(session_id=sid, feedback="continue")

    assert len(_FakeClient.instances) == instances_after_start, (
        "chat() built a fresh client even though the pool had one"
    )
    assert runner._pool[sid] is cached, "pool entry was replaced on cache hit"
    # ``_run_turn`` appends the <MARKER_REANCHOR> reminder to every turn's
    # prompt, so the forwarded query starts with the feedback rather than
    # equalling it exactly.
    assert cached.queries[-1].startswith("continue"), (
        "pooled client did not receive the new prompt"
    )


@pytest.mark.asyncio
async def test_pool_evicts_on_query_failure_and_falls_through(monkeypatch, tmp_path):
    """When the cached client errors, drop it and run the cold path."""
    _patch_run_dependencies(
        monkeypatch,
        collect_result=_basic_collect_result(),
        project_root=tmp_path,
    )
    sid = sessions.new_session_id()
    await runner.run_skill(
        session_id=sid,
        skill_name="demo",
        topic="x",
        project_name="datavibe",
    )
    bad = runner._pool[sid]

    # Make the cached client's next query raise — but a cold-path build will
    # succeed (collect_turn keeps returning the canned result).
    async def _boom(prompt):
        raise RuntimeError("subprocess died")

    bad.query = _boom  # type: ignore[method-assign]

    await runner.chat(session_id=sid, feedback="continue")

    # The dead client must be evicted and disconnected.
    assert bad.disconnected is True, "evicted client was not disconnected"
    # A fresh client must have been built (populating the pool again).
    assert sid in runner._pool, "pool missing entry after cold-path recovery"
    assert runner._pool[sid] is not bad, "pool still holds the broken client"


@pytest.mark.asyncio
async def test_pool_failure_in_cold_path_disconnects_and_does_not_cache(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(
        runner_workspace, "provision_workspace", make_stub_provision_workspace(tmp_path)
    )

    async def _boom(*args, **kwargs):
        raise RuntimeError("collect failed")

    monkeypatch.setattr(runner_outputs_retry, "collect_turn", _boom)
    sid = sessions.new_session_id()
    with pytest.raises(RuntimeError, match="collect failed"):
        await runner.run_skill(
            session_id=sid,
            skill_name="demo",
            topic="x",
            project_name="datavibe",
        )
    # Cold-path failure: client must NOT be cached, must BE disconnected.
    assert sid not in runner._pool
    assert _FakeClient.instances[-1].disconnected is True


@pytest.mark.asyncio
async def test_evict_idle_clients_drops_stale(monkeypatch, tmp_path):
    _patch_run_dependencies(
        monkeypatch,
        collect_result=_basic_collect_result(),
        project_root=tmp_path,
    )
    sid = sessions.new_session_id()
    await runner.run_skill(
        session_id=sid,
        skill_name="demo",
        topic="x",
        project_name="datavibe",
    )
    cached = runner._pool[sid]

    # Backdate so the entry is past TTL.
    runner._pool_last_use[sid] = 0.0
    n_evicted = await runner.evict_idle_clients()
    assert n_evicted == 1
    assert sid not in runner._pool
    assert cached.disconnected is True


@pytest.mark.asyncio
async def test_evict_idle_clients_keeps_fresh(monkeypatch, tmp_path):
    _patch_run_dependencies(
        monkeypatch,
        collect_result=_basic_collect_result(),
        project_root=tmp_path,
    )
    sid = sessions.new_session_id()
    await runner.run_skill(
        session_id=sid,
        skill_name="demo",
        topic="x",
        project_name="datavibe",
    )
    n_evicted = await runner.evict_idle_clients()
    assert n_evicted == 0
    assert sid in runner._pool


@pytest.mark.asyncio
async def test_shutdown_pool_disconnects_everything(monkeypatch, tmp_path):
    _patch_run_dependencies(
        monkeypatch,
        collect_result=_basic_collect_result(),
        project_root=tmp_path,
    )
    # Two sessions both populate the pool.
    sid_a = sessions.new_session_id()
    sid_b = sessions.new_session_id()
    await runner.run_skill(
        session_id=sid_a,
        skill_name="demo",
        topic="a",
        project_name="datavibe",
    )
    await runner.run_skill(
        session_id=sid_b,
        skill_name="demo",
        topic="b",
        project_name="datavibe",
    )
    cached_a = runner._pool[sid_a]
    cached_b = runner._pool[sid_b]

    await runner.shutdown_pool()

    assert runner._pool == {}
    assert cached_a.disconnected is True
    assert cached_b.disconnected is True


@pytest.mark.asyncio
async def test_pool_reuses_correct_client_per_session(monkeypatch, tmp_path):
    """Two sessions must not share clients — pool is keyed by session_id."""
    _patch_run_dependencies(
        monkeypatch,
        collect_result=_basic_collect_result(),
        project_root=tmp_path,
    )
    sid_a = sessions.new_session_id()
    sid_b = sessions.new_session_id()
    await runner.run_skill(
        session_id=sid_a,
        skill_name="demo",
        topic="a",
        project_name="datavibe",
    )
    await runner.run_skill(
        session_id=sid_b,
        skill_name="demo",
        topic="b",
        project_name="datavibe",
    )
    assert runner._pool[sid_a] is not runner._pool[sid_b]


@pytest.mark.asyncio
async def test_pool_disconnect_failure_during_eviction_does_not_raise(
    monkeypatch, tmp_path
):
    """A pathological client that raises on disconnect must not break the sweep."""
    _patch_run_dependencies(
        monkeypatch,
        collect_result=_basic_collect_result(),
        project_root=tmp_path,
    )
    sid = sessions.new_session_id()
    await runner.run_skill(
        session_id=sid,
        skill_name="demo",
        topic="x",
        project_name="datavibe",
    )
    cached = runner._pool[sid]

    async def _bad_disconnect():
        raise RuntimeError("disconnect failed")

    cached.disconnect = _bad_disconnect  # type: ignore[method-assign]
    runner._pool_last_use[sid] = 0.0  # force stale

    # Must not raise even though disconnect throws.
    n_evicted = await runner.evict_idle_clients()
    assert n_evicted == 1
    assert sid not in runner._pool


@pytest.mark.asyncio
async def test_pool_evict_skips_in_use_clients(monkeypatch, tmp_path):
    """Regression for the in-flight subprocess kill discovered in the first
    PR-D integration run.

    Setup: a session whose ``last_use`` is past TTL, but whose client is
    currently mid-turn (``_in_use``). The 60s sweep must skip it — otherwise
    long datavibe turns (>5 min) get their subprocess disconnected mid-flight.
    """
    _patch_run_dependencies(
        monkeypatch,
        collect_result=_basic_collect_result(),
        project_root=tmp_path,
    )
    sid = sessions.new_session_id()
    await runner.run_skill(
        session_id=sid,
        skill_name="demo",
        topic="x",
        project_name="datavibe",
    )
    cached = runner._pool[sid]

    runner._pool_last_use[sid] = 0.0  # force "looks stale"
    runner._in_use.add(sid)  # but it's mid-turn

    n_evicted = await runner.evict_idle_clients()
    assert n_evicted == 0, "evicted an in-use client — long turns will break"
    assert sid in runner._pool
    assert cached.disconnected is False

    # Once the turn ends and _in_use is cleared, the next sweep should evict.
    runner._in_use.discard(sid)
    n_evicted = await runner.evict_idle_clients()
    assert n_evicted == 1
    assert sid not in runner._pool


@pytest.mark.asyncio
async def test_pool_in_use_set_cleared_after_successful_turn(monkeypatch, tmp_path):
    _patch_run_dependencies(
        monkeypatch,
        collect_result=_basic_collect_result(),
        project_root=tmp_path,
    )
    sid = sessions.new_session_id()
    await runner.run_skill(
        session_id=sid,
        skill_name="demo",
        topic="x",
        project_name="datavibe",
    )
    assert sid not in runner._in_use, "_in_use must be cleared after turn ends"


@pytest.mark.asyncio
async def test_pool_in_use_set_cleared_after_failed_turn(monkeypatch, tmp_path):
    """Failure path must still clear _in_use, otherwise the session is stuck
    'in use' forever and never gets evicted."""
    monkeypatch.setattr(runner_batch, "ClaudeSDKClient", _FakeClient)
    monkeypatch.setattr(
        runner_workspace, "provision_workspace", make_stub_provision_workspace(tmp_path)
    )

    async def _boom(*args, **kwargs):
        raise RuntimeError("collect failed")

    monkeypatch.setattr(runner_outputs_retry, "collect_turn", _boom)
    sid = sessions.new_session_id()
    with pytest.raises(RuntimeError):
        await runner.run_skill(
            session_id=sid,
            skill_name="demo",
            topic="x",
            project_name="datavibe",
        )
    assert sid not in runner._in_use, "_in_use leaked after exception"


# ---------------------------------------------------------------------------
# Interrupt
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_interrupt_idle_session_is_noop(monkeypatch, tmp_path):
    """Interrupting a session with no in-flight turn returns both flags False —
    not an error. Lets a "click stop" UI fire without checking state first."""
    sid = sessions.new_session_id()
    result = await runner.interrupt_turn(sid)
    assert result == {"client_interrupted": False, "task_cancelled": False}


@pytest.mark.asyncio
async def test_interrupt_calls_pooled_client(monkeypatch, tmp_path):
    """When a pooled client exists, interrupt_turn calls client.interrupt()."""
    sid = sessions.new_session_id()
    fake = _FakeClient(options=None)
    runner._pool[sid] = fake

    result = await runner.interrupt_turn(sid)
    assert _FakeClient.interrupt_calls == 1
    assert result["client_interrupted"] is True
    assert result["task_cancelled"] is False  # no inflight task registered


@pytest.mark.asyncio
async def test_interrupt_disconnects_and_evicts_pooled_client(monkeypatch, tmp_path):
    """After interrupt, the cached SDK client must be torn down so its CLI
    subprocess cannot keep running after the platform task was cancelled."""
    sid = sessions.new_session_id()
    fake = _FakeClient(options=None)
    runner._pool[sid] = fake
    runner._pool_last_use[sid] = 123.0
    runner._in_use.add(sid)

    result = await runner.interrupt_turn(sid)

    assert result["client_interrupted"] is True
    assert fake.disconnected is True
    assert sid not in runner._pool
    assert sid not in runner._pool_last_use


@pytest.mark.asyncio
async def test_interrupt_disconnects_active_inflight_client_without_pool(
    monkeypatch, tmp_path
):
    """Cold-path turns have a live SDK client before it is cached; interrupt
    still needs that handle to terminate the CLI subprocess."""
    from api import inflight

    sid = sessions.new_session_id()
    fake = _FakeClient(options=None)
    task = asyncio.create_task(asyncio.sleep(60))
    import time

    inflight._inflight[sid] = inflight.InFlightTurn(
        prompt_fingerprint="x" * 40,
        task=task,
        started_at=time.monotonic(),
        client=fake,
    )

    result = await runner.interrupt_turn(sid)

    assert result["client_interrupted"] is True
    assert fake.disconnected is True
    assert result["task_cancelled"] is True
    inflight._inflight.pop(sid, None)


@pytest.mark.asyncio
async def test_interrupt_swallows_client_failure(monkeypatch, tmp_path):
    """If client.interrupt() raises (e.g. stream already closed), interrupt_turn
    must NOT propagate — falls back to task cancellation, returns the flag."""
    sid = sessions.new_session_id()
    fake = _FakeClient(options=None)
    _FakeClient.interrupt_raises = RuntimeError("stream closed")
    runner._pool[sid] = fake

    result = await runner.interrupt_turn(sid)
    assert result["client_interrupted"] is False  # call raised, flag stays False
    assert _FakeClient.interrupt_calls == 1  # but call was attempted


@pytest.mark.asyncio
async def test_interrupt_cancels_inflight_task(monkeypatch, tmp_path):
    """When inflight has a registered task, interrupt cancels it and waits for
    unwind so turn_status=cancelled is persisted before the endpoint returns."""
    from api import inflight

    sid = sessions.new_session_id()
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def _slow_turn():
        started.set()
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    task = asyncio.create_task(_slow_turn())
    # Hand-craft an inflight entry — bypasses acquire's lock for the test
    import time

    inflight._inflight[sid] = inflight.InFlightTurn(
        prompt_fingerprint="x" * 40,
        task=task,
        started_at=time.monotonic(),
    )
    await asyncio.wait_for(started.wait(), timeout=1.0)

    result = await runner.interrupt_turn(sid)

    assert result["task_cancelled"] is True
    assert cancelled.is_set(), "task did not actually unwind"
    assert task.done()
    inflight._inflight.pop(sid, None)


@pytest.mark.asyncio
async def test_interrupt_cancels_streaming_task(monkeypatch, tmp_path):
    """Streaming turns live in ``_inflight_streams`` rather than ``_inflight``;
    interrupt must cancel that producer too."""
    from api import inflight
    from api.chat.channel import EventChannel

    sid = sessions.new_session_id()
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def _stream_turn():
        started.set()
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    task = asyncio.create_task(_stream_turn())
    import time

    inflight._inflight_streams[sid] = inflight.InFlightStreamTurn(
        channel=EventChannel(),
        prompt_fingerprint="x" * 40,
        started_at=time.monotonic(),
        task=task,
    )
    await asyncio.wait_for(started.wait(), timeout=1.0)

    result = await runner.interrupt_turn(sid)

    assert result["task_cancelled"] is True
    assert cancelled.is_set(), "streaming task did not unwind"
    assert task.done()
    inflight._inflight_streams.pop(sid, None)


@pytest.mark.asyncio
async def test_interrupt_does_not_wait_seconds_for_stubborn_task(monkeypatch, tmp_path):
    """A task that is slow to unwind after cancellation must not make the
    interrupt endpoint feel stuck."""
    from api import inflight

    sid = sessions.new_session_id()
    started = asyncio.Event()

    async def _stubborn_turn():
        started.set()
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            await asyncio.sleep(60)
            raise

    task = asyncio.create_task(_stubborn_turn())
    import time

    inflight._inflight[sid] = inflight.InFlightTurn(
        prompt_fingerprint="x" * 40,
        task=task,
        started_at=time.monotonic(),
    )
    await asyncio.wait_for(started.wait(), timeout=1.0)

    started_at = time.monotonic()
    result = await runner.interrupt_turn(sid)
    elapsed = time.monotonic() - started_at

    assert result["task_cancelled"] is True
    assert elapsed < 1.0
    assert task.cancelled()
    inflight._inflight.pop(sid, None)


# ---------------------------------------------------------------------------
# provision_workspace — typed ``ProjectNotFoundError`` on missing project
# (LEAK-API-1, 2026-05-17 §5 跑测)
# ---------------------------------------------------------------------------


def test_provision_workspace_raises_typed_error_for_missing_project(
    tmp_path, monkeypatch
):
    """If ``projects/<name>`` doesn't exist, ``provision_workspace`` must
    raise ``ProjectNotFoundError`` (mapped to 404 + sanitized message at the
    route layer) instead of the bare ``FileNotFoundError`` from copytree,
    whose ``str(exc)`` leaks the absolute path."""
    # Point the project root at an empty tmp dir so ``projects/ghost``
    # definitely doesn't exist there; ``resolve_project_cwd`` reads
    # ``_REPO_ROOT`` at call time.
    monkeypatch.setattr(platform_config, "_REPO_ROOT", tmp_path)
    # Redirect results dir so the test doesn't touch the real one.
    from api.storage import cleanup as results_mod

    monkeypatch.setattr(results_mod, "RESULTS_DIR", tmp_path / "results")

    with pytest.raises(platform_config.ProjectNotFoundError) as excinfo:
        runner_workspace.provision_workspace("test-sid", "ghost-project")

    # Critical: error message must NOT contain the absolute server path.
    msg = str(excinfo.value)
    assert "ghost-project" in msg
    assert str(tmp_path) not in msg
    assert "/Users/" not in msg
    assert "/home/" not in msg


# ---------------------------------------------------------------------------
# ensure_workspace — resume-path guard: re-provision a TTL-reaped workspace
# + refresh mtime so an active session isn't reaped on its creation clock
# (CLIConnectionError 'Working directory does not exist', 2026-06-07 incident)
# ---------------------------------------------------------------------------


def test_ensure_workspace_reprovisions_when_reaped(tmp_path, monkeypatch):
    """When the per-session workspace was reaped by the TTL janitor but the
    DB row stayed resumable, ``ensure_workspace`` must rebuild it via
    ``provision_workspace`` rather than hand a non-existent cwd to the SDK."""
    calls = []

    def _stub_provision(sid, project):
        calls.append((sid, project))
        return stub_skill_md(tmp_path / "rebuilt")

    monkeypatch.setattr(runner_workspace, "provision_workspace", _stub_provision)

    gone = tmp_path / "results" / "sid1" / "workspace"  # never created
    result = runner_workspace.ensure_workspace("sid1", "datavibe", str(gone))

    assert calls == [("sid1", "datavibe")]
    assert result == tmp_path / "rebuilt"


def test_ensure_workspace_touches_mtime_when_present(tmp_path, monkeypatch):
    """When the workspace still exists, ``ensure_workspace`` must NOT
    re-provision; it refreshes ``results/<sid>`` mtime so the next janitor
    sweep measures idle time from this activity, not session creation."""

    def _boom(sid, project):  # pragma: no cover - must not be called
        raise AssertionError("provision_workspace called for an extant workspace")

    monkeypatch.setattr(runner_workspace, "provision_workspace", _boom)

    touched = []
    from api.storage import cleanup as results_mod

    monkeypatch.setattr(results_mod, "touch_session", lambda sid: touched.append(sid))

    present = tmp_path / "workspace"
    present.mkdir()
    result = runner_workspace.ensure_workspace("sid1", "datavibe", str(present))

    assert result == present
    assert touched == ["sid1"]


def test_ensure_workspace_raises_when_reaped_without_project(tmp_path):
    """A resumable session with no ``project_name`` can't be rebuilt (unknown
    copytree source) — fail loud with a named cause rather than connecting
    the SDK to a missing cwd."""
    gone = tmp_path / "gone"
    with pytest.raises(ValueError, match="no project_name"):
        runner_workspace.ensure_workspace("sid1", None, str(gone))


def test_touch_session_updates_mtime(tmp_path, monkeypatch):
    """``touch_session`` bumps ``results/<sid>`` mtime; deep writes under
    ``workspace/`` don't bubble up to the parent the sweep stats."""
    import os

    from api.storage import cleanup as results_mod

    monkeypatch.setattr(results_mod, "RESULTS_DIR", tmp_path)
    sid_dir = tmp_path / "sid1"
    sid_dir.mkdir()
    os.utime(sid_dir, (1_000_000, 1_000_000))  # force a stale mtime

    results_mod.touch_session("sid1")

    assert sid_dir.stat().st_mtime > 1_000_000


def test_touch_session_noop_on_missing_dir(tmp_path, monkeypatch):
    """Best-effort: a already-reaped session dir is a silent no-op (the
    caller re-provisions next)."""
    from api.storage import cleanup as results_mod

    monkeypatch.setattr(results_mod, "RESULTS_DIR", tmp_path)
    results_mod.touch_session("never-existed")  # must not raise


# ---------------------------------------------------------------------------
# per-request upstream threading
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_run_skill_persists_upstream_label(monkeypatch, tmp_path):
    monkeypatch.setattr(
        platform_config,
        "_metadata_cache",
        {
            "datavibe": {
                "upstream": "claude-sonnet",
                "upstream_options": ["claude-sonnet", "qwen-max"],
            }
        },
    )
    monkeypatch.setenv("UPSTREAM_QWEN_MAX_BASE_URL", "http://skill-litellm:4000")
    monkeypatch.setenv("UPSTREAM_QWEN_MAX_AUTH", "sk-noauth")
    monkeypatch.setenv("UPSTREAM_QWEN_MAX_MODEL", "qwen-max")
    _patch_run_dependencies(
        monkeypatch, collect_result=_basic_collect_result(), project_root=tmp_path
    )
    sid = sessions.new_session_id()
    await runner.run_skill(
        session_id=sid,
        skill_name="demo",
        topic="x",
        project_name="datavibe",
        upstream="qwen-max",
    )
    assert sessions.get(sid).get("upstream_label") == "qwen-max"


# ---------------------------------------------------------------------------
# async error classification (turn_error_code) — message-leak hardening
# ---------------------------------------------------------------------------


def test_classify_async_error_client_error_keeps_message():
    """A known client-input error maps to 400 and surfaces its own message
    (a validation string that's safe to show)."""
    code, msg = runner._classify_async_error(ValueError("topic too long"))
    assert code == 400
    assert msg == "topic too long"


def test_classify_async_error_unexpected_is_generic_no_leak():
    """An unexpected/unclassified exception must NOT surface its raw text
    (could carry SDK ProcessError / upstream / fs-path / module internals) —
    poll returns ``turn_error`` verbatim. Expect a generic message + None code."""
    leaky = RuntimeError("/app/src/secret_module.py boom token=abc123xyz")
    code, msg = runner._classify_async_error(leaky)
    assert code is None
    assert "secret_module" not in msg
    assert "abc123xyz" not in msg
    assert msg == "Service temporarily unavailable. Please retry."
