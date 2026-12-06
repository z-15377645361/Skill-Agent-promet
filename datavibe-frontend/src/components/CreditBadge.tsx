/**
 * `CreditBadge` — "已使用 X% 额度  去升级" affordance, anchored to the
 * input composer (chat or landing). Mirror copy and visuals across both
 * surfaces so the user sees the same quota indicator before and after a
 * session exists.
 *
 * Suppressed entirely when ``percentage`` is undefined — older deployments
 * that don't ship ``credit_used_percentage`` would otherwise crash on
 * ``undefined.toFixed``. Caller decides positioning via wrapper styles;
 * this component only owns the inner row.
 */

import React from "react";

interface CreditBadgeProps {
  percentage: number | undefined;
}

export const CreditBadge: React.FC<CreditBadgeProps> = ({ percentage }) => {
  if (typeof percentage !== "number") return null;
  const exhausted = percentage >= 100;
  return (
    <div className="flex items-center gap-1.5 text-[11px] select-none">
      <span className={exhausted ? "text-red-600" : "text-ink-500"}>
        已使用{" "}
        <span
          className={`font-mono tabular-nums ${
            exhausted ? "text-red-700 font-semibold" : "text-ink-700"
          }`}
        >
          {percentage.toFixed(2)}%
        </span>{" "}
        额度
      </span>
      {/* "去升级" call-to-action — hidden when the upgrade flow isn't
       *  shipped yet (``VITE_UPGRADE_FLOW_ENABLED`` toggles in). A
       *  perpetually-disabled "即将上线" link is a low-quality
       *  affordance: every user hovers, learns nothing, and now treats
       *  CreditBadge as a noise zone. Show it only when it actually
       *  routes somewhere. Until then, the percentage figure carries
       *  the entire signal — quota usage without dead UI next to it. */}
      {import.meta.env.VITE_UPGRADE_FLOW_ENABLED === "1" && (
        <span
          role="link"
          aria-label="去升级"
          className="text-ink-400 hover:text-ember-600 cursor-pointer select-none transition-colors"
          // TODO: wire onClick to the upgrade flow once a destination
          // URL / modal is decided. Currently kept disabled until that
          // contract lands so we don't surface a noop click handler.
        >
          去升级
        </span>
      )}
    </div>
  );
};
