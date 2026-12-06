import test from "node:test";
import assert from "node:assert/strict";

import {
  deriveBadgesFromSessionState,
  getLatestDatavibeEnvelope,
  parseDatavibeEnvelope,
  stripDatavibeMarkers,
} from "./datavibeFormat.ts";

test("parseDatavibeEnvelope reads explicit datavibe markers", () => {
  const parsed = parseDatavibeEnvelope(`
[DATAVIBE_STAGE] Stage 2
[DATAVIBE_GATE] Gate 2
[DATAVIBE_STATUS] waiting_for_confirmation

研究动机：
`);

  assert.equal(parsed.stageLabel, "Stage 2");
  assert.equal(parsed.gateLabel, "Gate 2");
  assert.equal(parsed.status, "waiting_for_confirmation");
  assert.equal(parsed.isBlocked, true);
});

test("parseDatavibeEnvelope falls back to stage and gate text", () => {
  const parsed = parseDatavibeEnvelope(`
【Stage 3.5 中断：知识库查询无结果】

请选择如何处理：
`);

  assert.equal(parsed.stageLabel, "Stage 3.5");
  assert.equal(parsed.gateLabel, "Gate 3.5");
  assert.equal(parsed.status, "waiting_for_confirmation");
  assert.equal(parsed.isBlocked, true);
});

test("parseDatavibeEnvelope fallback infers userActionRequired='confirm' when a gate is detected", () => {
  // Regression for the bug found 2026-05-10: when the platform's turn ships
  // markdown without a session_state event, the frontend falls back to
  // text-parsing the message. That parse correctly identified Stage/Gate
  // labels but left ``userActionRequired = null`` — which made
  // ``resolveUIMode`` return 'none', so the "确认，继续 / 修订意见" gate
  // buttons never rendered. Pin the inference here so a future tweak to
  // the parser doesn't silently drop the UI affordance again.
  const parsed = parseDatavibeEnvelope(`
## 阶段输出（Stage 1 需求摘要）

研究目标：…
判断对象：…

---

**Gate 1：请确认以上摘要是否准确反映您的需求。**

确认后我将进入 Stage 2，生成针对这三个维度的实测大纲。
`);

  assert.equal(parsed.gateLabel, "Gate 1");
  assert.equal(parsed.status, "waiting_for_confirmation");
  assert.equal(
    parsed.userActionRequired,
    "confirm",
    "fallback must surface a confirm action so resolveUIMode renders the gate buttons",
  );
});

test("parseDatavibeEnvelope returns userActionRequired=null when no gate is detected", () => {
  // Negative half of the pair above: no gate => no inferred confirm
  // (otherwise plain progress messages would conjure non-existent gate UI).
  const parsed = parseDatavibeEnvelope(`
**Stage 2 实测进行中**

正在采集 loading 状态切换的录像样本…
`);

  assert.equal(parsed.gateLabel, null);
  assert.equal(
    parsed.userActionRequired,
    null,
    "no gate ⇒ no inferred action; plain progress messages stay action-less",
  );
});

test("deriveBadgesFromSessionState prefers explicit stage_label / gate_label", () => {
  const badges = deriveBadgesFromSessionState({
    stage_id: "research_outline",
    stage_label: "Stage 2",
    gate_id: "gate_outline",
    gate_label: "Gate 2",
    status: "waiting_for_confirmation",
  });

  assert.equal(badges.stageLabel, "Stage 2");
  assert.equal(badges.gateLabel, "Gate 2");
  assert.equal(badges.status, "waiting_for_confirmation");
  assert.equal(badges.isBlocked, true);
});

test("deriveBadgesFromSessionState strips snake_case prefix when label missing", () => {
  // SKILL.md gates that use string-shorthand (``gate: gate_summary``)
  // give the backend no label to ship; backend's pickLabel-equivalent
  // falls back to the raw id, and that id then lands in user-visible
  // headings. ``pickLabel`` strips the ``gate_`` / ``stage_`` prefix as
  // a belt-and-braces defense so ``gate_knowledge_fallback`` shows up
  // as ``knowledge_fallback`` instead of leaking the snake_case
  // internal identifier verbatim. Skills SHOULD declare labels; this
  // makes missing-label cases acceptable rather than ugly.
  const badges = deriveBadgesFromSessionState({
    stage_id: "knowledge_query",
    gate_id: "gate_knowledge_fallback",
    status: "waiting_for_choice",
  });

  assert.equal(badges.stageLabel, "knowledge_query"); // no "stage_" prefix to strip
  assert.equal(badges.gateLabel, "knowledge_fallback"); // ``gate_`` prefix stripped
  assert.equal(badges.isBlocked, true);
});

test("deriveBadgesFromSessionState marks waiting_for_input and blocked as blocked", () => {
  assert.equal(deriveBadgesFromSessionState({ status: "waiting_for_input" }).isBlocked, true);
  assert.equal(deriveBadgesFromSessionState({ status: "blocked" }).isBlocked, true);
});

test("deriveBadgesFromSessionState treats completed/in_progress as not blocked", () => {
  assert.equal(
    deriveBadgesFromSessionState({ status: "completed", stage_id: "final_report" }).isBlocked,
    false,
  );
  assert.equal(deriveBadgesFromSessionState({ status: "in_progress" }).isBlocked, false);
});

test("deriveBadgesFromSessionState returns nulls for empty input", () => {
  const badges = deriveBadgesFromSessionState(null);
  assert.equal(badges.stageLabel, null);
  assert.equal(badges.gateLabel, null);
  assert.equal(badges.status, null);
  assert.equal(badges.isBlocked, false);
  assert.equal(badges.userActionRequired, null);
  assert.equal(badges.blockingReason, null);
});

test("deriveBadgesFromSessionState extracts user_action_required and blocking_reason", () => {
  const badges = deriveBadgesFromSessionState({
    stage_id: "clarification",
    gate_id: "gate_clarification",
    status: "waiting_for_confirmation",
    user_action_required: "confirm",
    blocking_reason: "缺少必要的时间窗口信息",
  });

  assert.equal(badges.userActionRequired, "confirm");
  assert.equal(badges.blockingReason, "缺少必要的时间窗口信息");
  assert.equal(badges.isBlocked, true);
});

test("getLatestDatavibeEnvelope returns the latest assistant stage envelope", () => {
  const parsed = getLatestDatavibeEnvelope([
    { role: "assistant", content: "[DATAVIBE_STAGE] Stage 1" },
    { role: "user", content: "确认" },
    { role: "assistant", content: "Stage 2: 研究大纲生成\n\n→ Gate 2：呈现大纲后停止。" },
  ]);

  assert.equal(parsed.stageLabel, "Stage 2");
  assert.equal(parsed.gateLabel, "Gate 2");
  assert.equal(parsed.isBlocked, true);
});

test("stripDatavibeMarkers removes explicit markers from message text", () => {
  const cleaned = stripDatavibeMarkers(`
研究大纲已生成。

[DATAVIBE_STAGE] Stage 2
[DATAVIBE_GATE] Gate 2
[DATAVIBE_STATUS] waiting_for_confirmation

请确认后继续。
`);

  assert.equal(cleaned.includes("[DATAVIBE_STAGE]"), false);
  assert.equal(cleaned.includes("[DATAVIBE_GATE]"), false);
  assert.equal(cleaned.includes("[DATAVIBE_STATUS]"), false);
  assert.equal(cleaned.includes("研究大纲已生成。"), true);
  assert.equal(cleaned.includes("请确认后继续。"), true);
});

test("stripDatavibeMarkers handles text without markers", () => {
  const text = "普通消息内容，没有任何标记。";
  assert.equal(stripDatavibeMarkers(text), text);
});

test("stripDatavibeMarkers handles empty input", () => {
  assert.equal(stripDatavibeMarkers(""), "");
  assert.equal(stripDatavibeMarkers(null), "");
});

// ---------------------------------------------------------------------------
// Bug-hunt: edge cases on the regex-driven parser
// ---------------------------------------------------------------------------

test("parseDatavibeEnvelope: out-of-range Stage 8 does NOT match (range is 1-7 + 3.5)", () => {
  const parsed = parseDatavibeEnvelope("Stage 8: 不应被识别");
  assert.equal(parsed.stageLabel, null);
});

test("parseDatavibeEnvelope: Stage 3.5 takes priority over the integer pattern", () => {
  // Both /Stage\s+(3\.5)/ and /Stage\s+([1-7])/ exist; the 3.5 pattern is
  // listed first so callers get the half-stage label, not Stage 3.
  const parsed = parseDatavibeEnvelope("Stage 3.5: 中断");
  assert.equal(parsed.stageLabel, "Stage 3.5");
});

test("parseDatavibeEnvelope: explicit marker beats fallback prose", () => {
  const parsed = parseDatavibeEnvelope("[DATAVIBE_STAGE] 1\n\nbody mentions Stage 7");
  // Explicit marker is "1" → normalized "Stage 1"; fallback would have
  // matched "Stage 7" in the prose, but explicit wins.
  assert.equal(parsed.stageLabel, "Stage 1");
});

test("parseDatavibeEnvelope: gate without explicit status defaults to waiting_for_confirmation", () => {
  // The function infers status when only a gate is present.
  const parsed = parseDatavibeEnvelope("Gate 2 处呈现大纲");
  assert.equal(parsed.gateLabel, "Gate 2");
  assert.equal(parsed.status, "waiting_for_confirmation");
  assert.equal(parsed.isBlocked, true);
});

test("stripDatavibeMarkers: case-insensitive marker removal", () => {
  // Markers use the /i flag so lowercase / mixed-case still strip.
  const cleaned = stripDatavibeMarkers("[datavibe_stage] 1\nbody");
  assert.equal(cleaned.includes("[datavibe_stage]"), false);
  assert.ok(cleaned.includes("body"));
});

test("stripDatavibeMarkers: bold-only line on its own promoted to ####", () => {
  const cleaned = stripDatavibeMarkers("**研究目的**\n说明文字");
  assert.ok(cleaned.startsWith("#### 研究目的"));
});

test("stripDatavibeMarkers: bold with trailing punctuation is NOT promoted", () => {
  // Documents the guard against clobbering "**注意**：xxx" sentences.
  const text = "**注意**：xxx";
  assert.equal(stripDatavibeMarkers(text), text);
});

test("stripDatavibeMarkers: inline bold (not full-line) untouched", () => {
  const text = "段落里有 **inline** 加粗。";
  assert.equal(stripDatavibeMarkers(text), text);
});

test("getLatestDatavibeEnvelope: skips user messages, walks back through assistants", () => {
  const parsed = getLatestDatavibeEnvelope([
    { role: "assistant", content: "[DATAVIBE_STAGE] 2" },
    { role: "user", content: "Stage 7 mentioned" },
    { role: "assistant", content: "no markers, plain text" },
  ]);
  // Latest assistant has no markers; falls back to the prior assistant.
  assert.equal(parsed.stageLabel, "Stage 2");
});

test("getLatestDatavibeEnvelope: empty input returns null badges", () => {
  const parsed = getLatestDatavibeEnvelope([]);
  assert.equal(parsed.stageLabel, null);
  assert.equal(parsed.gateLabel, null);
  assert.equal(parsed.status, null);
});

test("deriveBadgesFromSessionState: case-normalizes status to lowercase", () => {
  const badges = deriveBadgesFromSessionState({ status: "WAITING_FOR_CONFIRMATION" });
  assert.equal(badges.status, "waiting_for_confirmation");
  assert.equal(badges.isBlocked, true);
});

test("deriveBadgesFromSessionState: trims string values", () => {
  const badges = deriveBadgesFromSessionState({
    stage_label: "  Stage 1  ",
    user_action_required: "  confirm  ",
    blocking_reason: "  缺少时间窗口  ",
  });
  assert.equal(badges.stageLabel, "Stage 1");
  assert.equal(badges.userActionRequired, "confirm");
  assert.equal(badges.blockingReason, "缺少时间窗口");
});
