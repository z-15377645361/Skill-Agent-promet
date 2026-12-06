/**
 * `OfflineBanner` — full-width strip pinned to the top of the viewport
 * when the browser reports `offline`. Auto-disappears the moment the
 * connection comes back.
 *
 * Doesn't try to reconnect anything itself — `EventSource` reconnects
 * on its own, fetch calls retry on user action. The banner's job is
 * purely to explain *why* the agent might be silent right now.
 */

import React from "react";

import { useOnlineStatus } from "../hooks/useOnlineStatus.ts";

export const OfflineBanner: React.FC = () => {
  const online = useOnlineStatus();
  if (online) return null;
  return (
    <div
      role="status"
      aria-live="assertive"
      className="print-hidden fixed top-0 inset-x-0 z-50 bg-amber-500 text-white text-xs font-bold px-4 py-2 text-center shadow"
    >
      ⚠️ 当前网络已断开，恢复后将自动继续。
    </div>
  );
};
