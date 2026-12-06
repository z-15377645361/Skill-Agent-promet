/**
 * `NoAccess` — full-screen page shown when the user is authenticated but
 * NOT on the backend account whitelist (`/sso/auth/me` returns
 * `has_access: false`).
 *
 * Why a full screen, not a banner:
 *   - The functional API (`/api/sessions`, messages, …) is gated server-side
 *     and returns 403 for these users, so the SPA shell would render an
 *     empty, broken homepage. Replacing the whole viewport makes the state
 *     unmistakable and shows the user_id the admin needs to whitelist.
 *
 * The user IS logged in (SSO succeeded), they just lack access — so the
 * action is "switch account" (logout → SSO login), mirroring the sidebar's
 * logout flow, not a plain retry.
 */

import React from "react";

interface Props {
  /** SSO user_id — surfaced so the user can tell an admin which account to
   * whitelist. */
  userId: number;
  /** Display name, when known. */
  nickname?: string;
  /** Logout + bounce to SSO login so the user can try another account. */
  onSwitchAccount: () => void;
}

export const NoAccess: React.FC<Props> = ({ userId, nickname, onSwitchAccount }) => {
  return (
    <div
      role="alert"
      aria-live="assertive"
      className="fixed inset-0 z-50 flex items-center justify-center bg-white px-6"
    >
      <div className="max-w-md w-full text-center">
        <div className="mx-auto w-16 h-16 mb-6 rounded-full bg-neutral-100 flex items-center justify-center">
          <svg
            aria-hidden="true"
            className="w-8 h-8 text-neutral-500"
            fill="none"
            stroke="currentColor"
            viewBox="0 0 24 24"
          >
            <path
              strokeLinecap="round"
              strokeLinejoin="round"
              strokeWidth={2}
              d="M12 15v2m0 0v.01M8 11V7a4 4 0 118 0v4m-9 0h10a2 2 0 012 2v5a2 2 0 01-2 2H7a2 2 0 01-2-2v-5a2 2 0 012-2z"
            />
          </svg>
        </div>
        <h1 className="text-xl font-bold text-neutral-800 mb-2">当前账号无访问权限</h1>
        <p className="text-sm text-neutral-500 mb-2 leading-relaxed">
          你的账号尚未开通此系统的使用权限。请联系管理员将以下账号加入白名单：
        </p>
        <p className="text-sm text-neutral-700 mb-6">
          {nickname ? `${nickname} · ` : ""}
          <span className="font-mono font-bold">user_id={userId}</span>
        </p>
        <button
          type="button"
          onClick={onSwitchAccount}
          className="px-5 py-2 rounded-lg bg-neutral-800 text-white text-sm font-bold hover:bg-neutral-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-neutral-500/40 transition-colors"
        >
          退出登录 / 换个账号
        </button>
      </div>
    </div>
  );
};
