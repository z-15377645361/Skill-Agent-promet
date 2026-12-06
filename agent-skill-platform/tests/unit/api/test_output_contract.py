from types import SimpleNamespace

from api.runner.output_contract import (
    build_outputs_retry_prompt,
    demote_terminal_state_if_outputs_missing,
)


def test_output_contract_demotes_terminal_state_with_missing_required_file(tmp_path):
    workspace = tmp_path / "ws"
    (workspace / "output").mkdir(parents=True)
    outputs = [
        SimpleNamespace(
            name="report.md",
            required=True,
            media_type="text/markdown",
            description=None,
        )
    ]
    terminal = {"status": "completed", "is_final": True, "stage_id": "final"}

    demoted, issues = demote_terminal_state_if_outputs_missing(
        terminal, workspace, outputs
    )

    assert issues == [("report.md", "missing")]
    assert demoted is not terminal
    assert demoted["status"] == "blocked"
    assert demoted["is_final"] is False
    assert demoted["user_action_required"] == "retry"
    assert demoted["blocking_reason"] == "missing_required_output:report.md"


def test_output_contract_retry_prompt_lists_present_output_files(tmp_path):
    workspace = tmp_path / "ws"
    output_dir = workspace / "output"
    output_dir.mkdir(parents=True)
    (output_dir / "wrong-name.md").write_text("draft", encoding="utf-8")

    prompt = build_outputs_retry_prompt([("report.md", "missing")], workspace)

    assert "`report.md`" in prompt
    assert "`wrong-name.md`" in prompt
    assert "output/ 现有" in prompt


def test_terminal_stage_can_come_from_stage_catalog_not_output_order(tmp_path):
    workspace = tmp_path / "ws"
    (workspace / "output").mkdir(parents=True)
    (workspace / "output" / "mid.md").write_text("mid", encoding="utf-8")
    (workspace / "output" / "final.md").write_text("final", encoding="utf-8")
    outputs = [
        SimpleNamespace(
            name="final.md",
            required=True,
            media_type="text/markdown",
            description=None,
            stage=None,
        ),
        SimpleNamespace(
            name="mid.md",
            required=True,
            media_type="text/markdown",
            description=None,
            stage="middle",
        ),
    ]
    terminal = {"status": "completed", "is_final": True, "stage_id": "final"}

    out, issues = demote_terminal_state_if_outputs_missing(
        terminal,
        workspace,
        outputs,
        terminal_stage="final",
    )

    assert issues == []
    assert out is terminal
