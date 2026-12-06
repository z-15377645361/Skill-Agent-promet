/**
 * `useDocumentTitle` — keeps `document.title` in sync with the active
 * session's title. Falls back to the static brand title when there is
 * no active session.
 *
 * Restores the original title on unmount so the hook plays nicely with
 * StrictMode double-invocations and HMR.
 */

import { useEffect } from "react";

const BRAND_TITLE = "YS Insight | Strategic Decision Support";

export function useDocumentTitle(activeTitle: string | null | undefined): void {
  useEffect(() => {
    if (typeof document === "undefined") return;
    const previous = document.title;
    document.title = activeTitle?.trim() ? `${activeTitle} · YS Insight` : BRAND_TITLE;
    return () => {
      document.title = previous;
    };
  }, [activeTitle]);
}
