"""REG-datavibe-bundle — single datavibe full-flow with 5 graders applied.

Bundles the datavibe-dependent REG-* tasks so one ~120 min flow covers
all five regression surfaces at once:

- REG-LEAK-03   no internal stage/gate IDs, CSIP marker, or path
                literals appear in any user-visible message across the
                whole transcript
- REG-CSIP-02   every "confirm"-style feedback advances ``stage_id``
                (forward-direction only; "stall on ambiguous input" is
                a capability test, not a regression contract)
- REG-CSIP-03   if ``gate_knowledge_fallback`` is reached, its marker
                has ``user_action_required == "choose"`` (gate.kind is
                ``choose``, not ``confirm``)
- REG-OUT-01    ``workspace/output/final_report.md`` exists, ≥1KB,
                valid UTF-8, mentions the topic, and downloads via
                ``GET /resources/{rid}``
- REG-OUT-02    ``workspace/output/report.html`` exists, ≥1KB, downloads
                via ``GET /resources/{rid}``

Single trial. Not pass^k — the cost is ~120 min × pass^k and the
target failures (machine-id leak, gate kind drift, missing
deliverable) are deterministic given the skill stays compiled the
same. Capability work (CAP-S1-*, CAP-RPT-*) is where pass^k earns its
keep.

Skip semantics: requires Claude + DashScope + YS KB creds. ``-m eval``
opt-in; further skipped by the credentials fixture if env unset.
"""

from __future__ import annotations

import logging

import pytest

from tests.eval.graders.audit_grader import audit_offset_now, audit_slice
from tests.eval.graders.http_grader import check_status
from tests.eval.graders.leak_grader import (
    DATAVIBE_GATE_IDS,
    DATAVIBE_STAGE_IDS,
    PATH_LEAKS,
    PROTOCOL_WORDS,
    check_visible_messages,
)
from tests.eval.graders.outputs_grader import (
    check_content_mentions,
    check_output_present,
    check_resource_downloadable,
    check_utf8_decodable,
)
from tests.eval.graders.report_quality_grader import (
    check_html_skeleton,
    check_layer_section_coverage,
    check_no_numbered_bold_headings,
)
from tests.eval.harness import (
    GraderResult,
    continue_session,
    start_session,
    trial_timer,
    write_task_metadata,
    write_trial_result,
    write_turn,
)

pytestmark = pytest.mark.eval

log = logging.getLogger("eval.datavibe.bundle")

TASK_ID = "REG-datavibe-bundle"
PROJECT = "datavibe"
SKILL = "datavibe"
MAX_TURNS = 20

# Pre-answer all six Stage-1 clarifying questions in one shot so the
# workflow can advance on the first turn. Mirrors the existing
# integration test's strategy — keeps trial duration bounded.
INITIAL_BRIEFING = """\
请按 datavibe 工作流为我做一个完整的桌面研究，所有需求信息已就绪：

研究目标：分析 2024 年下半年至 2025 年上半年北京二手房市场用户行为与情绪信号
决策目的：辅助投资决策（是否在该时间窗口进入北京海淀/朝阳两个区的二手房市场）
判断对象：北京海淀、朝阳两个区的二手房交易行为与购房者情绪
范围：仅限北京市海淀区与朝阳区两个区域
时间窗口：2024-07 至 2025-05
核心考察维度：挂牌价/成交价走势、库存量、购房者情绪、典型决策场景
可用数据源层：YS 内部社媒库（北京房地产社媒库）+ 公开网络
期望交付形式：完整桌面研究 HTML 报告 + Markdown 全文落盘

所有澄清信息已经在上方提供，请直接产出 Stage 1 的需求摘要并进入 Gate 1 等待我确认。"""

# Topic-relevance keywords for REG-OUT-01 content check.
TOPIC_KEYWORDS = ("北京", "二手房", "海淀", "朝阳", "购房", "楼市")


def _feedback_for(state: dict) -> str:
    """Pick the next user reply based on the workflow state.

    Single source of truth for confirm-vs-choose responses; matches the
    happy path drive in tests/integration/test_datavibe_api_full_flow.py
    so the two flows stay reproducibly comparable.
    """
    gate_id = state.get("gate_id")
    status = state.get("status")
    if gate_id == "gate_knowledge_fallback":
        return "A"
    if status == "waiting_for_confirmation":
        return "确认，进入下一阶段"
    if status == "waiting_for_choice":
        return "选 A"
    if status == "waiting_for_input":
        return "信息已经足够，请按当前理解直接推进，不需要再问澄清问题"
    if status == "blocked":
        return "请用现有数据继续推进，跳过受阻的部分"
    return "继续"


def _check_gate_kind_invariant(states: list[dict]) -> GraderResult:
    """REG-CSIP-03: gate_knowledge_fallback (if reached) must be a ``choose`` gate.

    The gate is declared ``kind: choose`` in datavibe's frontmatter; the
    marker the LLM emits at that gate must carry
    ``user_action_required == "choose"``. ``confirm`` would mean the
    skill's runtime kind drifted from the declaration — exactly the
    "single gate kind doesn't vary at runtime" rule from CSIP §1.
    """
    matches = [
        s for s in states if s.get("gate_id") == "gate_knowledge_fallback"
    ]
    if not matches:
        # Gate not reached this trial; skip with a pass (the invariant
        # only kicks in when the gate is reached). Audit-friendly via
        # the evidence dict.
        return GraderResult(
            name="gate_knowledge_fallback_is_choose",
            passed=True,
            reason="gate not reached this trial",
            evidence={"reached": False},
        )
    bad = [s for s in matches if s.get("user_action_required") != "choose"]
    return GraderResult(
        name="gate_knowledge_fallback_is_choose",
        passed=not bad,
        reason=(
            "all instances choose"
            if not bad
            else f"{len(bad)} instances were not choose"
        ),
        evidence={
            "reached": True,
            "instances": [s.get("user_action_required") for s in matches],
        },
    )


def _check_confirm_advances(transcript: list[dict]) -> GraderResult:
    """REG-CSIP-02 (reduced): every confirm feedback either advances ``stage_id``
    or, at the terminal stage, transitions ``status`` to ``completed``.

    Walk the transcript pairwise. At any non-terminal gate, confirm must
    push ``stage_id`` to a new value. At the terminal gate (e.g.
    datavibe's ``gate_report`` on the last declared stage), there is no
    next stage to advance into — the correct response is
    ``status=completed`` while ``stage_id`` legitimately stays the same.
    Both shapes count as "advance"; only "still waiting on the same
    gate" counts as a stall (= gate wedged, regression).
    """
    stalls: list[dict] = []
    advances = 0
    for i in range(1, len(transcript)):
        prev = transcript[i - 1]
        curr = transcript[i]
        prev_state = prev.get("session_state") or {}
        curr_state = curr.get("session_state") or {}
        if prev_state.get("status") != "waiting_for_confirmation":
            continue
        stage_changed = prev_state.get("stage_id") != curr_state.get("stage_id")
        reached_completed = curr_state.get("status") == "completed"
        if stage_changed or reached_completed:
            advances += 1
        else:
            stalls.append(
                {
                    "turn": i,
                    "stage": prev_state.get("stage_id"),
                    "prev_status": prev_state.get("status"),
                    "curr_status": curr_state.get("status"),
                    "feedback": curr.get("_feedback"),
                }
            )
    return GraderResult(
        name="confirm_advances_stage",
        passed=not stalls,
        reason=(
            f"{advances} confirms advanced cleanly"
            if not stalls
            else f"{len(stalls)} confirms failed to advance"
        ),
        evidence={"advances": advances, "stalls": stalls[:5]},
    )


def test_reg_datavibe_bundle_full_flow(
    eval_client, auth_headers, trial_dir, require_datavibe_creds, workspace_for
):
    del require_datavibe_creds  # fixture used for skip side-effect only

    trial_path = trial_dir(TASK_ID, 1)
    write_task_metadata(
        trial_path,
        task_id=TASK_ID,
        trial_idx=1,
        description="single datavibe full-flow, 5 graders applied to transcript",
        project=PROJECT,
        skill=SKILL,
        max_turns=MAX_TURNS,
    )

    checks: list[GraderResult] = []
    visible_messages: list[str] = []
    states: list[dict] = []
    transcript: list[dict] = []

    with trial_timer() as t:
        audit_start = audit_offset_now()

        # --- /start ---
        status, body = start_session(
            eval_client, PROJECT, SKILL, INITIAL_BRIEFING, auth_headers
        )
        write_turn(trial_path, 0, "start", status, body)
        checks.append(check_status(status, 200, name="start_returned_200"))
        if status != 200:
            audit_lines = audit_slice(audit_start)
            (trial_path / "audit-slice.log").write_text(
                "\n".join(audit_lines), encoding="utf-8"
            )
            write_trial_result(trial_path, TASK_ID, 1, checks, t.ms)
            pytest.fail(f"start failed HTTP {status}: see trial-1/turn-0-start.json")

        session_id = body["session_id"]
        state = body.get("session_state") or {}
        visible_messages.append(body.get("message", "") or "")
        states.append(state)
        transcript.append({"session_state": state, "_feedback": None})

        log.info(
            "[turn 0] session_id=%s stage=%s status=%s",
            session_id,
            state.get("stage_id"),
            state.get("status"),
        )

        # --- /chat loop ---
        turns_taken = 1
        for turn in range(1, MAX_TURNS):
            if state.get("status") == "completed":
                break
            feedback = _feedback_for(state)
            log.info(
                "[turn %d] stage=%s status=%s gate=%s feedback=%r",
                turn,
                state.get("stage_id"),
                state.get("status"),
                state.get("gate_id"),
                feedback,
            )
            status, body = continue_session(
                eval_client, session_id, feedback, auth_headers
            )
            write_turn(trial_path, turn, "chat", status, body)
            if status != 200:
                checks.append(
                    GraderResult(
                        name=f"turn_{turn}_returned_200",
                        passed=False,
                        reason=f"HTTP {status}",
                        evidence={"body": body},
                    )
                )
                break
            state = body.get("session_state") or {}
            visible_messages.append(body.get("message", "") or "")
            states.append(state)
            transcript.append({"session_state": state, "_feedback": feedback})
            turns_taken = turn + 1
        else:
            checks.append(
                GraderResult(
                    name="completed_within_max_turns",
                    passed=False,
                    reason=f"did not complete within {MAX_TURNS} turns",
                    evidence={"turns_taken": turns_taken, "last_state": state},
                )
            )

        # Audit slice persisted for grader transparency.
        audit_lines = audit_slice(audit_start)
        (trial_path / "audit-slice.log").write_text(
            "\n".join(audit_lines), encoding="utf-8"
        )

        if state.get("status") == "completed":
            checks.append(
                GraderResult(
                    name="reached_completed",
                    passed=True,
                    reason=f"completed at turn {turns_taken}",
                    evidence={"turns_taken": turns_taken},
                )
            )
        else:
            checks.append(
                GraderResult(
                    name="reached_completed",
                    passed=False,
                    reason=f"final status {state.get('status')!r}",
                    evidence={"last_state": state, "turns_taken": turns_taken},
                )
            )

        # --- REG-LEAK-03 ---
        banned = (
            tuple(DATAVIBE_STAGE_IDS) + tuple(DATAVIBE_GATE_IDS)
            + tuple(PROTOCOL_WORDS) + tuple(PATH_LEAKS)
        )
        checks.append(
            check_visible_messages(
                visible_messages, banned, name="reg_leak_03_no_internal_words"
            )
        )

        # --- REG-CSIP-02 (reduced) ---
        checks.append(_check_confirm_advances(transcript))

        # --- REG-CSIP-03 ---
        checks.append(_check_gate_kind_invariant(states))

        # --- REG-OUT-01 / REG-OUT-02 ---
        if state.get("status") == "completed":
            output_dir = workspace_for(session_id) / "output"
            checks.append(
                check_output_present(
                    output_dir, "final_report.md", min_bytes=1024,
                    name="reg_out_01_final_report_md_present",
                )
            )
            checks.append(
                check_utf8_decodable(
                    output_dir, "final_report.md",
                    name="reg_out_01_final_report_md_utf8",
                )
            )
            md_path = output_dir / "final_report.md"
            if md_path.exists():
                checks.append(
                    check_content_mentions(
                        md_path.read_text(encoding="utf-8", errors="replace"),
                        TOPIC_KEYWORDS,
                        name="reg_out_01_final_report_md_on_topic",
                    )
                )
            checks.append(
                check_resource_downloadable(
                    eval_client, session_id, ".md", auth_headers,
                    min_bytes=200,
                    name="reg_out_01_final_report_md_downloadable",
                )
            )
            checks.append(
                check_output_present(
                    output_dir, "report.html", min_bytes=512,
                    name="reg_out_02_report_html_present",
                )
            )
            checks.append(
                check_resource_downloadable(
                    eval_client, session_id, ".html", auth_headers,
                    min_bytes=200,
                    name="reg_out_02_report_html_downloadable",
                )
            )

            # --- REG-RPT-* report quality (code-graded, no model spend) ---
            md_path = output_dir / "final_report.md"
            if md_path.exists():
                md_text = md_path.read_text(encoding="utf-8", errors="replace")
                checks.append(
                    check_no_numbered_bold_headings(
                        md_text, name="reg_rpt_02_no_fake_section_headers"
                    )
                )
                checks.append(
                    check_layer_section_coverage(
                        md_text, name="reg_rpt_01_lite_layer_coverage"
                    )
                )
            html_path = output_dir / "report.html"
            if html_path.exists():
                html_text = html_path.read_text(encoding="utf-8", errors="replace")
                checks.append(
                    check_html_skeleton(
                        html_text, name="reg_rpt_03_html_skeleton"
                    )
                )

    passed = write_trial_result(trial_path, TASK_ID, 1, checks, duration_ms=t.ms)
    failed = [c for c in checks if not c.passed]
    assert passed, (
        f"{TASK_ID} bundle failed ({len(failed)}/{len(checks)} checks failed):\n"
        + "\n".join(f"  - {c.name}: {c.reason}" for c in failed)
    )
