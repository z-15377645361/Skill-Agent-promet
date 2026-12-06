/**
 * `InFlightBubble` — the transient assistant bubble shown while a turn is
 * streaming. Disappears the moment the final `message` event lands in
 * the persisted history.
 *
 * Composes three things:
 *
 *   1. **Phase pill** — heartbeat label (rotates ~1Hz during quiet stretches
 *      so the user sees the agent is alive) falls back to the static phase
 *      label until the first heartbeat arrives.
 *   2. **Elapsed-time chip** — prefers `currentTurnStartedAt` (survives
 *      page refresh) over the in-memory `elapsedMs`.
 *   3. **Thinking pane** — collapsed by default; expanding mounts the
 *      sidecar EventSource via the parent's `onToggleThinking`. Cycles
 *      through real thinking paragraphs (split on blank lines), or a
 *      phase-keyed placeholder pool when no real text has arrived yet.
 *
 * Pulled out of `App.tsx` so the chat shell focuses on layout.
 */

import React from "react";

import {
  PHASE_LABELS,
  THINKING_ROTATION,
  type StreamState,
  type ToolProgressRow,
} from "../services/streamingState.ts";

interface InFlightBubbleProps {
  streamState: StreamState;
  isLoading: boolean;
  elapsedMs: number;
  placeholderTick: number;
  /** UNIX ms when this turn started; null when no in-flight turn (legacy
   *  sessions in localStorage don't have this and fall back to elapsedMs). */
  currentTurnStartedAt: number | null;
  /** Visible thinking text (driven by the typewriter inside `useThinkingStream`). */
  thinkingDisplayText: string;
  onToggleThinking: () => void;
}

export const InFlightBubble: React.FC<InFlightBubbleProps> = ({
  streamState,
  isLoading,
  elapsedMs,
  placeholderTick,
  currentTurnStartedAt,
  thinkingDisplayText,
  onToggleThinking,
}) => {
  return (
    <div className="flex justify-start" role="status" aria-live="polite" aria-busy={isLoading}>
      <div className="max-w-[560px] w-full p-4 rounded-2xl bg-paper-50/80 backdrop-blur-sm text-ink-800 border border-ink-100 rounded-tl-sm shadow-paper relative overflow-hidden">
        <PhasePill
          streamState={streamState}
          isLoading={isLoading}
          elapsedMs={elapsedMs}
          currentTurnStartedAt={currentTurnStartedAt}
        />
        <ToolProgressList rows={streamState.toolProgress} />
        <ThinkingPane
          streamState={streamState}
          placeholderTick={placeholderTick}
          thinkingDisplayText={thinkingDisplayText}
          onToggle={onToggleThinking}
        />
      </div>
    </div>
  );
};

// ---------------------------------------------------------------------------
// Tool progress rows (whitelisted long-running tools — KB, web fetch)
// ---------------------------------------------------------------------------

// Mono-glyph icons (no emoji) — keeps the row visually quiet so the
// label is the focal point. Pulled into a Record so adding a new tool
// kind is one line.
const KIND_GLYPH: Record<ToolProgressRow["kind"], string> = {
  kb_query: "◊",
  web_fetch: "◯",
};
const KIND_TAG: Record<ToolProgressRow["kind"], string> = {
  kb_query: "KB",
  web_fetch: "WEB",
};

const ToolProgressList: React.FC<{ rows: ToolProgressRow[] }> = ({ rows }) => {
  // Force a re-render every second so the elapsed counter ticks. We don't
  // need state — a key based on Math.floor(now/1000) is enough; React
  // diffs the row keys and the counter text re-evaluates.
  const [, setNowSec] = React.useState(() => Math.floor(Date.now() / 1000));
  React.useEffect(() => {
    if (rows.length === 0) return;
    const id = window.setInterval(() => setNowSec(Math.floor(Date.now() / 1000)), 1000);
    return () => window.clearInterval(id);
  }, [rows.length]);

  if (rows.length === 0) return null;
  return (
    <div className="mb-2 flex flex-col gap-1">
      {rows.map((row) => {
        const sec = Math.max(0, Math.floor((Date.now() - row.startedAt) / 1000));
        return (
          <div
            key={row.toolUseId}
            className="text-[11px] flex items-center gap-2 px-2.5 py-1.5 rounded-md bg-white border border-ink-100 text-ink-700 shadow-paper"
          >
            <span
              aria-hidden
              className="text-ember-600 animate-ember-pulse text-[10px] font-mono shrink-0"
            >
              {KIND_GLYPH[row.kind]}
            </span>
            <span
              className="mono text-[9px] tracking-[0.14em] uppercase text-ink-300 shrink-0"
              aria-hidden
            >
              {KIND_TAG[row.kind]}
            </span>
            <span className="flex-1 truncate text-ink-700" title={row.label}>
              {row.label}
            </span>
            <span
              className="mono text-[10px] text-ink-400 shrink-0 tabular-nums"
              aria-label={`已运行 ${sec} 秒`}
            >
              {sec}s
            </span>
          </div>
        );
      })}
    </div>
  );
};

// ---------------------------------------------------------------------------
// Phase pill + elapsed-time chip
// ---------------------------------------------------------------------------

interface PhasePillProps {
  streamState: StreamState;
  isLoading: boolean;
  elapsedMs: number;
  currentTurnStartedAt: number | null;
}

const PhasePill: React.FC<PhasePillProps> = ({
  streamState,
  isLoading,
  elapsedMs,
  currentTurnStartedAt,
}) => {
  if (!streamState.phase && !streamState.heartbeatLabel && !isLoading) return null;

  const persistedSec = currentTurnStartedAt
    ? Math.floor((Date.now() - currentTurnStartedAt) / 1000)
    : null;
  const fallbackSec = isLoading ? Math.floor(elapsedMs / 1000) : null;
  const sec = persistedSec ?? fallbackSec;

  const label =
    streamState.heartbeatLabel ??
    (streamState.phase ? PHASE_LABELS[streamState.phase] : "正在沉思");

  return (
    <div className="mb-3 flex flex-wrap items-center gap-2">
      <span className="chip-mono chip-mono--accent">
        <span className="ember-dot animate-ember-pulse" aria-hidden />
        <span className="normal-case tracking-tight">{label}</span>
      </span>
      {sec !== null && (
        <span className="mono text-[10px] text-ink-400 tracking-[0.1em] tabular-nums uppercase">
          已思考 <span className="text-ink-700">{sec.toString().padStart(2, "0")}s</span>
        </span>
      )}
    </div>
  );
};

// ---------------------------------------------------------------------------
// Thinking pane (toggle + rotating content)
// ---------------------------------------------------------------------------

interface ThinkingPaneProps {
  streamState: StreamState;
  placeholderTick: number;
  thinkingDisplayText: string;
  onToggle: () => void;
}

const ThinkingPane: React.FC<ThinkingPaneProps> = ({
  streamState,
  placeholderTick,
  thinkingDisplayText,
  onToggle,
}) => {
  const isLive = streamState.thinking.status !== "done";
  const phase = streamState.phase ?? "thinking";
  const fakePool = THINKING_ROTATION[phase] ?? THINKING_ROTATION.thinking;
  const realParagraphs = thinkingDisplayText
    .split(/\n\s*\n/)
    .map((p) => p.trim())
    .filter(Boolean);

  const pool = realParagraphs.length > 0 ? realParagraphs : fakePool;
  const isReal = realParagraphs.length > 0;
  const idx = pool.length > 0 ? placeholderTick % pool.length : 0;
  const sentence = pool[idx];

  // Smooth opacity for crossfade between sentences. Rather than a strobing
  // fadeOut→fadeIn keyframe cycle, we hold each sentence at full opacity for
  // ~1.6s then crossfade to the next over 400ms. The math:
  //   - total cycle per sentence ≈ 2000ms (1600ms hold + 400ms fade)
  //   - ``transition-opacity`` on the container + ``opacity-0`` / ``opacity-100``
  //     on the inner div handles the crossfade without JS animation timing
  const [sentenceVisible, setSentenceVisible] = React.useState(true);

  // Reset visibility when pool changes (new real text arrived, or phase shift).
  React.useEffect(() => {
    setSentenceVisible(true);
  }, [sentence]);

  // After hold period, trigger crossfade to next sentence.
  React.useEffect(() => {
    const id = window.setTimeout(() => {
      setSentenceVisible(false);
      // Let the fade-out half-cycle complete before swapping content.
      // Next render picks the new idx and useEffect above restores opacity.
    }, 1600);
    return () => clearTimeout(id);
  }, [sentence]);

  return (
    <div className="mt-3 border-t border-ink-100 pt-2.5">
      <button
        onClick={onToggle}
        className="mono text-[10px] tracking-[0.14em] uppercase text-ink-400 hover:text-ember-600 transition-colors inline-flex items-center gap-1.5"
      >
        <span
          aria-hidden
          className={`inline-block transition-transform duration-200 ${
            streamState.thinking.expanded ? "rotate-90" : ""
          }`}
        >
          ▸
        </span>
        {streamState.thinking.status === "done"
          ? "TRACE · 已结束"
          : streamState.thinking.expanded
            ? "TRACE · 收起"
            : "TRACE · 查看思考过程"}
      </button>
      {streamState.thinking.expanded && (
        <div
          ref={(el) => {
            if (el) {
              // Auto-scroll to bottom when content grows so the freshest
              // reasoning stays in view.
              el.scrollTop = el.scrollHeight;
            }
          }}
          // Light surface to match the rest of the chat chrome. The
          // earlier ``bg-ink-900`` "terminal" theme stood out as an
          // alien dark block in an otherwise cream UI (2026-05-12
          // feedback: "黑色好难看"). Cream paper + warm ink text keeps
          // the mono-font "trace" feel without the visual jolt.
          className="mt-2 p-3 rounded-md bg-paper-50 border border-ink-100 text-[11px] text-ink-700 leading-relaxed font-mono whitespace-pre-wrap break-words max-h-48 overflow-y-auto relative transition-all duration-300"
          style={{ fontFeatureSettings: '"liga" 0' }}
        >
          <div className="space-y-2">
            {(isLive || streamState.thinking.text) && (
              <div className="flex items-center justify-between text-[9px] font-mono pb-1.5 border-b border-ink-100 tracking-[0.14em] uppercase">
                {/* Header copy + glyph differ by ``isReal`` so the
                 *  placeholder window doesn't masquerade as live model
                 *  reasoning. Pre-fix: rotating fake sentences shared
                 *  the ``reasoning · live`` chip with a glowing ember
                 *  dot — visually indistinguishable from real thinking,
                 *  so users 2026-05-12 feedback assumed the model was
                 *  already producing tokens when it wasn't. Now:
                 *  - real reasoning ⇒ ember chip + ``seg · n/N``
                 *  - waiting ⇒ muted gray + ``等待模型 thinking…`` +
                 *    pale gray dot (no animation) so the chrome
                 *    signals "in queue, not yet producing". */}
                <span className={isReal ? "text-ink-500" : "text-ink-400"}>
                  {isReal ? `seg · ${idx + 1}/${pool.length}` : "等待模型 thinking · 一般 5–10s"}
                </span>
                <span className={isReal ? "text-ember-500" : "text-ink-200"}>●</span>
              </div>
            )}
            <div
              className={`${
                isReal ? "text-ink-800" : "italic text-ink-400"
              } transition-opacity duration-500 flex items-start gap-1.5 ${
                sentenceVisible ? "opacity-100" : "opacity-0"
              }`}
            >
              <span className="flex-1 whitespace-pre-wrap break-words">{sentence}</span>
              {/* Bouncing dots only when reasoning is genuinely streaming.
               *  Showing them during the placeholder window also implied
               *  "actively producing", reinforcing the false-live signal. */}
              {isLive && isReal && <BouncingDots />}
            </div>
          </div>
        </div>
      )}
    </div>
  );
};

const BouncingDots: React.FC = () => (
  <span className="inline-flex gap-0.5 mt-1 shrink-0">
    <span
      className="inline-block w-1 h-1 rounded-full bg-ember-500 animate-bounce"
      style={{ animationDelay: "0ms" }}
    />
    <span
      className="inline-block w-1 h-1 rounded-full bg-ember-500 animate-bounce"
      style={{ animationDelay: "150ms" }}
    />
    <span
      className="inline-block w-1 h-1 rounded-full bg-ember-500 animate-bounce"
      style={{ animationDelay: "300ms" }}
    />
  </span>
);
