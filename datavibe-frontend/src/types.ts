/**
 * Frontend domain types.
 *
 * Pre-launch consolidation: pruned the Scene / ProbeStatus / EvidenceGrade /
 * JTNode / JudgmentTree / Evidence / Adjudication / ResearchOutline shapes
 * that came from the original Gemini-driven research-tree prototype. None of
 * them are reachable from the current SSE-based workflow; if the model later
 * needs structured judgement-tree types they should be redefined inline at
 * the boundary that produces them, not reintroduced as a global vocabulary.
 */

import type { ResourceInfo } from "./services/agentSkillTypes.ts";
import type { SessionState } from "./services/datavibeApi.ts";

export interface ProbeMessage {
  // Server-assigned message id (uuid). Used as the optimistic-concurrency
  // token: the last rendered message's id is sent with the next message so
  // the backend can reject a send made against a stale view (a missed reply).
  // Optional: locally-created optimistic messages get it stamped from the
  // send response a beat later; legacy persisted messages may lack it.
  id?: string;
  role: "user" | "assistant";
  content: string;
  timestamp: number;
  sessionState?: SessionState | null;
}

export interface LoadedResourcePreview {
  resourceId: string;
  mediaType: string;
  content: string;
}

export interface ChatSession {
  /** Backend session_id. Same value as the platform-level identifier on the
   * datavibe-backend side; the frontend uses it as the React key + the
   * argument to every API call. There is no separate "local placeholder
   * id" anymore — sessions only exist after POST /api/sessions returns. */
  id: string;
  title: string;
  messages: ProbeMessage[];
  createdAt: number;
  done: boolean;
  /** Set true only when the user explicitly clicks "确认完成" in the UI.
   * Until then, even if ``done=true`` (platform reached is_final), the
   * session remains open for further questions/revisions. */
  userConfirmedDone?: boolean;
  error: string | null;
  isArchived?: boolean;
  sessionState: SessionState | null;
  resources: ResourceInfo[];
  resourcePreviews?: Record<string, LoadedResourcePreview>;
  /** UNIX ms when the current in-flight turn started — used to render
   *  '已思考 Ns' that survives page refresh. Cleared back to null on
   *  the turn's `done` event. Null when no in-flight turn. */
  currentTurnStartedAt: number | null;
  /** UNIX ms of the most recently received SSE ``done`` event from the
   *  current chat session. Set on every ``done``; not cleared by
   *  ``sendMessage`` (compared against the freshly-appended user
   *  message's timestamp instead).
   *
   *  Used by ``App.tsx`` to disambiguate two states that otherwise look
   *  identical:
   *
   *  - **Refresh mid-turn**: page mounts during an in-flight platform
   *    turn. ``sessionState`` reflects the PRIOR turn's gate; the new
   *    turn hasn't emitted its first marker yet. ``lastIsUser=true``,
   *    no ``done`` for the new turn → gate strip stays suppressed.
   *  - **Empty-prose terminal**: platform emits a state event + done
   *    for the current turn, but ``final_text`` was empty (model output
   *    was mostly the marker), so backend never broadcasts ``message``
   *    and ``lastIsUser`` stays true. Without this field the gate strip
   *    would stay suppressed, blocking the user from advancing.
   *
   *  Comparison rule: ``lastDoneAt > lastUserMessage.timestamp`` ⇒ the
   *  current turn finished → trust ``sessionState`` for gate rendering.
   *
   *  Discovered 2026-05-23 final_report turn (req=168f875f) — gate
   *  rendered correctly on the platform/backend wire but UI showed
   *  "still thinking" indefinitely. */
  lastDoneAt: number | null;
  /** Local-only recovery signal (UNIX ms). Set when a turn's ``done`` event
   *  arrives while the in-flight bubble still holds streamed prose — i.e. the
   *  committing ``message`` frame never reached the client, so the bubble
   *  vanishes leaving no rendered reply (the reply IS persisted backend-side).
   *  A watchdog in ``App.tsx`` arms a 10s timer off this, then silently
   *  re-fetches the session to pull the missed reply without a page reload.
   *  Cleared the moment an assistant reply lands. Null = no gap. */
  replyMissingAt: number | null;
  /** Set true after the silent re-fetch still didn't recover the missing
   *  reply, driving the inline "回复加载异常 · [重试加载] [刷新页面]" card so
   *  the user has a manual escape hatch. Reset on retry / successful load. */
  replyRecoveryFailed?: boolean;
}
