from types import SimpleNamespace

from api.runner.stream_output_gate import (
    gate_initial_state_event,
    gate_retry_terminal_state_event,
)


def test_gate_initial_state_defers_terminal_missing_output(tmp_path):
    workspace = tmp_path / "ws"
    (workspace / "output").mkdir(parents=True)
    outputs = [SimpleNamespace(name="report.md", required=True)]

    decision = gate_initial_state_event(
        {"status": "completed", "is_final": True, "stage_id": "final"},
        workspace,
        outputs,
    )

    assert decision.publish is False
    assert decision.pending_terminal_issues == [("report.md", "missing")]
    assert decision.pending_terminal_state == {
        "status": "completed",
        "is_final": True,
        "stage_id": "final",
    }
    assert decision.pending_demoted_state is not None
    assert decision.pending_demoted_state["status"] == "blocked"
    assert decision.outputs_gate_blocked is False


def test_gate_initial_state_demotes_stage_gate_missing_output(tmp_path):
    workspace = tmp_path / "ws"
    (workspace / "output").mkdir(parents=True)
    outputs = [
        SimpleNamespace(name="step.html", required=True, stage="step1"),
        SimpleNamespace(name="final.md", required=True, stage=None),
    ]

    decision = gate_initial_state_event(
        {
            "status": "waiting_for_input",
            "is_final": False,
            "stage_id": "step1",
            "gate_id": "gate-step1",
        },
        workspace,
        outputs,
    )

    assert decision.publish is True
    assert decision.data["status"] == "blocked"
    assert decision.outputs_gate_blocked is True
    assert decision.stage_gate_issues == [("step.html", "missing")]
    assert decision.pending_terminal_issues is None


def test_gate_initial_state_keeps_valid_state_unchanged(tmp_path):
    workspace = tmp_path / "ws"
    output_dir = workspace / "output"
    output_dir.mkdir(parents=True)
    (output_dir / "report.md").write_text("ok", encoding="utf-8")
    outputs = [SimpleNamespace(name="report.md", required=True)]
    data = {"status": "completed", "is_final": True, "stage_id": "final"}

    decision = gate_initial_state_event(data, workspace, outputs)

    assert decision.publish is True
    assert decision.data == data
    assert decision.pending_terminal_issues is None
    assert decision.outputs_gate_blocked is False


def test_gate_retry_terminal_state_demotes_missing_output_immediately(tmp_path):
    workspace = tmp_path / "ws"
    (workspace / "output").mkdir(parents=True)
    outputs = [SimpleNamespace(name="report.md", required=True)]

    decision = gate_retry_terminal_state_event(
        {"status": "completed", "is_final": True, "stage_id": "final"},
        workspace,
        outputs,
    )

    assert decision.publish is True
    assert decision.data["status"] == "blocked"
    assert decision.outputs_gate_blocked is True
    assert decision.pending_terminal_issues == [("report.md", "missing")]
    assert decision.pending_terminal_state == {
        "status": "completed",
        "is_final": True,
        "stage_id": "final",
    }


def test_gate_retry_terminal_state_keeps_valid_state_unchanged(tmp_path):
    workspace = tmp_path / "ws"
    output_dir = workspace / "output"
    output_dir.mkdir(parents=True)
    (output_dir / "report.md").write_text("ok", encoding="utf-8")
    outputs = [SimpleNamespace(name="report.md", required=True)]
    data = {"status": "completed", "is_final": True, "stage_id": "final"}

    decision = gate_retry_terminal_state_event(data, workspace, outputs)

    assert decision.publish is True
    assert decision.data == data
    assert decision.outputs_gate_blocked is False
