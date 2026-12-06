/**
 * `StageGateChips` — render the (stage / gate / blocking) chip-mono
 * triplet that appears in three places: chat header (live status), each
 * assistant ``MessageBubble`` (per-message snapshot), and any future
 * "session status at a glance" surface.
 *
 * Owns no state — pure projection of the envelope shape returned by
 * ``resolveActiveBadges`` / ``resolveMessageBadges``. Caller wraps in
 * whatever flex container fits its surface.
 */

import React from "react";

interface BadgeEnvelope {
  stageLabel?: string | null;
  gateLabel?: string | null;
  isBlocked?: boolean;
  status?: string | null;
}

interface StageGateChipsProps {
  envelope: BadgeEnvelope | null | undefined;
  /** When true, also render an "AWAIT INPUT" chip after gate when
   *  blocked. Chat header wants this; per-message bubble does too. */
  showAwaitInput?: boolean;
}

export const StageGateChips: React.FC<StageGateChipsProps> = ({
  envelope,
  showAwaitInput = true,
}) => {
  if (!envelope) return null;
  if (!envelope.stageLabel && !envelope.gateLabel && !envelope.status) return null;
  return (
    <>
      {envelope.stageLabel && (
        <span className="chip-mono">
          <span className="text-ink-300">STG ▸</span>
          {envelope.stageLabel.replace(/^[Ss]tage[\s_-]*/, "")}
        </span>
      )}
      {envelope.gateLabel && (
        <span className={envelope.isBlocked ? "chip-mono chip-mono--warn" : "chip-mono"}>
          <span className={envelope.isBlocked ? "opacity-70" : "text-ink-300"}>G ▸</span>
          {envelope.gateLabel.replace(/^[Gg]ate[\s_-]*/, "")}
        </span>
      )}
      {showAwaitInput && envelope.isBlocked && (
        <span className="chip-mono chip-mono--warn">
          <span
            className="inline-block w-1 h-1 rounded-full bg-amber-600 animate-ember-pulse"
            aria-hidden
          />
          AWAIT INPUT
        </span>
      )}
    </>
  );
};
