/**
 * `useThinkingStream` — owns the in-flight "thinking" sidecar SSE.
 *
 * Responsibilities:
 *   * mount / close / toggle the per-session `/api/sessions/{id}/thinking`
 *     EventSource (cleanup function from datavibeApi held in a ref)
 *   * buffered typewriter that drains `streamState.thinking.text` into a
 *     visible `displayText` at ~30 chars/sec — hides chunky 80+ char
 *     arrival cadence behind a smooth char-by-char animation
 *   * react to `streamState` changes: auto-mount when expanded, reset
 *     `displayText` when the target shrinks (new turn / cleared state)
 *
 * The sidecar's lifecycle is decoupled from the main `/stream` SSE: each
 * subscriber gets its own platform connection. Mount is triggered by the
 * caller via `mountStream(sessionId)`; the auto-mount effect inside this
 * hook handles "default-expanded on new in-flight bubble" without forcing
 * the caller to chase that condition.
 */

import { useEffect, useRef, useState } from "react";

import { datavibeApi, type ThinkingSSEEvent } from "../services/datavibeApi.ts";
import { logger } from "../services/logger.ts";
import type { StreamState } from "../services/streamingState.ts";

// Typewriter pacing. Pre-2026-05-12: 50 ms / 2 char steps = ~40 chars/s
// on small chunks. Combined with the SDK's 4-9 s wait before the first
// thinking_block, users sat through ~10 s of "假" rotating placeholder
// before any real reasoning visibly arrived. The chunk firehose itself
// is bursty (SDK ships 80–300 chars per chunk) so the typewriter mostly
// existed to smooth jumpiness — it didn't need to be this slow.
//
// New pacing: 16 ms tick (one animation frame) + step sized to roughly
// drain the buffer in 400 ms regardless of gap size. Small chunks still
// type out, but a single chunk no longer holds the visible reasoning
// hostage for seconds.
const TYPEWRITER_TICK_MS = 16;
const TYPEWRITER_TARGET_DRAIN_MS = 400;

export interface UseThinkingStream {
  /** Currently visible thinking text (typewriter has caught up to here). */
  displayText: string;
  /** Open the sidecar EventSource for `sessionId`. Idempotent. */
  mountStream: (sessionId: string) => void;
  /** Close the sidecar EventSource if open. Idempotent. */
  closeStream: () => void;
  /** Toggle the expanded flag on `streamState.thinking`. Closes sidecar
   *  when collapsing; opening triggers the auto-mount effect via the flag flip. */
  toggleExpanded: () => void;
}

export function useThinkingStream(
  streamState: StreamState | null,
  setStreamState: React.Dispatch<React.SetStateAction<StreamState | null>>,
  activeSessionId: string | null,
): UseThinkingStream {
  const cleanupRef = useRef<(() => void) | null>(null);
  // Which session the currently-open sidecar belongs to. Used by the
  // active-session-change effect so it doesn't tear down a sidecar that
  // was just opened *for the new active session* in the same render
  // (e.g. on createSession the auto-mount effect runs first, then the
  // active-session effect — without this guard the latter would close
  // the freshly-opened sidecar 1ms after open).
  const sidecarSessionRef = useRef<string | null>(null);
  const [displayText, setDisplayText] = useState<string>("");

  const closeStream = () => {
    if (cleanupRef.current) {
      cleanupRef.current();
      cleanupRef.current = null;
      sidecarSessionRef.current = null;
    }
  };

  const mountStream = (sessionId: string) => {
    if (cleanupRef.current) return;
    sidecarSessionRef.current = sessionId;
    cleanupRef.current = datavibeApi.streamThinking(
      sessionId,
      (evt: ThinkingSSEEvent) => {
        // Switch on the discriminant: lets TS narrow `evt.data` inside each
        // case to the matching variant's payload, so the `as { ... }` casts
        // the if/else chain previously needed go away. The earlier chain also
        // tripped an LSP narrowing quirk on the `thinking_full` arm; the
        // switch form is immune.
        switch (evt.event) {
          case "thinking_delta": {
            const { delta } = evt.data;
            if (typeof delta !== "string" || delta.length === 0) return;
            setStreamState((cur) => {
              if (!cur || cur.sessionId !== sessionId) return cur;
              // Append — backend sends each chunk as an independent delta, not
              // a running total. If we replaced, late-arriving chunks would
              // overwrite earlier ones and the visible reasoning would jump.
              return {
                ...cur,
                thinking: { ...cur.thinking, status: "open", text: cur.thinking.text + delta },
              };
            });
            return;
          }
          case "thinking_full": {
            // Replay event from backlog — contains the LAST accumulated thinking
            // text. Frontend should REPLACE (not append) so stale thinking from
            // a disconnected session doesn't survive a reconnect.
            const { text } = evt.data;
            setStreamState((cur) => {
              if (!cur || cur.sessionId !== sessionId) return cur;
              return {
                ...cur,
                thinking: { ...cur.thinking, status: "open", text },
              };
            });
            return;
          }
          case "done": {
            setStreamState((cur) => {
              if (!cur || cur.sessionId !== sessionId) return cur;
              return { ...cur, thinking: { ...cur.thinking, status: "done" } };
            });
            closeStream();
            return;
          }
          case "error": {
            // ``stream_disabled`` means the backend intentionally has no
            // thinking sidecar for this run (e.g. no in-flight turn yet, or
            // STREAM_THINKING_SIDECAR_ENABLED=false). Logging WARN per turn
            // floods the console with a benign signal — downgrade to INFO.
            const benign = evt.data.code === "stream_disabled";
            const logFn = benign ? logger.info.bind(logger) : logger.warn.bind(logger);
            logFn("App", benign ? "thinking SSE benign close" : "thinking SSE error", {
              error: evt.data.error,
              code: evt.data.code,
            });
            closeStream();
            return;
          }
        }
      },
      (err) => {
        // ``err`` is the raw Event from EventSource onerror — usually
        // just ``{isTrusted: true}`` which is useless in logs. Extract
        // what we can; the actual close reason is delivered via the
        // ``error`` named event handled above.
        // Note: ``stream_disabled`` always triggers onerror first (transport
        // close), then the ``error`` event with the benign payload. The
        // proper benign/warn classification happens in the ``error`` handler
        // above — this onerror handler is always INFO to avoid a spurious
        // WARN before the benign INFO lands.
        let summary: Record<string, unknown>;
        if (err instanceof MessageEvent && typeof err.data === "string") {
          try {
            summary = JSON.parse(err.data) as Record<string, unknown>;
          } catch {
            summary = { event: err.type, data: err.data };
          }
        } else if (err instanceof Event) {
          summary = { event: err.type };
        } else {
          summary = { err: String(err) };
        }
        logger.info("App", "thinking SSE transport close", summary);
      },
    );
  };

  const toggleExpanded = () => {
    setStreamState((prev) => {
      if (!prev) return prev;
      const wasExpanded = prev.thinking.expanded;
      if (wasExpanded) {
        // Collapsing → close sidecar (keep accumulated text in case user re-expands).
        closeStream();
      }
      // Re-expanding triggers the auto-mount effect via the expanded flag flip.
      return { ...prev, thinking: { ...prev.thinking, expanded: !wasExpanded } };
    });
  };

  // --- Auto-mount on expanded streams ------------------------------------
  useEffect(() => {
    if (
      streamState &&
      streamState.thinking.expanded &&
      streamState.thinking.status !== "done" &&
      !cleanupRef.current
    ) {
      mountStream(streamState.sessionId);
    }
    // mountStream is stable enough (closure over the same ref); ignore deps lint.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [streamState?.sessionId, streamState?.thinking.expanded, streamState?.thinking.status]);

  // --- Active session change → tear down stale sidecar -------------------
  // Only close when switching AWAY from the session we have a sidecar for.
  // If the sidecar belongs to the *new* active session (e.g. createSession
  // sets activeSessionId and streamState in the same React batch, and the
  // auto-mount effect above just opened the sidecar), leave it alone.
  useEffect(() => {
    if (sidecarSessionRef.current !== null && sidecarSessionRef.current !== activeSessionId) {
      closeStream();
    }
    // closeStream is stable (closure over a ref).
  }, [activeSessionId]);

  // --- Typewriter: drain target into displayText -------------------------
  // Drains thinkingDisplayText towards streamState.thinking.text at ~30 chars
  // per ~50 ms tick. Catch-up faster on big bursts so heavy chunks don't lag.
  useEffect(() => {
    const target = streamState?.thinking.text ?? "";
    if (displayText.length > target.length) {
      // Reset when target shrinks (new turn / cleared state).
      setDisplayText(target);
      return;
    }
    if (displayText === target) return;
    const timer = setTimeout(() => {
      setDisplayText((cur) => {
        if (cur.length >= target.length) return cur;
        const gap = target.length - cur.length;
        // Size the step so the current backlog drains in roughly
        // TYPEWRITER_TARGET_DRAIN_MS regardless of how big it is. Tick
        // is 16 ms, so 25 ticks fit in 400 ms — divide the gap across
        // them. Floor at 3 chars/tick so the typewriter never crawls
        // on small chunks the way the old ``gap > 50 ? 4 : 2`` branch
        // did (2 chars / 50 ms = 40 chars/s, painful when a 200-char
        // thinking_block arrives intact and then animates for 5 s).
        const ticksToDrain = Math.max(
          1,
          Math.round(TYPEWRITER_TARGET_DRAIN_MS / TYPEWRITER_TICK_MS),
        );
        const step = Math.max(3, Math.ceil(gap / ticksToDrain));
        return target.slice(0, Math.min(cur.length + step, target.length));
      });
    }, TYPEWRITER_TICK_MS);
    return () => clearTimeout(timer);
  }, [streamState?.thinking.text, displayText]);

  // --- Reset displayed thinking when streaming ends or session moves -----
  // 提取布尔到变量：避免 deps 数组里写复杂表达式（react-hooks 静态可检查），
  // 同时让缺失依赖告警消解。
  const thinkingTextEmpty = !streamState || streamState.thinking.text === "";
  useEffect(() => {
    if (thinkingTextEmpty) {
      setDisplayText("");
    }
  }, [streamState?.sessionId, thinkingTextEmpty]);

  return { displayText, mountStream, closeStream, toggleExpanded };
}
