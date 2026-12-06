import { strict as assert } from "node:assert";
import { test } from "node:test";

import type { ChatSession } from "../types.ts";
import type { SSEEvent } from "./datavibeApi.ts";
import type { StreamState } from "./streamingState.ts";
import { applySseEvent, type SseDispatchActions } from "./sseDispatch.ts";

function makeSession(overrides: Partial<ChatSession> = {}): ChatSession {
  return {
    id: "sess-1",
    title: "Test",
    messages: [],
    createdAt: 0,
    done: false,
    error: null,
    sessionState: null,
    resources: [],
    resourcePreviews: {},
    currentTurnStartedAt: null,
    lastDoneAt: null,
    replyMissingAt: null,
    ...overrides,
  };
}

interface CapturingHarness {
  sessionRef: { current: ChatSession };
  actions: SseDispatchActions;
  calls: {
    replaceSession: ChatSession[];
    stopLoadingUi: number;
    closeThinkingStream: number;
    closeMainStream: number;
    streamStateUpdates: Array<StreamState | null | ((p: StreamState | null) => StreamState | null)>;
    creditPercentages: number[];
    showError: string[];
  };
  streamState: StreamState | null;
}

function makeHarness(
  initialSession: ChatSession,
  initialStream: StreamState | null = null,
): CapturingHarness {
  const harness: CapturingHarness = {
    sessionRef: { current: initialSession },
    streamState: initialStream,
    calls: {
      replaceSession: [],
      stopLoadingUi: 0,
      closeThinkingStream: 0,
      closeMainStream: 0,
      streamStateUpdates: [],
      creditPercentages: [],
      showError: [],
    },
    actions: undefined as unknown as SseDispatchActions,
  };
  harness.actions = {
    replaceSession: (s) => {
      harness.calls.replaceSession.push(s);
    },
    stopLoadingUi: () => {
      harness.calls.stopLoadingUi += 1;
    },
    closeThinkingStream: () => {
      harness.calls.closeThinkingStream += 1;
    },
    closeMainStream: () => {
      harness.calls.closeMainStream += 1;
    },
    setStreamState: (updater) => {
      harness.calls.streamStateUpdates.push(updater);
      harness.streamState = typeof updater === "function" ? updater(harness.streamState) : updater;
    },
    updateCreditPercentage: (pct) => {
      harness.calls.creditPercentages.push(pct);
    },
    showError: (msg) => {
      harness.calls.showError.push(msg);
    },
  };
  return harness;
}

test("session_state with status='completed' marks session done and stops UI", () => {
  const harness = makeHarness(makeSession());
  const event: SSEEvent = {
    event: "session_state",
    data: { status: "completed" },
  };
  applySseEvent(event, {
    sessionRef: harness.sessionRef,
    actions: harness.actions,
  });
  assert.equal(harness.calls.replaceSession.length, 1);
  assert.equal(harness.calls.replaceSession[0].done, true);
  assert.equal(harness.calls.stopLoadingUi, 1);
  // sessionRef has been advanced for downstream events.
  assert.equal(harness.sessionRef.current.done, true);
});

test("session_state with non-terminal status does NOT call stopLoadingUi", () => {
  const harness = makeHarness(makeSession());
  const event: SSEEvent = {
    event: "session_state",
    data: { status: "in_progress" },
  };
  applySseEvent(event, {
    sessionRef: harness.sessionRef,
    actions: harness.actions,
  });
  assert.equal(harness.calls.replaceSession.length, 1);
  assert.equal(harness.calls.replaceSession[0].done, false);
  assert.equal(harness.calls.stopLoadingUi, 0);
});

test("cross-session guard: event is dropped when ownerSessionId != cursor session", () => {
  // The single main SSE socket can outlive a sidebar switch — the cursor
  // would then resolve to the session the user switched to (sess-B) while the
  // socket was opened for sess-A. With ownerSessionId set, such events must be
  // dropped, never written into the now-active session.
  const harness = makeHarness(makeSession({ id: "sess-B" }));
  const stateEvent: SSEEvent = { event: "session_state", data: { status: "completed" } };
  applySseEvent(stateEvent, {
    sessionRef: harness.sessionRef,
    actions: harness.actions,
    ownerSessionId: "sess-A",
  });
  const msgEvent: SSEEvent = { event: "message", data: { role: "assistant", content: "leak" } };
  applySseEvent(msgEvent, {
    sessionRef: harness.sessionRef,
    actions: harness.actions,
    ownerSessionId: "sess-A",
  });
  const deltaEvent: SSEEvent = { event: "text_delta", data: { delta: "leak" } };
  applySseEvent(deltaEvent, {
    sessionRef: harness.sessionRef,
    actions: harness.actions,
    ownerSessionId: "sess-A",
  });
  // Nothing applied: no session mutation, no stream text, no UI teardown.
  assert.equal(harness.calls.replaceSession.length, 0);
  assert.equal(harness.calls.streamStateUpdates.length, 0);
  assert.equal(harness.calls.stopLoadingUi, 0);
  assert.equal(harness.streamState, null);
});

test("cross-session guard: event applies when ownerSessionId == cursor session", () => {
  const harness = makeHarness(makeSession({ id: "sess-A" }));
  const event: SSEEvent = { event: "message", data: { role: "assistant", content: "hello" } };
  applySseEvent(event, {
    sessionRef: harness.sessionRef,
    actions: harness.actions,
    ownerSessionId: "sess-A",
  });
  assert.equal(harness.calls.replaceSession.length, 1);
  assert.equal(harness.calls.replaceSession[0].messages.at(-1)?.content, "hello");
});

test("message event appends to messages and clears stream state", () => {
  const harness = makeHarness(
    makeSession({ messages: [{ role: "user", content: "hi", timestamp: 1 }] }),
    {
      sessionId: "sess-1",
      deltaText: "partial",
      phase: null,
      heartbeatLabel: null,
      thinking: { status: "open", text: "", expanded: true },
      toolProgress: [],
    },
  );
  const event: SSEEvent = {
    event: "message",
    data: { role: "assistant", content: "hello back" },
  };
  applySseEvent(event, {
    sessionRef: harness.sessionRef,
    actions: harness.actions,
  });
  const next = harness.calls.replaceSession[0];
  assert.equal(next.messages.length, 2);
  assert.equal(next.messages[1].role, "assistant");
  assert.equal(next.messages[1].content, "hello back");
  // Server message id (when present) is stored — it becomes the next send's
  // optimistic-concurrency token.
  assert.equal(next.messages[1].id, undefined);
  // Stream state should have been cleared (null).
  assert.equal(harness.calls.closeThinkingStream, 1);
  assert.equal(harness.streamState, null);
});

test("message event with an id already present is NOT appended again (connect-replay de-dup)", () => {
  // Backend replays the trailing assistant message on (re)connect so a late
  // subscriber recovers a missed result. A client that already rendered that
  // message (e.g. from the GET on session open) must not get a duplicate row.
  const harness = makeHarness(
    makeSession({
      messages: [{ id: "msg-1", role: "assistant", content: "result", timestamp: 1 }],
    }),
    {
      sessionId: "sess-1",
      deltaText: "partial",
      phase: null,
      heartbeatLabel: null,
      thinking: { status: "open", text: "", expanded: true },
      toolProgress: [],
    },
  );
  const event: SSEEvent = {
    event: "message",
    data: { id: "msg-1", role: "assistant", content: "result" },
  };
  applySseEvent(event, {
    sessionRef: harness.sessionRef,
    actions: harness.actions,
  });
  // No append → no replaceSession from the message branch.
  assert.equal(harness.calls.replaceSession.length, 0);
  // Transient in-flight UI is still torn down.
  assert.equal(harness.calls.closeThinkingStream, 1);
  assert.equal(harness.streamState, null);
});

test("message event with a NEW id still appends even when other messages exist", () => {
  const harness = makeHarness(
    makeSession({ messages: [{ id: "msg-1", role: "assistant", content: "old", timestamp: 1 }] }),
  );
  const event: SSEEvent = {
    event: "message",
    data: { id: "msg-2", role: "assistant", content: "new reply" },
  };
  applySseEvent(event, {
    sessionRef: harness.sessionRef,
    actions: harness.actions,
  });
  const next = harness.calls.replaceSession[0];
  assert.equal(next.messages.length, 2);
  assert.equal(next.messages[1].id, "msg-2");
});

test("message event stores the server id as the next optimistic-concurrency token", () => {
  const harness = makeHarness(makeSession());
  const event: SSEEvent = {
    event: "message",
    data: { id: "msg-abc", role: "assistant", content: "reply" },
  };
  applySseEvent(event, {
    sessionRef: harness.sessionRef,
    actions: harness.actions,
  });
  const next = harness.calls.replaceSession[0];
  assert.equal(next.messages.at(-1)?.id, "msg-abc");
});

test("text_delta accumulates into streamState.deltaText", () => {
  const harness = makeHarness(makeSession(), {
    sessionId: "sess-1",
    deltaText: "abc",
    phase: null,
    heartbeatLabel: null,
    thinking: { status: "open", text: "", expanded: false },
    toolProgress: [],
  });
  applySseEvent(
    { event: "text_delta", data: { delta: "def" } },
    {
      sessionRef: harness.sessionRef,
      actions: harness.actions,
    },
  );
  assert.equal(harness.streamState?.deltaText, "abcdef");
});

test("done event tears down all transient state", () => {
  const harness = makeHarness(makeSession(), {
    sessionId: "sess-1",
    deltaText: "partial",
    phase: "thinking",
    heartbeatLabel: "X",
    thinking: { status: "open", text: "", expanded: true },
    toolProgress: [],
  });
  applySseEvent(
    { event: "done", data: { done: true } },
    {
      sessionRef: harness.sessionRef,
      actions: harness.actions,
    },
  );
  assert.equal(harness.calls.stopLoadingUi, 1);
  assert.equal(harness.calls.closeMainStream, 1);
  assert.equal(harness.calls.closeThinkingStream, 1);
  assert.equal(harness.streamState, null);
});

test("done with auto_continue=true keeps the SSE + loading UI in place", () => {
  // Backend auto-spawns the next turn when a stage ends mid-auto
  // (status=in_progress, no gate, user_action=none). Pre-2026-05-20
  // the frontend tore down its SSE on every ``done`` regardless, so
  // the spawned turn's events never reached it and the user had to
  // refresh. The auto_continue flag tells us to stay subscribed.
  const harness = makeHarness(makeSession(), {
    sessionId: "sess-1",
    deltaText: "partial",
    phase: "thinking",
    heartbeatLabel: "X",
    thinking: { status: "open", text: "", expanded: true },
    toolProgress: [],
  });
  applySseEvent(
    { event: "done", data: { done: true, auto_continue: true } },
    {
      sessionRef: harness.sessionRef,
      actions: harness.actions,
    },
  );
  assert.equal(harness.calls.stopLoadingUi, 0);
  assert.equal(harness.calls.closeMainStream, 0);
  assert.equal(harness.calls.closeThinkingStream, 0);
  // streamState untouched — the preceding ``message`` event is what
  // commits the just-finished turn's text + clears the bubble; the
  // ``done`` handler should not double-clear and must not null out a
  // bubble that's about to receive the next turn's deltas.
  assert.notEqual(harness.streamState, null);
});

test("done with auto_continue=false tears down (same as missing flag)", () => {
  const harness = makeHarness(makeSession(), {
    sessionId: "sess-1",
    deltaText: "partial",
    phase: "thinking",
    heartbeatLabel: "X",
    thinking: { status: "open", text: "", expanded: true },
    toolProgress: [],
  });
  applySseEvent(
    { event: "done", data: { done: true, auto_continue: false } },
    {
      sessionRef: harness.sessionRef,
      actions: harness.actions,
    },
  );
  assert.equal(harness.calls.stopLoadingUi, 1);
  assert.equal(harness.calls.closeMainStream, 1);
  assert.equal(harness.calls.closeThinkingStream, 1);
  assert.equal(harness.streamState, null);
});

test("error event without code (legacy shape) preserves partial output, stops spinners", () => {
  // Pre-fix: any error event nuked streamState, throwing away whatever
  // the model had already streamed (think: a 320s KB call that emitted
  // tokens before the upstream timed out). New semantics treat
  // unknown/missing codes as transient — keep deltaText + toolProgress
  // so the user can read the partial output; clear only the
  // "still streaming" affordances so the bubble stops looking active.
  const harness = makeHarness(makeSession(), {
    sessionId: "sess-1",
    deltaText: "partial answer text…",
    phase: "thinking",
    heartbeatLabel: "梳理思路",
    thinking: { status: "open", text: "partial reasoning", expanded: true },
    toolProgress: [{ toolUseId: "kb-1", kind: "kb_query", label: "knowledge_qa", startedAt: 1 }],
  });
  applySseEvent(
    { event: "error", data: { error: "upstream broke" } },
    {
      sessionRef: harness.sessionRef,
      actions: harness.actions,
    },
  );
  assert.equal(harness.calls.replaceSession[0].error, "upstream broke");
  // Bubble survives; partial output stays readable.
  assert.notEqual(harness.streamState, null);
  assert.equal(harness.streamState?.deltaText, "partial answer text…");
  assert.equal(harness.streamState?.toolProgress.length, 1);
  // "Still streaming" affordances cleared.
  assert.equal(harness.streamState?.phase, null);
  assert.equal(harness.streamState?.heartbeatLabel, null);
  assert.equal(harness.streamState?.thinking.status, "done");
});

test("error event with content_policy code wipes streamState and fires showError toast", () => {
  // Content-policy reject is a terminal app-level decision — the partial
  // output is usually a refusal preface, and the user has to rephrase
  // anyway. Wipe the bubble so the next prompt starts clean.
  const harness = makeHarness(makeSession(), {
    sessionId: "sess-1",
    deltaText: "I cannot help with…",
    phase: null,
    heartbeatLabel: null,
    thinking: { status: "open", text: "", expanded: false },
    toolProgress: [],
  });
  applySseEvent(
    {
      event: "error",
      data: { error: "输入不符合内容政策，请调整后重试。", code: "content_policy" },
    },
    {
      sessionRef: harness.sessionRef,
      actions: harness.actions,
    },
  );
  assert.equal(harness.calls.replaceSession[0].error, "输入不符合内容政策，请调整后重试。");
  assert.equal(harness.streamState, null);
  // Toast fires once with the same message — content_policy is a terminal
  // app-level reject, not a transient retry.
  assert.equal(harness.calls.showError.length, 1);
  assert.equal(harness.calls.showError[0], "输入不符合内容政策，请调整后重试。");
});

test("error event with stream_failed (transient) preserves partial output, no toast", () => {
  // The motivating bug: a 320s knowledge_qa call exceeded the upstream's
  // 300s per-message timeout, surfacing as ``stream_failed``. Before the
  // fix the SPA wiped the in-flight bubble along with everything the
  // model had streamed up to that point — burning real spend with no UI
  // trace. After: the bubble stays so partial output remains readable
  // until the user retries; transient codes also don't trigger a toast
  // since transport-flap toasts are noise.
  const harness = makeHarness(makeSession(), {
    sessionId: "sess-1",
    deltaText: "I have searched for…",
    phase: "tool_use",
    heartbeatLabel: "在知识库里查找",
    thinking: { status: "open", text: "reasoning so far", expanded: true },
    toolProgress: [{ toolUseId: "kb-1", kind: "kb_query", label: "knowledge_qa", startedAt: 1 }],
  });
  applySseEvent(
    {
      event: "error",
      data: { error: "Service temporarily unavailable.", code: "stream_failed" },
    },
    {
      sessionRef: harness.sessionRef,
      actions: harness.actions,
    },
  );
  assert.equal(harness.calls.replaceSession[0].error, "Service temporarily unavailable.");
  assert.equal(harness.calls.showError.length, 0);
  // streamState preserved, "still streaming" affordances cleared.
  assert.notEqual(harness.streamState, null);
  assert.equal(harness.streamState?.deltaText, "I have searched for…");
  assert.equal(harness.streamState?.toolProgress.length, 1);
  assert.equal(harness.streamState?.phase, null);
  assert.equal(harness.streamState?.heartbeatLabel, null);
  assert.equal(harness.streamState?.thinking.status, "done");
  // Transport torn down — sockets are dead either way; only the visible
  // state survives.
  assert.equal(harness.calls.stopLoadingUi, 1);
  assert.equal(harness.calls.closeMainStream, 1);
  assert.equal(harness.calls.closeThinkingStream, 1);
});

test("error event without code (legacy shape) does NOT fire toast", () => {
  const harness = makeHarness(makeSession());
  applySseEvent(
    { event: "error", data: { error: "upstream broke" } },
    {
      sessionRef: harness.sessionRef,
      actions: harness.actions,
    },
  );
  assert.equal(harness.calls.replaceSession[0].error, "upstream broke");
  assert.equal(harness.calls.showError.length, 0);
});

test("error event with csip_invalid_marker code is terminal — wipes streamState + fires toast", () => {
  // Platform-side: model emitted a malformed CSIP marker on the initial
  // pass AND on the retry. The workflow state is genuinely ambiguous;
  // partial deltas are based on an undefined state and shouldn't read
  // as a checkpoint. Same treatment as content_policy — terminal, wipe
  // the bubble, surface a toast so it isn't mistaken for a network blip.
  // Discovered by 2026-05-23 final_report turn req=e7c3052c where two
  // consecutive turns emitted ``status=waiting_for_choice`` without the
  // required ``gate=`` field; before this code path that surfaced as a
  // silent ambiguous done.
  const harness = makeHarness(makeSession(), {
    sessionId: "sess-1",
    deltaText: "Some intermediate text…",
    phase: "thinking",
    heartbeatLabel: "思考",
    thinking: { status: "open", text: "", expanded: false },
    toolProgress: [],
  });
  applySseEvent(
    {
      event: "error",
      data: {
        error: "模型未能给出明确的工作流状态，请重发消息。",
        code: "csip_invalid_marker",
      },
    },
    {
      sessionRef: harness.sessionRef,
      actions: harness.actions,
    },
  );
  assert.equal(harness.calls.replaceSession[0].error, "模型未能给出明确的工作流状态，请重发消息。");
  assert.equal(harness.streamState, null);
  assert.equal(harness.calls.showError.length, 1);
  assert.equal(harness.calls.showError[0], "模型未能给出明确的工作流状态，请重发消息。");
});

test("done event with terminal_reason still tears down and is silent on the wire", () => {
  // ``terminal_reason`` is informational — the actual UI tear-down is
  // unchanged from the auto_continue=false path. This test pins that the
  // new field doesn't accidentally alter the side-effect set; downstream
  // UI components branch off ``session.sessionState`` (gate UI), not the
  // terminal_reason directly.
  const harness = makeHarness(makeSession(), {
    sessionId: "sess-1",
    deltaText: "partial",
    phase: "thinking",
    heartbeatLabel: "X",
    thinking: { status: "open", text: "", expanded: true },
    toolProgress: [],
  });
  applySseEvent(
    {
      event: "done",
      data: {
        done: true,
        auto_continue: false,
        terminal_reason: "awaiting_gate",
      },
    },
    {
      sessionRef: harness.sessionRef,
      actions: harness.actions,
    },
  );
  // Same side-effects as the no-terminal_reason case.
  assert.equal(harness.calls.stopLoadingUi, 1);
  assert.equal(harness.calls.closeMainStream, 1);
  assert.equal(harness.calls.closeThinkingStream, 1);
  assert.equal(harness.streamState, null);
});

test("done stamps lastDoneAt to disambiguate empty prose terminal from mid-turn refresh", () => {
  // Empty-prose terminal scenario (2026-05-23 final_report turn
  // req=168f875f): platform emits state + done for the current turn,
  // but final_text is empty after marker stripping, so backend never
  // broadcasts ``message``. Without lastDoneAt, App.tsx's
  // ``lastIsUser && !done`` predicate suppresses the gate strip
  // forever — user sees "still thinking" UI on a turn that's actually
  // awaiting their input.
  const t0 = Date.now();
  const harness = makeHarness(makeSession());
  applySseEvent(
    { event: "done", data: { done: true, auto_continue: false } },
    {
      sessionRef: harness.sessionRef,
      actions: harness.actions,
    },
  );
  // lastDoneAt set to a recent timestamp.
  const replacements = harness.calls.replaceSession;
  const withLastDone = replacements.find((s) => s.lastDoneAt != null);
  assert.ok(withLastDone, "replaceSession should have been called with lastDoneAt set");
  assert.ok((withLastDone.lastDoneAt ?? 0) >= t0);
});

test("done with terminal_reason=auto_continuing does NOT stamp lastDoneAt (turn isn't actually done from UI perspective)", () => {
  // ``auto_continuing`` means backend will spawn the next turn; we keep
  // the SSE open. ``lastDoneAt`` semantically marks "current chat round
  // ended from the user's perspective", which isn't true mid-auto-stage.
  // Skipping the stamp keeps the UI predicate from prematurely
  // unblocking the action strip between Stage 4 and Stage 5.
  const harness = makeHarness(makeSession(), {
    sessionId: "sess-1",
    deltaText: "stage N work",
    phase: "thinking",
    heartbeatLabel: "X",
    thinking: { status: "open", text: "", expanded: true },
    toolProgress: [],
  });
  applySseEvent(
    {
      event: "done",
      data: { done: true, auto_continue: true, terminal_reason: "auto_continuing" },
    },
    {
      sessionRef: harness.sessionRef,
      actions: harness.actions,
    },
  );
  // No session replacement with lastDoneAt because the auto_continue
  // path returns before the stamp.
  const replacements = harness.calls.replaceSession;
  const withLastDone = replacements.find((s) => s.lastDoneAt != null);
  assert.equal(withLastDone, undefined);
});

test("done with terminal_reason=auto_continuing keeps SSE open (mirrors auto_continue=true)", () => {
  // ``auto_continuing`` terminal_reason corresponds to backend's
  // _should_auto_continue returning True. The auto_continue flag is the
  // authoritative control signal (it's what triggers the spawn); test that
  // the existing keep-alive path still wins regardless of terminal_reason.
  const harness = makeHarness(makeSession(), {
    sessionId: "sess-1",
    deltaText: "stage N work",
    phase: "thinking",
    heartbeatLabel: "X",
    thinking: { status: "open", text: "", expanded: true },
    toolProgress: [],
  });
  applySseEvent(
    {
      event: "done",
      data: {
        done: true,
        auto_continue: true,
        terminal_reason: "auto_continuing",
      },
    },
    {
      sessionRef: harness.sessionRef,
      actions: harness.actions,
    },
  );
  assert.equal(harness.calls.stopLoadingUi, 0);
  assert.equal(harness.calls.closeMainStream, 0);
  assert.equal(harness.calls.closeThinkingStream, 0);
  assert.notEqual(harness.streamState, null);
});

test("error event with same message is idempotent (no replaceSession spam)", () => {
  const harness = makeHarness(makeSession({ error: "same" }), {
    sessionId: "sess-1",
    deltaText: "",
    phase: null,
    heartbeatLabel: null,
    thinking: { status: "open", text: "", expanded: false },
    toolProgress: [],
  });
  applySseEvent(
    { event: "error", data: { error: "same" } },
    {
      sessionRef: harness.sessionRef,
      actions: harness.actions,
    },
  );
  // No re-write since the error string didn't change; SSE reconnect retry
  // would otherwise pollute history with duplicate errors on every retry.
  assert.equal(harness.calls.replaceSession.length, 0);
});

test("resources event with empty list is a no-op", () => {
  const harness = makeHarness(
    makeSession({
      resources: [
        {
          resource_id: "r1",
          media_type: "text/markdown",
          filename: "x.md",
          download_url: "/x",
          role: "artifact",
        },
      ],
    }),
  );
  applySseEvent(
    { event: "resources", data: { resources: [] } },
    {
      sessionRef: harness.sessionRef,
      actions: harness.actions,
    },
  );
  assert.equal(harness.calls.replaceSession.length, 0);
});

test("tool_call and tool_result are silently ignored", () => {
  const harness = makeHarness(makeSession());
  applySseEvent(
    { event: "tool_call", data: { name: "shell", input_preview: "ls" } },
    { sessionRef: harness.sessionRef, actions: harness.actions },
  );
  applySseEvent(
    { event: "tool_result", data: { name: "shell", len: 42, is_error: false } },
    { sessionRef: harness.sessionRef, actions: harness.actions },
  );
  assert.equal(harness.calls.replaceSession.length, 0);
  assert.equal(harness.calls.streamStateUpdates.length, 0);
});

test("phase event resets heartbeatLabel", () => {
  const harness = makeHarness(makeSession(), {
    sessionId: "sess-1",
    deltaText: "",
    phase: "tool_use",
    heartbeatLabel: "old label",
    thinking: { status: "open", text: "", expanded: false },
    toolProgress: [],
  });
  applySseEvent(
    { event: "phase", data: { phase: "thinking" } },
    { sessionRef: harness.sessionRef, actions: harness.actions },
  );
  assert.equal(harness.streamState?.phase, "thinking");
  assert.equal(harness.streamState?.heartbeatLabel, null);
});

test("unknown event types are no-ops", () => {
  const harness = makeHarness(makeSession());
  applySseEvent(
    { event: "someFutureEvent", data: { x: 1 } },
    {
      sessionRef: harness.sessionRef,
      actions: harness.actions,
    },
  );
  assert.equal(harness.calls.replaceSession.length, 0);
  assert.equal(harness.calls.streamStateUpdates.length, 0);
});

// ---------------------------------------------------------------------------
// tool_progress / tool_progress_done — KB / web fetch live status rows
// ---------------------------------------------------------------------------
//
// Pinned 2026-05-10. Platform emits these for whitelisted long-running
// tools so the SPA can render a per-tool row instead of leaving the
// generic "调用工具" rotator on screen for 5 minutes.

test("tool_progress event appends a row keyed by tool_use_id", () => {
  const harness = makeHarness(makeSession(), {
    sessionId: "sess-1",
    deltaText: "",
    phase: "tool_use",
    heartbeatLabel: null,
    thinking: { status: "open", text: "", expanded: true },
    toolProgress: [],
  });
  applySseEvent(
    {
      event: "tool_progress",
      data: { kind: "kb_query", tool_use_id: "kb-1", label: "知识库查询：海淀学区" },
    },
    { sessionRef: harness.sessionRef, actions: harness.actions },
  );
  assert.equal(harness.streamState?.toolProgress.length, 1);
  const row = harness.streamState.toolProgress[0];
  assert.equal(row.toolUseId, "kb-1");
  assert.equal(row.kind, "kb_query");
  assert.equal(row.label, "知识库查询：海淀学区");
  assert.ok(row.startedAt > 0);
});

test("tool_progress anchors startedAt in browser-clock space via elapsed_ms (refresh-replay safe + clock-skew immune)", () => {
  // After a page refresh, the EventChannel backlog replays the original
  // tool_progress with the backend's recomputed ``elapsed_ms`` (a
  // same-clock delta in backend wall-clock space). The client rebases
  // it as ``Date.now() - elapsed_ms`` so the row's startedAt lives in
  // the browser's own clock — subsequent ticks (Date.now() - startedAt)
  // are pure browser-self subtractions, immune to browser↔backend skew.
  // Pre-2026-05-23: server sent ``started_at`` (absolute epoch ms) and
  // the SPA used it directly → any container clock drift surfaced as a
  // constant offset on the elapsed counter.
  const harness = makeHarness(makeSession(), {
    sessionId: "sess-1",
    deltaText: "",
    phase: null,
    heartbeatLabel: null,
    thinking: { status: "open", text: "", expanded: true },
    toolProgress: [],
  });
  const before = Date.now();
  applySseEvent(
    {
      event: "tool_progress",
      data: {
        kind: "kb_query",
        tool_use_id: "kb-1",
        label: "知识库查询：海淀学区",
        elapsed_ms: 30_000, // KB call started 30s ago in backend's clock
      },
    },
    { sessionRef: harness.sessionRef, actions: harness.actions },
  );
  const after = Date.now();
  const got = harness.streamState!.toolProgress[0].startedAt;
  // Anchor sits 30s before the receive instant, in the browser's clock.
  // Bound with the receive-time window to absorb ms-scale scheduling jitter.
  assert.ok(
    got >= before - 30_000 && got <= after - 30_000,
    `expected anchor in [${before - 30_000}, ${after - 30_000}], got ${got}`,
  );
});

test("tool_progress falls back to elapsed_ms=0 when server omits the field", () => {
  // Defensive degrade: older backend or a contract regression. Row
  // renders with startedAt ≈ Date.now() (chip shows "0s" and ticks
  // from there) rather than crashing the dispatcher.
  const before = Date.now();
  const harness = makeHarness(makeSession(), {
    sessionId: "sess-1",
    deltaText: "",
    phase: null,
    heartbeatLabel: null,
    thinking: { status: "open", text: "", expanded: true },
    toolProgress: [],
  });
  applySseEvent(
    {
      event: "tool_progress",
      data: { kind: "kb_query", tool_use_id: "kb-1", label: "no ts" },
    },
    { sessionRef: harness.sessionRef, actions: harness.actions },
  );
  const after = Date.now();
  const got = harness.streamState!.toolProgress[0].startedAt;
  assert.ok(got >= before && got <= after, `expected ${before}..${after}, got ${got}`);
});

test("tool_progress is idempotent — duplicate id does not reset startedAt", () => {
  // SSE reconnect can replay the same event. Preserve the original
  // startedAt so the elapsed timer in the UI doesn't snap back to 0s
  // mid-query.
  const original = Date.now() - 5000;
  const harness = makeHarness(makeSession(), {
    sessionId: "sess-1",
    deltaText: "",
    phase: "tool_use",
    heartbeatLabel: null,
    thinking: { status: "open", text: "", expanded: true },
    toolProgress: [
      { toolUseId: "kb-1", kind: "kb_query", label: "old label", startedAt: original },
    ],
  });
  applySseEvent(
    {
      event: "tool_progress",
      data: { kind: "kb_query", tool_use_id: "kb-1", label: "new label" },
    },
    { sessionRef: harness.sessionRef, actions: harness.actions },
  );
  assert.equal(harness.streamState?.toolProgress.length, 1);
  assert.equal(harness.streamState?.toolProgress[0].startedAt, original);
  assert.equal(harness.streamState?.toolProgress[0].label, "old label");
});

test("tool_progress_done removes the matching row", () => {
  const harness = makeHarness(makeSession(), {
    sessionId: "sess-1",
    deltaText: "",
    phase: "tool_use",
    heartbeatLabel: null,
    thinking: { status: "open", text: "", expanded: true },
    toolProgress: [
      { toolUseId: "kb-1", kind: "kb_query", label: "kb 1", startedAt: 1 },
      { toolUseId: "kb-2", kind: "kb_query", label: "kb 2", startedAt: 2 },
    ],
  });
  applySseEvent(
    { event: "tool_progress_done", data: { tool_use_id: "kb-1", ok: true } },
    { sessionRef: harness.sessionRef, actions: harness.actions },
  );
  assert.equal(harness.streamState?.toolProgress.length, 1);
  assert.equal(harness.streamState?.toolProgress[0].toolUseId, "kb-2");
});

test("tool_progress_done for unknown tool_use_id is a no-op (no state churn)", () => {
  const harness = makeHarness(makeSession(), {
    sessionId: "sess-1",
    deltaText: "",
    phase: "tool_use",
    heartbeatLabel: null,
    thinking: { status: "open", text: "", expanded: true },
    toolProgress: [{ toolUseId: "kb-1", kind: "kb_query", label: "kb 1", startedAt: 1 }],
  });
  const beforeUpdates = harness.calls.streamStateUpdates.length;
  applySseEvent(
    { event: "tool_progress_done", data: { tool_use_id: "nope", ok: true } },
    { sessionRef: harness.sessionRef, actions: harness.actions },
  );
  // Setter is called with a function but the function returns prev unchanged
  // when no row matches; ``streamState`` reference is preserved.
  assert.equal(harness.streamState?.toolProgress.length, 1);
  assert.equal(harness.streamState?.toolProgress[0].toolUseId, "kb-1");
  // One setStreamState call IS made (with the no-op updater) — that's
  // expected since the dispatcher always calls the setter; React-side
  // bailout via Object.is(prev, prev) prevents re-render.
  assert.equal(harness.calls.streamStateUpdates.length, beforeUpdates + 1);
});

// ---------------------------------------------------------------------------
// turn_resume — mid-turn refresh recovery (pinned 2026-05-11)
// ---------------------------------------------------------------------------

test("turn_resume rebuilds streamState from null (refresh case) and anchors the timer in browser-clock space", () => {
  // Page refresh = streamState is null when SSE reconnects. The backend
  // immediately tells us "there's a turn that's been running for
  // elapsed_ms (in my own clock)". We must:
  //   1. recreate streamState so the in-flight bubble renders
  //   2. populate deltaText with what's already been streamed
  //   3. set session.currentTurnStartedAt = Date.now() - elapsed_ms so
  //      "已思考 Ns" picks up the original elapsed in browser-clock
  //      space (subsequent ticks are pure browser-self subtractions →
  //      immune to browser/backend clock skew).
  const harness = makeHarness(makeSession({ id: "sess-refresh" }), null);
  const before = Date.now();
  applySseEvent(
    {
      event: "turn_resume",
      data: { elapsed_ms: 12_000, accumulated_text: "已生成部分内容…" },
    },
    { sessionRef: harness.sessionRef, actions: harness.actions },
  );
  const after = Date.now();
  assert.ok(harness.streamState, "streamState must exist after turn_resume");
  assert.equal(harness.streamState?.sessionId, "sess-refresh");
  assert.equal(harness.streamState?.deltaText, "已生成部分内容…");
  assert.equal(harness.calls.replaceSession.length, 1);
  const anchor = harness.calls.replaceSession[0].currentTurnStartedAt;
  assert.ok(
    anchor != null && anchor >= before - 12_000 && anchor <= after - 12_000,
    `expected anchor in [${before - 12_000}, ${after - 12_000}], got ${anchor}`,
  );
});

test("turn_resume preserves existing streamState fields, only updates deltaText", () => {
  // Live SSE (not a refresh) is unlikely but defensive: if streamState
  // is already populated, we only inject the accumulated text, NOT
  // overwrite phase / thinking / toolProgress accumulators.
  const harness = makeHarness(makeSession(), {
    sessionId: "sess-1",
    deltaText: "previous local delta",
    phase: "thinking",
    heartbeatLabel: "梳理思路",
    thinking: { status: "open", text: "already-shown thinking", expanded: true },
    toolProgress: [{ toolUseId: "kb-1", kind: "kb_query", label: "kb call", startedAt: 1 }],
  });
  applySseEvent(
    {
      event: "turn_resume",
      data: { elapsed_ms: 12_000, accumulated_text: "backend-says-this" },
    },
    { sessionRef: harness.sessionRef, actions: harness.actions },
  );
  assert.equal(harness.streamState?.deltaText, "backend-says-this");
  assert.equal(harness.streamState?.phase, "thinking");
  assert.equal(harness.streamState?.heartbeatLabel, "梳理思路");
  assert.equal(harness.streamState?.thinking.text, "already-shown thinking");
  assert.equal(harness.streamState?.toolProgress.length, 1);
});

// ---------------------------------------------------------------------------
// turn_idle — connect-replay reconciliation (geo 2026-06-11 incident; same
// code lineage). The backend emits this at subscribe time when NO producer
// is running, so a client that slept through the turn's terminal ``done``
// releases its stale loading latch instead of showing a 40000+s wall-clock
// bubble with confirm buttons disabled.
// ---------------------------------------------------------------------------

test("turn_idle releases the loading latch via stopLoadingUi", () => {
  const harness = makeHarness(makeSession({ currentTurnStartedAt: 1_000_000 }), null);
  applySseEvent(
    { event: "turn_idle", data: {} },
    { sessionRef: harness.sessionRef, actions: harness.actions },
  );
  assert.equal(harness.calls.stopLoadingUi, 1);
  // The socket stays open (idle session parked at a gate keeps its
  // 30s-ping connection, same as a fresh page load).
  assert.equal(harness.calls.closeMainStream, 0);
});

test("turn_idle does NOT touch streamState (preserved partial output survives)", () => {
  // The transient-error path keeps partial output (deltaText / tool rows)
  // on streamState after a stream_failed. A reconnect to the now-idle
  // session emits turn_idle — it must not wipe that preserved work.
  const harness = makeHarness(makeSession(), {
    sessionId: "sess-1",
    deltaText: "partial output worth keeping",
    phase: null,
    heartbeatLabel: null,
    thinking: { status: "done", text: "", expanded: false },
    toolProgress: [],
  });
  applySseEvent(
    { event: "turn_idle", data: {} },
    { sessionRef: harness.sessionRef, actions: harness.actions },
  );
  assert.equal(harness.calls.streamStateUpdates.length, 0);
  assert.equal(harness.streamState?.deltaText, "partial output worth keeping");
});

// ---------------------------------------------------------------------------
// Reply-recovery gap detection — ``done`` advertises ``final_message_id`` and
// the client flags a gap when that id is absent from its transcript (dropped
// ``message`` frame). By id, NOT by streamState/deltaText heuristics.
// ---------------------------------------------------------------------------

function userTailSession() {
  return makeSession({
    messages: [{ id: "u1", role: "user", content: "hi", timestamp: 1 }],
  });
}

test("done with final_message_id absent from transcript flags replyMissingAt", () => {
  const harness = makeHarness(userTailSession(), null);
  applySseEvent(
    { event: "done", data: { done: true, final_message_id: "a-dropped" } },
    { sessionRef: harness.sessionRef, actions: harness.actions },
  );
  assert.equal(typeof harness.sessionRef.current.replyMissingAt, "number");
  assert.equal(harness.sessionRef.current.replyRecoveryFailed, false);
  assert.equal(harness.streamState, null);
});

test("done with final_message_id already in transcript does NOT flag a gap", () => {
  // The ``message`` frame was delivered (handleMessage appended id "a1") →
  // done's id matches a row we hold → nothing missing.
  const harness = makeHarness(
    makeSession({
      messages: [
        { id: "u1", role: "user", content: "hi", timestamp: 1 },
        { id: "a1", role: "assistant", content: "answer", timestamp: 2 },
      ],
    }),
    null,
  );
  applySseEvent(
    { event: "done", data: { done: true, final_message_id: "a1" } },
    { sessionRef: harness.sessionRef, actions: harness.actions },
  );
  assert.equal(harness.sessionRef.current.replyMissingAt, null);
});

test("done WITHOUT final_message_id (empty-prose terminal / legacy) does NOT flag", () => {
  // No id advertised ⇒ either an empty-prose terminal (gate strip owns it) or
  // an older backend. Never trip recovery.
  const harness = makeHarness(userTailSession(), {
    sessionId: "sess-1",
    deltaText: "some streamed text",
    phase: "thinking",
    heartbeatLabel: null,
    thinking: { status: "open", text: "", expanded: false },
    toolProgress: [],
  });
  applySseEvent(
    { event: "done", data: { done: true } },
    { sessionRef: harness.sessionRef, actions: harness.actions },
  );
  assert.equal(harness.sessionRef.current.replyMissingAt, null);
  assert.equal(harness.streamState, null);
});

test("a landing assistant message clears an open reply-recovery gap", () => {
  const harness = makeHarness(
    makeSession({
      messages: [{ id: "u1", role: "user", content: "hi", timestamp: 1 }],
      replyMissingAt: 123,
      replyRecoveryFailed: true,
    }),
    null,
  );
  applySseEvent(
    { event: "message", data: { id: "a1", role: "assistant", content: "the answer" } },
    { sessionRef: harness.sessionRef, actions: harness.actions },
  );
  assert.equal(harness.sessionRef.current.replyMissingAt, null);
  assert.equal(harness.sessionRef.current.replyRecoveryFailed, false);
  assert.equal(harness.sessionRef.current.messages.at(-1)?.role, "assistant");
});

// ---------------------------------------------------------------------------
// Lazy-create streamState — covers the race where SSE subscribes BEFORE
// the backend producer's _register_inflight call. In that window
// turn_resume is skipped (no inflight at subscribe time), so the
// subsequent live events (phase / text_delta / tool_progress) have to
// spawn the in-flight bubble on demand. Without this, the events get
// dropped silently and the user sees a frozen blank UI.
// ---------------------------------------------------------------------------

test("phase lazy-creates streamState when null (refresh race)", () => {
  const harness = makeHarness(makeSession(), null);
  applySseEvent(
    { event: "phase", data: { phase: "thinking" } },
    {
      sessionRef: harness.sessionRef,
      actions: harness.actions,
    },
  );
  assert.notEqual(harness.streamState, null);
  assert.equal(harness.streamState?.phase, "thinking");
  // And the turn timer is set so "已思考 Ns" can render.
  assert.notEqual(harness.sessionRef.current.currentTurnStartedAt, null);
});

test("text_delta lazy-creates streamState when null and sets turn timer", () => {
  const harness = makeHarness(makeSession({ currentTurnStartedAt: null }), null);
  assert.equal(harness.sessionRef.current.currentTurnStartedAt, null);
  applySseEvent(
    { event: "text_delta", data: { delta: "first chunk" } },
    {
      sessionRef: harness.sessionRef,
      actions: harness.actions,
    },
  );
  assert.notEqual(harness.streamState, null);
  assert.equal(harness.streamState?.deltaText, "first chunk");
  assert.notEqual(harness.sessionRef.current.currentTurnStartedAt, null);
});

test("tool_progress lazy-creates streamState when null", () => {
  const harness = makeHarness(makeSession(), null);
  applySseEvent(
    {
      event: "tool_progress",
      data: { kind: "web_fetch", tool_use_id: "T-1", label: "fetching example.com" },
    },
    { sessionRef: harness.sessionRef, actions: harness.actions },
  );
  assert.notEqual(harness.streamState, null);
  assert.equal(harness.streamState?.toolProgress.length, 1);
  assert.equal(harness.streamState?.toolProgress[0].toolUseId, "T-1");
});

test("ensureTurnTimer does NOT overwrite an existing currentTurnStartedAt", () => {
  // turn_resume already anchored currentTurnStartedAt via
  // ``Date.now() - elapsed_ms``; subsequent phase/text_delta events
  // must not clobber that with a fresh Date.now() (would snap the
  // elapsed counter back to 0s).
  const harness = makeHarness(makeSession({ currentTurnStartedAt: 1_000_000 }), null);
  applySseEvent(
    { event: "text_delta", data: { delta: "x" } },
    {
      sessionRef: harness.sessionRef,
      actions: harness.actions,
    },
  );
  assert.equal(harness.sessionRef.current.currentTurnStartedAt, 1_000_000);
});

test("credit_status event forwards percentage to action", () => {
  const harness = makeHarness(makeSession());
  applySseEvent(
    { event: "credit_status", data: { credit_used_percentage: 90.25 } },
    {
      sessionRef: harness.sessionRef,
      actions: harness.actions,
    },
  );
  assert.deepEqual(harness.calls.creditPercentages, [90.25]);
});

test("credit_status with non-number is ignored", () => {
  const harness = makeHarness(makeSession());
  applySseEvent(
    // Malformed payload — backend should never send this, but a stray
    // null shouldn't crash the dispatcher.
    {
      event: "credit_status",
      data: { credit_used_percentage: null as unknown as number },
    },
    { sessionRef: harness.sessionRef, actions: harness.actions },
  );
  assert.equal(harness.calls.creditPercentages.length, 0);
});
