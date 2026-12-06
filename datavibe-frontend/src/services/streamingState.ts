/**
 * Transient streaming state used by the chat panel during an in-flight turn.
 *
 * Lives only while a turn is open (cleared on `done`/`waiting`/error/new turn).
 * Intentionally NOT persisted to localStorage — surviving a page refresh
 * mid-stream would mean replaying stale partial text on reload.
 */

import type { PhaseName } from "./datavibeApi.ts";

export interface ThinkingPaneState {
  /** User has expanded the pane → we have an open EventSource. */
  expanded: boolean;
  /** Sidecar lifecycle. */
  status: "idle" | "open" | "done";
  text: string;
}

export interface ToolProgressRow {
  toolUseId: string;
  kind: "kb_query" | "web_fetch";
  label: string;
  /** Wall-clock when the row opened — used by the pill to render an
   *  elapsed timer (Date.now() - startedAt). */
  startedAt: number;
}

export interface StreamState {
  sessionId: string;
  phase: PhaseName | null;
  /**
   * Server-rotated placeholder text from the latest `heartbeat` event.
   * Takes precedence over the static PHASE_LABELS mapping while a turn
   * is in flight so the user sees motion every ~1s during quiet stretches
   * (LLM thinking, tool execution silence). null until the first heartbeat.
   */
  heartbeatLabel: string | null;
  /**
   * Accumulated text from `text_delta` events. Replaced wholesale by the
   * final `message` payload — see contract §"Frontend → Frontend".
   */
  deltaText: string;
  thinking: ThinkingPaneState;
  /**
   * Active long-running tool rows. One entry per ``tool_use_id`` for
   * which a ``tool_progress`` arrived without a matching
   * ``tool_progress_done`` yet. Cleared on done event or turn end.
   * Order is insertion order — newer rows append at the bottom of the
   * list so the user sees what just started, not what's been hanging
   * the longest.
   */
  toolProgress: ToolProgressRow[];
}

/** Static fallback labels for the in-flight pill when no heartbeat
 *  has arrived yet. Keep terse — these render in a 6-char chip. */
export const PHASE_LABELS: Record<PhaseName, string> = {
  thinking: "正在沉思",
  tool_use: "调用工具",
  text: "撰写回复",
  finalizing: "整理输出",
};

/**
 * Phase-keyed pool of "fake-thinking" sentences that rotate while the
 * thinking pane is empty (no real ThinkingBlock yet) — mimics how
 * production AI chat apps fill the silent gap with varied "the model is
 * working" text instead of a single static phrase. Server-side
 * heartbeat label is shorter (pill text) — these are sentence-length
 * for the pane interior.
 */
export const THINKING_ROTATION: Record<PhaseName, string[]> = {
  thinking: [
    "正在梳理思路与上下文…",
    "在脑中搭建假设与反例…",
    "权衡多个候选方向…",
    "回想已知证据并比对…",
    "组织答案的核心结构…",
    "检视边界条件与例外…",
  ],
  tool_use: [
    "调用工具检索资料…",
    "查询相关上下文中…",
    "等待外部数据返回…",
    "整理工具输出片段…",
    "比对多源信息一致性…",
  ],
  text: ["撰写回复段落中…", "逐句润色措辞…", "组织语言与节奏…", "校对术语与引用…"],
  finalizing: ["收尾整理输出…", "校验产出完整性…", "准备最终答复…"],
};

export const createStreamState = (sessionId: string): StreamState => ({
  sessionId,
  phase: null,
  heartbeatLabel: null,
  deltaText: "",
  /**
   * Default-expanded: per UX feedback, the thinking pane should be open
   * from the start so users don't need to click to see the model reasoning.
   * The sidecar EventSource is auto-mounted by an effect when streamState
   * turns non-null with expanded=true.
   */
  thinking: { expanded: true, status: "idle", text: "" },
  toolProgress: [],
});
