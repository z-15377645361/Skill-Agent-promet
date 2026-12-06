/**
 * `useOnlineStatus` — subscribes to the browser's `online` / `offline`
 * events and returns the current connectivity state.
 *
 * `navigator.onLine` is best-effort (it tracks the OS-reported network
 * link state, not actual reachability) — but it's a reliable signal
 * that the user has lost the local network. Pair with the SSE
 * give-up callback for end-to-end coverage.
 *
 * SSR-safe: returns `true` when `navigator` is unavailable so the
 * server render never shows the offline banner.
 */

import { useEffect, useState } from "react";

function readInitial(): boolean {
  if (typeof navigator === "undefined") return true;
  return navigator.onLine;
}

export function useOnlineStatus(): boolean {
  const [online, setOnline] = useState<boolean>(readInitial);

  useEffect(() => {
    if (typeof window === "undefined") return;
    const goOnline = () => setOnline(true);
    const goOffline = () => setOnline(false);
    window.addEventListener("online", goOnline);
    window.addEventListener("offline", goOffline);
    return () => {
      window.removeEventListener("online", goOnline);
      window.removeEventListener("offline", goOffline);
    };
  }, []);

  return online;
}
