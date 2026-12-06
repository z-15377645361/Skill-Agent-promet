/**
 * `useChatTimer` — owns the elapsed-time counter + the placeholder-rotation
 * tick used by the in-flight chat bubble.
 *
 * Two clocks for two purposes:
 *
 *   * `elapsedMs` updates every 100 ms while a turn is in flight; powers the
 *     "已思考 Ns" indicator and the elapsed-time pill.
 *   * `placeholderTick` advances every 2 s while a turn is in flight; the
 *     thinking pane uses it to cycle through the rotating placeholder pool
 *     when no real ThinkingBlock has arrived yet.
 *
 * `start()` and `stop()` are idempotent — calling `start()` twice is a no-op
 * and `stop()` always clears whatever was running.
 */

import { useEffect, useRef, useState } from "react";

import type { StreamState } from "../services/streamingState.ts";

const ELAPSED_TICK_MS = 100;
const PLACEHOLDER_TICK_MS = 2000;

export interface UseChatTimer {
  elapsedMs: number;
  /** Bumps every `PLACEHOLDER_TICK_MS` while a turn is in flight. */
  placeholderTick: number;
  /** Begin counting from now (resets `elapsedMs` to 0). */
  start: () => void;
  /** Halt the timer and reset `elapsedMs` to 0. */
  stop: () => void;
}

export function useChatTimer(streamState: StreamState | null, isLoading: boolean): UseChatTimer {
  const [elapsedMs, setElapsedMs] = useState(0);
  const [placeholderTick, setPlaceholderTick] = useState(0);
  const elapsedRef = useRef<ReturnType<typeof setInterval> | null>(null);

  const start = () => {
    if (elapsedRef.current) return;
    setElapsedMs(0);
    const startedAt = Date.now();
    elapsedRef.current = setInterval(() => {
      setElapsedMs(Date.now() - startedAt);
    }, ELAPSED_TICK_MS);
  };

  const stop = () => {
    if (elapsedRef.current) {
      clearInterval(elapsedRef.current);
      elapsedRef.current = null;
    }
    setElapsedMs(0);
  };

  // Placeholder rotation: ticks while the thinking pane has an in-flight stream
  // OR isLoading is true (covers the gap between sendMessage start and the
  // first SSE frame). Doesn't gate on currentTurnStartedAt so legacy sessions
  // still tick on the next turn.
  useEffect(() => {
    const inFlight = (!!streamState && streamState.thinking.status !== "done") || isLoading;
    if (!inFlight) return;
    const id = setInterval(() => setPlaceholderTick((n) => n + 1), PLACEHOLDER_TICK_MS);
    return () => clearInterval(id);
    // Intentionally keep deps limited to sessionId/thinking.status:
    // `inFlight` is determined only by these two fields plus `isLoading`,
    // which already covers all relevant state transitions. Avoid depending
    // on the entire `streamState` object.
    // Dependencies intentionally include only sessionId/thinking.status and
    // isLoading, instead of the whole streamState object.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [streamState?.sessionId, streamState?.thinking.status, isLoading]);

  return { elapsedMs, placeholderTick, start, stop };
}
