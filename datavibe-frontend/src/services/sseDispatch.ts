/**
 * Per-event SSE handler used by `App.tsx` while a chat turn is in flight.
 *
 * Pulled out of the inline `handleSSEEvent` closure inside `sendMessage`
 * so the dispatch table is readable, individually testable, and gets a
 * single source of truth for each event's side-effect set.
 *
 * Conventions:
 *   - Pure with respect to React state APIs: every effect goes through
 *     the `actions` bag injected by the caller. The function never imports
 *     React directly — it can run from a Node test runner.
 *   - The `sessionRef` value is a *cursor* held by the caller: each handler
 *     that mutates the active session passes a fresh object back through
 *     `actions.replaceSession`, AND updates `sessionRef.current` so the
 *     next event in the same SSE stream sees the latest version. Mirrors
 *     the `let session = ...` pattern that lived inline before.
 */

import type { ResourceInfo } from "./agentSkillTypes.ts";
import type { PhaseName, SessionState, SSEEvent } from "./datavibeApi.ts";
import { logger } from "./logger.ts";
import { createStreamState, type StreamState } from "./streamingState.ts";
import type { ChatSession, ProbeMessage } from "../types.ts";

const MODULE = "sseDispatch";

export interface SseDispatchActions {
  /** Replace the active session in the global sessions list. */
  replaceSession: (next: ChatSession) => void;
  /** Stop the elapsed-time UI + clear `currentTurnStartedAt` on the session. */
  stopLoadingUi: () => void;
  /** Close any active sidecar EventSource. Idempotent. */
  closeThinkingStream: () => void;
  /** Functional setter forwarded straight to React. */
  setStreamState: (
    updater: StreamState | null | ((prev: StreamState | null) => StreamState | null),
  ) => void;
  /** Tear down the main SSE connection. Called on terminal events. */
  closeMainStream: () => void;
  /** Patch the live ``credit_used_percentage`` from the SSE ``credit_status`` event. */
  updateCreditPercentage: (pct: number) => void;
  /** Surface a terminal-error notification (e.g. content-policy reject) as a
   * toast so it's visible above the chat scroll, not just in the static red
   * banner under the input. Optional — tests can omit it. */
  showError?: (message: string) => void;
}

/** SSE ``error.code`` values that signal a terminal app-level rejection — the
 * server intentionally closed the stream and the user must act (rephrase or
 * retry the prompt). Distinguished from transient ``stream_failed`` so the
 * frontend can stop looking like a network outage.
 *
 * - ``content_policy``: input failed safety review; user must rephrase.
 * - ``csip_invalid_marker``: model emitted a malformed CSIP marker on
 *   the initial pass AND on the retry — the workflow state is genuinely
 *   ambiguous, partial output isn't trustworthy as a checkpoint, user
 *   should resend / rephrase. See agent-skill-platform docs/05 §4.4.1.
 *   2026-05-23 final_report incident drove this — model emitted
 *   ``status=waiting_for_choice`` without ``gate=`` field twice in a row.
 */
const TERMINAL_ERROR_CODES = new Set(["content_policy", "csip_invalid_marker"]);

function isTerminalErrorCode(code: string | undefined): boolean {
  return code !== undefined && TERMINAL_ERROR_CODES.has(code);
}

export interface SseDispatchContext {
  /** Mutable cursor pointing at the current shape of the active session. */
  sessionRef: { current: ChatSession };
  actions: SseDispatchActions;
  /**
   * Session id the SSE socket was opened for. When set, any event whose
   * resolved cursor session does NOT match is dropped instead of applied.
   *
   * The platform runs a SINGLE main SSE socket that can outlive a sidebar
   * switch (single-socket model + the ``sseCleanupRef`` early-return guard in
   * App.tsx). Without this check, an owner session's events get written into
   * whatever session the user switched to — streaming text into the wrong
   * bubble, an assistant message appended to the wrong transcript. The cursor
   * itself resolves by owner id, so the owner still gets its updates; this is
   * the belt-and-suspenders backstop. Optional only so unit tests can omit it
   * — production callers MUST pass it.
   */
  ownerSessionId?: string;
}

/**
 * Apply a single SSE event to the current session + transient stream state.
 *
 * Mutates `ctx.sessionRef.current` in place AND forwards the new session via
 * `actions.replaceSession` so the React store reflects it immediately.
 */
export function applySseEvent(event: SSEEvent, ctx: SseDispatchContext): void {
  const { sessionRef, actions, ownerSessionId } = ctx;

  // Session-isolation backstop. The cursor resolves to the socket's owner
  // session, but a single main socket can briefly outlive a sidebar switch —
  // verify the event still belongs to the owner before mutating anything. A
  // mismatch means the user switched away; drop the event rather than write
  // the owner's stream into the now-active session (the cross-session bug).
  // ``debug`` keeps this quiet in prod — drops are expected during switches.
  if (ownerSessionId != null && sessionRef.current.id !== ownerSessionId) {
    logger.debug(MODULE, "dropped cross-session event", {
      event: event.event,
      ownerSessionId,
      cursorSessionId: sessionRef.current.id,
    });
    return;
  }

  switch (event.event) {
    case "session_state":
      handleSessionState(event.data as SessionState, sessionRef, actions);
      return;

    case "message":
      handleMessage(
        event.data as { id?: string; role: string; content: string },
        sessionRef,
        actions,
      );
      return;

    case "phase": {
      const { phase } = event.data as { phase: PhaseName };
      // Reset heartbeat label on phase change so the pill snaps to the static
      // phase label until the next heartbeat arrives.
      //
      // Lazy-create ``streamState`` if it's null. Refresh-mid-turn can land
      // in a window where the SSE subscribed BEFORE the backend producer
      // called ``_register_inflight``: ``turn_resume`` wasn't emitted (no
      // inflight at subscribe time), so streamState stayed null. When the
      // producer later broadcasts ``phase`` / ``text_delta`` / etc., we
      // need to spawn the bubble on demand instead of silently dropping
      // the event — otherwise the whole in-flight UI stays invisible
      // until the next refresh.
      actions.setStreamState((prev) => {
        const base = prev ?? createStreamState(sessionRef.current.id);
        return { ...base, phase, heartbeatLabel: null };
      });
      ensureTurnTimer(sessionRef, actions);
      return;
    }

    case "heartbeat": {
      const { label } = event.data as { label?: string };
      if (typeof label === "string" && label.length > 0) {
        actions.setStreamState((prev) => {
          const base = prev ?? createStreamState(sessionRef.current.id);
          return { ...base, heartbeatLabel: label };
        });
        ensureTurnTimer(sessionRef, actions);
      }
      return;
    }

    case "text_delta": {
      const { delta } = event.data as { delta: string };
      if (typeof delta === "string" && delta.length > 0) {
        actions.setStreamState((prev) => {
          const base = prev ?? createStreamState(sessionRef.current.id);
          return { ...base, deltaText: base.deltaText + delta };
        });
        ensureTurnTimer(sessionRef, actions);
      }
      return;
    }

    case "resources":
      handleResources(event.data as { resources: ResourceInfo[] }, sessionRef, actions);
      return;

    case "done": {
      // Backend `done` = platform run finished (one chat round). Workflow
      // completion is decided by session_state.is_final / status==completed
      // (handled in the session_state branch). Here we only tear down
      // transient UI.
      //
      // ``auto_continue=true`` means backend has spawned the next turn
      // because the workflow was mid-auto-stage (status=in_progress, no
      // gate, user_action=none). Keep the SSE + loading UI in place so
      // the new turn's events stream in seamlessly; the just-finished
      // turn's text was already committed by the preceding ``message``
      // event (handleMessage clears streamState as part of that).
      //
      // ``terminal_reason`` (when present) carries the platform's
      // classification of *why* the turn ended: workflow_complete /
      // awaiting_gate / awaiting_user / auto_continuing / invalid_marker
      // / ambiguous. Field is omitted on older backend/platform builds
      // — keep the legacy path quiet. Logged for diagnostic traceability
      // so post-incident greps can confirm which terminal class the
      // turn landed in without correlating against backend log.
      // Branching beyond this log lives on the components (gate UI is
      // driven by session_state.gate_id; invalid_marker is already
      // surfaced by the preceding ``error code=csip_invalid_marker``
      // event).
      const { auto_continue, terminal_reason, final_message_id } = event.data as {
        done: boolean;
        auto_continue?: boolean;
        terminal_reason?: string;
        final_message_id?: string;
      };
      if (terminal_reason !== undefined) {
        logger.info(MODULE, "done terminal_reason", {
          sessionId: sessionRef.current.id,
          terminal_reason,
          auto_continue: Boolean(auto_continue),
        });
      }
      if (auto_continue) return;
      // Stamp ``lastDoneAt`` BEFORE the teardown so App.tsx's
      // ``turnInFlight`` predicate sees a fresh terminal signal on the
      // next render — distinguishes "current turn finished cleanly with
      // empty prose body" (gate should render) from "refresh mid-turn,
      // sessionState is stale" (gate suppression correct). Both look
      // identical on the lastIsUser / done / currentTurnStartedAt axes
      // before this field was added; see ``ChatSession.lastDoneAt``
      // docstring for the full predicate.
      const currentDone = sessionRef.current;
      // Dropped-``message`` detection by id: the backend advertises the id of
      // the assistant message this turn persisted (``final_message_id``). If
      // it's set but absent from our transcript, the ``message`` frame was
      // lost (full subscriber queue — pubsub is fire-and-forget) and the reply
      // is unrendered though persisted backend-side. Flag the gap so App.tsx's
      // watchdog silently re-fetches instead of stranding the user on a blank
      // turn until a manual refresh. Absent id (empty-prose terminal, or a
      // legacy backend) ⇒ never flag, so the gate strip path keeps ownership.
      const replyMissing =
        typeof final_message_id === "string" &&
        !currentDone.messages.some((m) => m.id === final_message_id);
      const updatedDone: ChatSession = {
        ...currentDone,
        lastDoneAt: Date.now(),
        ...(replyMissing ? { replyMissingAt: Date.now(), replyRecoveryFailed: false } : {}),
      };
      actions.replaceSession(updatedDone);
      sessionRef.current = updatedDone;
      actions.stopLoadingUi();
      actions.closeMainStream();
      actions.closeThinkingStream();
      actions.setStreamState(null);
      return;
    }

    case "waiting":
      actions.stopLoadingUi();
      actions.closeMainStream();
      actions.closeThinkingStream();
      actions.setStreamState(null);
      return;

    case "error":
      handleError(event.data as { error: string; code?: string }, sessionRef, actions);
      return;

    case "tool_call":
    case "tool_result":
      // Raw tool invocations are intentionally hidden from the UI —
      // operators inspect the audit log. Sanitized live progress comes
      // through the separate ``tool_progress`` / ``tool_progress_done``
      // events handled below.
      return;

    case "credit_status": {
      const { credit_used_percentage } = event.data as {
        credit_used_percentage: number;
      };
      if (typeof credit_used_percentage === "number") {
        actions.updateCreditPercentage(credit_used_percentage);
      }
      return;
    }

    case "tool_progress": {
      const { kind, tool_use_id, label, elapsed_ms } = event.data as {
        kind: "kb_query" | "web_fetch";
        tool_use_id: string;
        label: string;
        elapsed_ms?: number;
      };
      if (!tool_use_id || !label) return;
      // Greppable trail in the dev console (and shipped client logs in
      // prod) so audits can verify the platform → backend → frontend
      // path actually delivers these events. Pinned 2026-05-10 — the
      // multi-agent audit flagged the absence of a log line as the
      // reason it couldn't confirm tool_progress was wired.
      logger.info(MODULE, "tool_progress open", { kind, tool_use_id, label });
      // Anchor in browser-clock space: the backend computed elapsed_ms
      // as a same-clock delta (now_in_backend − tool_started_in_backend),
      // and we rebase it via ``Date.now() - elapsed_ms`` so all
      // subsequent ticking (``Date.now() - row.startedAt``) is a
      // browser-self subtraction — immune to browser/backend clock skew.
      // Fall back to ``Date.now()`` when the server omits the field
      // (older backend, or a contract regression — degrades to "0s now"
      // rather than crashing).
      const elapsedMs = typeof elapsed_ms === "number" ? elapsed_ms : 0;
      const startedAt = Date.now() - elapsedMs;
      actions.setStreamState((prev) => {
        // Lazy-create — see the phase handler for the race that drops
        // the event otherwise. The bubble has to exist by the time the
        // toolProgress chip wants to render inside it.
        const base = prev ?? createStreamState(sessionRef.current.id);
        // Idempotent: if a row with this id already exists (e.g.
        // duplicate event from a reconnect), keep the original startedAt
        // and label so the elapsed timer doesn't snap back to 0 and the
        // label doesn't flicker mid-query.
        const existingIdx = base.toolProgress.findIndex((r) => r.toolUseId === tool_use_id);
        if (existingIdx >= 0) {
          // Duplicate from reconnect/replay — preserve startedAt and label
          return base;
        }
        // New tool_use_id: if existing rows from a different tool, clear them
        // (one active tool at a time — prevents stale accumulation).
        const hasDifferentTool = base.toolProgress.some((r) => r.toolUseId !== tool_use_id);
        return {
          ...base,
          toolProgress: hasDifferentTool
            ? [{ toolUseId: tool_use_id, kind, label, startedAt }]
            : [...base.toolProgress, { toolUseId: tool_use_id, kind, label, startedAt }],
        };
      });
      ensureTurnTimer(sessionRef, actions);
      return;
    }

    case "tool_progress_done": {
      const { tool_use_id, ok } = event.data as { tool_use_id: string; ok: boolean };
      if (!tool_use_id) return;
      logger.info(MODULE, "tool_progress close", { tool_use_id, ok });
      actions.setStreamState((prev) => {
        if (!prev) return prev;
        const next = prev.toolProgress.filter((r) => r.toolUseId !== tool_use_id);
        if (next.length === prev.toolProgress.length) return prev;
        return { ...prev, toolProgress: next };
      });
      return;
    }

    case "turn_resume": {
      const { elapsed_ms, accumulated_text } = event.data as {
        elapsed_ms: number;
        accumulated_text: string;
      };
      logger.info(MODULE, "turn_resume", {
        elapsed_ms,
        accumulated_chars: accumulated_text?.length ?? 0,
      });
      const sessionId = sessionRef.current.id;
      // 1. Rebuild the in-flight bubble: streamState went to null on
      //    page refresh; the backend now tells us a turn is still
      //    running, so populate streamState with whatever text the
      //    producer had already streamed before our SSE reconnect.
      actions.setStreamState((prev) => {
        const next: StreamState = prev ?? createStreamState(sessionId);
        return {
          ...next,
          deltaText: accumulated_text ?? "",
        };
      });
      // 2. Restore the "已思考 Ns" anchor in browser-clock space.
      //
      //    Backend computed ``elapsed_ms`` as a same-clock delta
      //    (now_in_backend − turn_started_in_backend); we rebase it as
      //    ``Date.now() - elapsed_ms`` so currentTurnStartedAt lives in
      //    the browser's own clock. The PhasePill ticks via
      //    ``Date.now() - currentTurnStartedAt`` — both sides come from
      //    the same browser clock, so any browser↔backend clock skew
      //    cancels out. Pre-2026-05-23 the backend sent its raw
      //    ``started_at_ms`` epoch and the SPA subtracted across
      //    clocks, producing a constant offset (~3h on misconfigured
      //    container hosts).
      const current = sessionRef.current;
      if (typeof elapsed_ms === "number") {
        const updated: ChatSession = {
          ...current,
          currentTurnStartedAt: Date.now() - Math.max(0, elapsed_ms),
        };
        actions.replaceSession(updated);
        sessionRef.current = updated;
      }
      return;
    }

    case "turn_idle": {
      // Backend connect-replay reconciliation: no producer is running for
      // this session. The authoritative end-of-turn signals (``done`` /
      // ``waiting``) are fire-and-forget and never replayed, so a client
      // that was disconnected when the turn ended (device asleep overnight)
      // reconnects with ``currentTurnStartedAt`` still latched — wall-clock
      // fallback bubble showing 40000+s, confirm buttons disabled, stall
      // watchdog reconnect-looping (geo 2026-06-11 incident; same code
      // lineage). Release the latch.
      //
      // Deliberately does NOT touch streamState: the transient-error path
      // preserves partial output on it (deltaText / tool rows), and wiping
      // that here would lose real work on every idle reconnect.
      logger.info(MODULE, "turn_idle — releasing stale loading latch", {
        sessionId: sessionRef.current.id,
      });
      actions.stopLoadingUi();
      return;
    }

    default:
      // Unknown event names get a no-op so a server-side addition doesn't
      // crash the dispatcher; named handlers above cover everything we
      // currently render.
      return;
  }
}

/** Set ``currentTurnStartedAt`` to ``Date.now()`` if it isn't already set.
 *
 * The authoritative timer source is ``turn_resume``, which carries the
 * producer's ``elapsed_ms`` and lets us anchor at ``Date.now() -
 * elapsed_ms`` in browser-clock space. But when SSE subscribes BEFORE
 * the producer's ``_register_inflight`` call, ``turn_resume`` is skipped
 * and the subsequent live events (``phase`` / ``text_delta`` / etc.)
 * carry no elapsed signal of their own. Falling back to ``Date.now()``
 * loses sub-second accuracy on a refresh that lands during the race
 * window but at least surfaces the timer + bubble so the user knows the
 * model is still working. */
function ensureTurnTimer(sessionRef: { current: ChatSession }, actions: SseDispatchActions): void {
  const current = sessionRef.current;
  if (current.currentTurnStartedAt != null) return;
  const updated: ChatSession = { ...current, currentTurnStartedAt: Date.now() };
  actions.replaceSession(updated);
  sessionRef.current = updated;
}

function handleSessionState(
  state: SessionState,
  sessionRef: { current: ChatSession },
  actions: SseDispatchActions,
): void {
  const current = sessionRef.current;
  const nextDone = state.status === "completed" || (state.is_final ?? false);
  // De-dupe: backend replays ``session_state`` on every (re)connect and
  // also emits it on phase / gate transitions; many of those emit the
  // SAME state object back. Without this guard each one triggers a
  // replaceSession → React commit → App.tsx re-renders → all derived
  // computations re-run. Compare the fields that matter for downstream
  // rendering against the cursor's current view; only proceed when at
  // least one changed.
  const prevState = current.sessionState;
  const fieldsChanged =
    !prevState ||
    prevState.status !== state.status ||
    prevState.is_final !== state.is_final ||
    prevState.stage_id !== state.stage_id ||
    prevState.stage_label !== state.stage_label ||
    prevState.gate_id !== state.gate_id ||
    prevState.gate_label !== state.gate_label ||
    prevState.user_action_required !== state.user_action_required ||
    current.done !== nextDone;
  if (!fieldsChanged) return;
  const updated: ChatSession = {
    ...current,
    sessionState: state,
    done: nextDone,
  };
  actions.replaceSession(updated);
  sessionRef.current = updated;
  // Don't stop the loading UI on session_state alone — the backend replays
  // the last known session_state as the first frame on every (re)connect.
  // ``waiting`` / ``done`` are the authoritative end-of-turn signals.
  if (updated.done) {
    actions.stopLoadingUi();
  }
}

function handleMessage(
  data: { id?: string; role: string; content: string },
  sessionRef: { current: ChatSession },
  actions: SseDispatchActions,
): void {
  const { id, role, content } = data;
  // De-dupe by server id: the backend replays the trailing assistant message
  // on (re)connect so a late subscriber recovers a result missed on the live
  // broadcast. A client that already holds that message (from the GET on
  // session open, or a prior live delivery) must not append a duplicate row.
  // Only de-dupe when the server sent an id — id-less messages can't collide.
  const alreadyHave = id != null && sessionRef.current.messages.some((m) => m.id === id);
  if (content && !alreadyHave) {
    // Snapshot the current session_state onto the message so badge resolution
    // uses the marker, not a regex against the body text. Without this the
    // formatter would scan the prose for "Stage N" and mis-label e.g. a
    // Stage 1 reply as "Stage 3" when the body mentions later stages.
    const current = sessionRef.current;
    const message: ProbeMessage = {
      // Server message id — becomes the optimistic-concurrency token the next
      // send echoes back. A dropped `message` event leaves the client's tail
      // id stale, which the backend then rejects (stale_messages).
      id,
      role: role as "user" | "assistant",
      content,
      timestamp: Date.now(),
      sessionState: current.sessionState ?? null,
    };
    const updated: ChatSession = {
      ...current,
      messages: [...current.messages, message],
      // A reply landing closes any open reply-recovery gap — whether it
      // arrived live, late after the watchdog flagged it, or via the silent
      // re-fetch. Clear both so the recovery card never lingers over a
      // transcript that already shows the answer.
      replyMissingAt: null,
      replyRecoveryFailed: false,
    };
    actions.replaceSession(updated);
    sessionRef.current = updated;
  }
  // Final summary just landed in history → drop the in-flight bubble so we
  // don't double-render the same content. Any open thinking sidecar is closed.
  actions.closeThinkingStream();
  actions.setStreamState(null);
}

function handleResources(
  data: { resources: ResourceInfo[] },
  sessionRef: { current: ChatSession },
  actions: SseDispatchActions,
): void {
  const { resources } = data;
  if (!Array.isArray(resources) || resources.length === 0) return;
  const updated: ChatSession = { ...sessionRef.current, resources };
  actions.replaceSession(updated);
  sessionRef.current = updated;
}

function handleError(
  data: { error: string; code?: string },
  sessionRef: { current: ChatSession },
  actions: SseDispatchActions,
): void {
  const { error: errMsg, code } = data;
  // Show error in the dedicated chip below the input; do NOT append to
  // messages — the SSE re-connect loop would otherwise pollute the chat
  // with duplicate error rows on every retry.
  const current = sessionRef.current;
  if (current.error !== errMsg) {
    const updated: ChatSession = { ...current, error: errMsg };
    actions.replaceSession(updated);
    sessionRef.current = updated;
  }
  // Treat `error` as a terminal turn signal — without stopLoadingUi +
  // closeMainStream the in-flight UI would stay latched (`isLoading=true`,
  // `currentTurnStartedAt` set) while streamState is null, leaving the
  // "Datavibe 工作流执行中…" fallback spinning forever.
  actions.stopLoadingUi();
  actions.closeMainStream();
  actions.closeThinkingStream();

  if (isTerminalErrorCode(code)) {
    // Content-policy reject: the partial output (if any) is typically a
    // refusal preface, and the user has to rephrase anyway. Wipe the
    // bubble so the next attempt starts clean, and add a toast on top
    // of the static banner so the rejection isn't mistaken for a
    // transient network blip.
    actions.setStreamState(null);
    if (actions.showError) {
      actions.showError(errMsg);
    }
  } else {
    // Transient failure (``stream_failed`` / ``interrupted``): preserve
    // the partial output. The accumulated deltaText + tool_progress
    // rows on streamState represent real work — a 320s KB query that
    // generated tokens before the upstream timed out should stay
    // readable, not vanish along with the connection. We clear only the
    // "still streaming" affordances (phase pill / heartbeat label /
    // live-thinking sentinel) so the bubble stops *looking* like
    // it's working; the static error banner from ``current.error``
    // tells the user why it stopped.
    //
    // Pre-fix: ``setStreamState(null)`` here threw away accumulated
    // text on every transient error, conflating "transport hiccup"
    // with "session reset" and making partial results invisible.
    actions.setStreamState((prev) => {
      if (!prev) return prev;
      return {
        ...prev,
        phase: null,
        heartbeatLabel: null,
        thinking: { ...prev.thinking, status: "done" },
      };
    });
  }
}
