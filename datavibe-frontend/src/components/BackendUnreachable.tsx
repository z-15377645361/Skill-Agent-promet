/**
 * `BackendUnreachable` — full-screen page shown when the boot `/sso/auth/me`
 * probe can't reach the backend (network failure or 502/503/504).
 *
 * Why a full screen, not a banner:
 *   - The SPA shell (sidebar + landing screen) renders fine without any
 *     backend data, so a banner alone leaves the user staring at what
 *     looks like a working homepage. Replacing the whole viewport makes
 *     the failure unmistakable and prevents misleading interactions
 *     (e.g. typing into the landing input box, then hitting a second
 *     500 on submit).
 *
 * Auto-retry is owned by `useAuth` (exponential backoff). This component
 * just surfaces the state and exposes a manual "立即重试" button so an
 * impatient user can short-circuit the next backoff window.
 */

import React from "react";

interface Props {
  onRetry: () => void;
}

export const BackendUnreachable: React.FC<Props> = ({ onRetry }) => {
  return (
    <div
      role="alert"
      aria-live="assertive"
      className="fixed inset-0 z-50 flex items-center justify-center bg-white px-6"
    >
      <div className="max-w-md w-full text-center">
        <div className="mx-auto w-16 h-16 mb-6 rounded-full bg-orange-50 flex items-center justify-center">
          <svg
            aria-hidden="true"
            className="w-8 h-8 text-orange-600"
            fill="none"
            stroke="currentColor"
            viewBox="0 0 24 24"
          >
            <path
              strokeLinecap="round"
              strokeLinejoin="round"
              strokeWidth={2}
              d="M18.364 5.636a9 9 0 010 12.728M16.243 8.757a5 5 0 010 6.486M12 12h.01"
            />
          </svg>
        </div>
        <h1 className="text-xl font-bold text-neutral-800 mb-2">服务暂时无法访问</h1>
        <p className="text-sm text-neutral-500 mb-6 leading-relaxed">
          后端可能正在维护或重启。已自动重试，恢复后页面会自动加载，无需手动刷新。
        </p>
        <button
          type="button"
          onClick={onRetry}
          className="px-5 py-2 rounded-lg bg-orange-600 text-white text-sm font-bold hover:bg-orange-700 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-orange-500/40 transition-colors"
        >
          立即重试
        </button>
      </div>
    </div>
  );
};
