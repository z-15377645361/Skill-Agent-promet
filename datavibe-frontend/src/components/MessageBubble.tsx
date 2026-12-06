/**
 * `MessageBubble` — a single user / assistant message in the chat history.
 *
 * Owns three things from the message itself:
 *
 *   1. Stage / Gate / status badges resolved via `resolveMessageBadges`
 *   2. Markdown body via the lazily-loaded `MarkdownContent` component —
 *      its react-markdown / remark deps live in a separate chunk so the
 *      cold-boot bundle stays small. While that chunk loads, we render
 *      the plain-text fallback so first paint is instant.
 *   3. Datavibe markers stripped from the body before rendering
 */

import React, { Suspense, lazy } from "react";

import { stripDatavibeMarkers } from "../services/datavibeFormat.ts";
import { resolveMessageBadges } from "../services/sessionUtils.ts";
import type { ProbeMessage } from "../types.ts";
import { StageGateChips } from "./StageGateChips.tsx";

const MarkdownContent = lazy(() => import("./MarkdownContent.tsx"));

interface MessageBubbleProps {
  message: ProbeMessage;
}

export const MessageBubble: React.FC<MessageBubbleProps> = ({ message }) => {
  const isUser = message.role === "user";
  const stripped = stripDatavibeMarkers(message.content);
  return (
    <div
      className={`flex animate-rise-in ${isUser ? "justify-end" : "justify-start"}`}
      style={{ animationDuration: "0.45s" }}
    >
      <div
        className={`max-w-[85%] p-4 rounded-2xl ${
          isUser
            ? // Soft warm-cream bubble for user voice. Previous styling
              // (``bg-ember-600 text-white shadow-ember``) reused the
              // exact CTA visual language of the send / confirm buttons,
              // so a past user message scrolled into view read as a live
              // button (2026-05-12 finding E). The new style keeps the
              // user voice anchored to the brand palette (light ember-50
              // surface, subtle ember-200/60 border, asymmetric tr-sm
              // corner) but drops the saturated fill, white text, and CTA
              // glow that buttons own. Visual hierarchy reads as:
              //   - assistant bubble: paper-50 + ink-100 border (left)
              //   - user bubble:      ember-50 + ember-200/60 border (right)
              //   - CTAs:             ember-600 + ember glow (action)
              "bg-ember-50 text-ink-800 border border-ember-200/60 rounded-tr-sm shadow-paper"
            : "bg-paper-50 text-ink-800 border border-ink-100 rounded-tl-sm shadow-paper"
        }`}
      >
        {!isUser && <AssistantBadges message={message} />}
        <div className="text-sm leading-relaxed" style={{ letterSpacing: "-0.005em" }}>
          <Suspense
            fallback={
              // Plain-text fallback while the markdown chunk is fetching.
              // Identical wrapping to the rendered output so layout doesn't
              // jump when the lazy chunk swaps in.
              <div className="whitespace-pre-wrap break-words">{stripped}</div>
            }
          >
            <MarkdownContent content={stripped} variant="message" />
          </Suspense>
        </div>
      </div>
    </div>
  );
};

const AssistantBadges: React.FC<{ message: ProbeMessage }> = ({ message }) => {
  const envelope = resolveMessageBadges(message);
  if (!envelope.stageLabel && !envelope.gateLabel && !envelope.status) {
    return null;
  }
  return (
    <div className="mb-3 flex flex-wrap gap-1.5">
      <StageGateChips envelope={envelope} />
    </div>
  );
};
