/**
 * TruncatedTitle — a single-line title that truncates inline and, *only
 * when the text is actually clipped*, reveals the full title in a styled
 * tooltip on hover.
 *
 * Why a portal: the sidebar is `overflow-hidden` and sits inside a
 * `transform`ed ancestor (the slide-in drawer), so an absolutely- or
 * fixed-positioned tooltip rendered in-tree would be clipped. Portalling
 * to <body> and positioning from the row's bounding rect escapes that.
 *
 * The tooltip is non-interactive (`pointer-events-none`) and shows after a
 * short hover delay so it doesn't flicker while scanning the list.
 */

import React, { useCallback, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";

interface Props {
  /** Full title — rendered truncated inline, full inside the tooltip. */
  text: string;
  /** Classes for the inline span. Should include `truncate`. */
  className?: string;
}

const SHOW_DELAY_MS = 180;

export const TruncatedTitle: React.FC<Props> = ({ text, className = "" }) => {
  const ref = useRef<HTMLSpanElement>(null);
  const timer = useRef<number | undefined>(undefined);
  const [pos, setPos] = useState<{ x: number; y: number } | null>(null);

  const show = useCallback(() => {
    const el = ref.current;
    // Skip when the title fits — a tooltip that just repeats visible text
    // is noise. `scrollWidth > clientWidth` means it's actually clipped.
    if (!el || el.scrollWidth <= el.clientWidth + 1) return;
    const r = el.getBoundingClientRect();
    const x = r.right + 8;
    const y = r.top + r.height / 2;
    timer.current = window.setTimeout(() => setPos({ x, y }), SHOW_DELAY_MS);
  }, []);

  const hide = useCallback(() => {
    window.clearTimeout(timer.current);
    setPos(null);
  }, []);

  useEffect(() => () => window.clearTimeout(timer.current), []);

  return (
    <>
      <span ref={ref} className={className} onPointerEnter={show} onPointerLeave={hide}>
        {text}
      </span>
      {pos !== null &&
        createPortal(
          <div
            role="tooltip"
            style={{ left: pos.x, top: pos.y, maxWidth: "min(20rem, calc(100vw - 1rem))" }}
            className="fixed z-[70] -translate-y-1/2 pointer-events-none rounded-lg bg-ink-900 px-3 py-1.5 text-[12px] leading-snug text-paper-50 shadow-paper break-words animate-in fade-in-0 slide-in-from-left-1 duration-150"
          >
            {/* Left-pointing caret tying the bubble to the row. */}
            <span
              aria-hidden
              className="absolute -left-1 top-1/2 -translate-y-1/2 h-2 w-2 rotate-45 rounded-[1px] bg-ink-900"
            />
            {text}
          </div>,
          document.body,
        )}
    </>
  );
};
