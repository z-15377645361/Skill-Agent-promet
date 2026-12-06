/**
 * SessionSidebar — left rail with the session list and the user bar.
 *
 * Composition:
 *   - Header: brand mark (clicking goes to landing) + "new session" button
 *   - Body: 当前会话 (active) + Library (archived) lists, each with a
 *     hover-revealed delete icon that fires the parent-supplied callback
 *   - Footer: SSO user bar + 退出登录 button (rendered only after
 *     /sso/auth/me resolves so we don't flash an empty row)
 *
 * Extracted out of App.tsx in B6.2. Kept as a "dumb" component — every
 * piece of state and every action lives in App; the sidebar just renders
 * what it's given and bubbles clicks back up.
 */

import React from "react";

import { useAuth } from "../hooks/useAuth.tsx";
import { datavibeApi } from "../services/datavibeApi.ts";
import { TruncatedTitle } from "./TruncatedTitle.tsx";
import type { ChatSession } from "../types.ts";

export interface SessionSidebarProps {
  collapsed: boolean;
  /** Mobile-only: when true, sidebar overlays the chat as a drawer.
   *  Ignored at md+ breakpoints where the sidebar is an inline column. */
  mobileOpen?: boolean;
  /** Fired when user taps backdrop, picks a session, or hits 新会话 — anything
   *  that should dismiss the mobile drawer. No-op on desktop. */
  onMobileClose?: () => void;
  activeSessionId: string | null;
  activeSessions: ChatSession[];
  archivedSessions: ChatSession[];
  onSelectSession: (id: string) => void;
  onClearActiveSession: () => void;
  onNewSession: () => void;
  onDeleteSession: (id: string, e: React.MouseEvent) => void;
  /** Optional bulk-clear for the Archive/Library section. Fires once
   *  with the full archived list so App can sequence the deletes (and
   *  confirm dialogs) however it wants. Renders the 清空 button next
   *  to the section header only when at least one archived session
   *  exists. */
  onClearArchive?: (sessions: ChatSession[]) => void;
  /** True when the backend reports more sessions older than the current
   *  list (cursor-paginated; default page size 50). Renders the
   *  加载更多 button below the lists. */
  hasMore?: boolean;
  /** True while a load-more request is in flight; disables the button so
   *  rapid clicks don't fan out duplicate requests. */
  isLoadingMore?: boolean;
  /** Fetch the next page and append to ``archivedSessions`` /
   *  ``activeSessions``. The hook owns dedup + cursor advancement. */
  onLoadMore?: () => void | Promise<void>;
}

const DeleteSessionButton: React.FC<{
  session: ChatSession;
  iconClassName: string;
  onDeleteSession: (id: string, e: React.MouseEvent) => void;
}> = ({ session, iconClassName, onDeleteSession }) => (
  <button
    type="button"
    aria-label={`删除会话：${session.title}`}
    onClick={(e) => onDeleteSession(session.id, e)}
    className="absolute right-2 top-1/2 -translate-y-1/2 opacity-0 group-hover:opacity-100 focus-visible:opacity-100 p-1 hover:text-red-500 focus-visible:text-red-500 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-red-500/40 rounded transition-all"
  >
    <svg
      aria-hidden="true"
      className={iconClassName}
      fill="none"
      stroke="currentColor"
      viewBox="0 0 24 24"
    >
      <path
        strokeLinecap="round"
        strokeLinejoin="round"
        strokeWidth="2"
        d="M19 7l-.867 12.142A2 2 0 0116.138 21H7.862a2 2 0 01-1.995-1.858L5 7m5 4v6m4-4v6m1-10V4a1 1 0 00-1-1h-4a1 1 0 00-1 1v3M4 7h16"
      />
    </svg>
  </button>
);

export const SessionSidebar: React.FC<SessionSidebarProps> = ({
  collapsed,
  mobileOpen = false,
  onMobileClose,
  activeSessionId,
  activeSessions,
  archivedSessions,
  onSelectSession,
  onClearActiveSession,
  onNewSession,
  onDeleteSession,
  onClearArchive,
  hasMore = false,
  isLoadingMore = false,
  onLoadMore,
}) => {
  const { user: currentUser } = useAuth();
  const handleSelectSession = (id: string) => {
    onSelectSession(id);
    onMobileClose?.();
  };
  const handleNewSession = () => {
    onNewSession();
    onMobileClose?.();
  };
  return (
    <>
      {/* Mobile-only backdrop. Pointer-events disabled when closed so the
          chat below stays interactive. */}
      <div
        onClick={() => onMobileClose?.()}
        aria-hidden="true"
        className={`print-hidden md:hidden fixed inset-0 bg-black/30 z-30 transition-opacity duration-300 ${
          mobileOpen ? "opacity-100" : "opacity-0 pointer-events-none"
        }`}
      />
      <aside
        // `inert` removes the subtree from the accessibility / focus tree
        // when the sidebar is collapsed (md:w-0) AND the mobile drawer
        // isn't open. Without this, the trash icons and session buttons
        // stay in the a11y tree but are visually clipped, so screen
        // readers (and playwright) report unclickable phantom controls.
        // React 19 passes a literal `true` through to the DOM as the
        // empty-string boolean attribute the spec wants — no need to
        // coerce. Pass `undefined` (not `false`) to remove it cleanly.
        // (Browser support: Chrome 102+, Safari 15.5+, Firefox 112+.)
        inert={collapsed && !mobileOpen ? true : undefined}
        className={`print-hidden flex flex-col glass overflow-hidden shrink-0 transition-[width,transform] duration-500 ease-in-out ${
          // Mobile: fixed drawer, slide-in/out via transform.
          "fixed inset-y-0 left-0 w-64 z-40"
        } ${mobileOpen ? "translate-x-0" : "-translate-x-full"} ${
          // Desktop (md+): static column with the existing collapse logic.
          "md:static md:translate-x-0 md:z-20"
        } ${
          collapsed ? "md:w-0 md:border-r-0" : "md:w-44 lg:w-52 md:border-r md:border-neutral-100"
        }`}
      >
        <div className="p-5 flex items-center justify-between">
          <div
            className="flex items-center gap-2 cursor-pointer"
            onClick={() => {
              onClearActiveSession();
              onMobileClose?.();
            }}
          >
            {/* Compact brand mark — Fraunces italic monogram in the
             *  ember anchor on an ink-900 plate. The italic + serif on a
             *  dark square reads as "embossed nameplate" rather than a
             *  flat SaaS icon. */}
            <div className="w-7 h-7 bg-ink-900 rounded-md flex items-center justify-center shadow-paper relative overflow-hidden">
              <span
                className="display text-ember-500 italic text-[15px] leading-none"
                style={{ fontVariationSettings: "'opsz' 144, 'SOFT' 50, 'WONK' 1" }}
              >
                ys
              </span>
            </div>
            <span className="display text-[18px] tracking-tight text-ink-900 leading-none">
              YS{" "}
              <span
                className="italic text-ember-600"
                style={{ fontVariationSettings: "'opsz' 144, 'SOFT' 50, 'WONK' 1" }}
              >
                Insight
              </span>
            </span>
          </div>
          <button
            onClick={handleNewSession}
            className="p-1.5 hover:bg-neutral-100 rounded-lg transition-colors text-neutral-400 hover:text-black focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-orange-500/40"
            title="新会话"
            aria-label="新会话"
          >
            <svg
              aria-hidden="true"
              className="w-4 h-4"
              fill="none"
              stroke="currentColor"
              viewBox="0 0 24 24"
            >
              <path
                strokeLinecap="round"
                strokeLinejoin="round"
                strokeWidth="2"
                d="M12 4v16m8-8H4"
              />
            </svg>
          </button>
        </div>

        <div className="flex-1 overflow-y-auto px-2 space-y-6">
          <div>
            <div className="px-3 mb-2 flex items-center gap-2">
              <span className="mono text-[9px] font-medium text-ink-300 uppercase tracking-[0.18em]">
                Stream · 当前会话
              </span>
              <span className="flex-1 h-px bg-ink-100" />
            </div>
            <div className="space-y-1">
              {activeSessions.map((session) => (
                <div key={session.id} className="relative group">
                  <button
                    type="button"
                    onClick={() => handleSelectSession(session.id)}
                    className={`w-full text-left px-3 py-2.5 rounded-lg transition-all duration-200 flex flex-col gap-1 relative ${
                      activeSessionId === session.id
                        ? "bg-ember-50/70 border border-ember-200/60 shadow-paper"
                        : "hover:bg-paper-100 border border-transparent"
                    }`}
                  >
                    {/* Active indicator — ember filament running down the
                     *  left edge of the row. Stronger affordance than the
                     *  background tint alone. */}
                    {activeSessionId === session.id && (
                      <span
                        aria-hidden
                        className="absolute left-0 top-2 bottom-2 w-[2px] rounded-r bg-ember-600"
                      />
                    )}
                    <TruncatedTitle
                      text={session.title}
                      className={`text-[13px] font-medium truncate pr-6 transition-colors ${
                        activeSessionId === session.id
                          ? "text-ember-700"
                          : "text-ink-700 group-hover:text-ink-900"
                      }`}
                    />
                    <span className="mono text-[9px] text-ink-300 tracking-[0.12em] uppercase flex items-center gap-1.5">
                      <span
                        className={`inline-block w-1 h-1 rounded-full ${
                          session.done ? "bg-emerald-600/70" : "bg-ember-500"
                        }`}
                        aria-hidden
                      />
                      {session.done ? "FILED" : "ACTIVE"}
                      <span className="text-ink-200">·</span>
                      {new Date(session.createdAt).toLocaleDateString("en-CA").replace(/-/g, ".")}
                    </span>
                  </button>
                  <DeleteSessionButton
                    session={session}
                    iconClassName="w-3 h-3"
                    onDeleteSession={onDeleteSession}
                  />
                </div>
              ))}
            </div>
          </div>

          <div>
            <div className="px-3 mb-2 flex items-center gap-2">
              <span className="mono text-[9px] font-medium text-ink-300 uppercase tracking-[0.18em]">
                Archive · Library
              </span>
              <span className="flex-1 h-px bg-ink-100" />
              {/* Bulk-clear when the archive has entries. Single confirm
               *  handled in App.tsx (per-session DELETE still fires there
               *  so the safety dialog wrapping individual deletes stays
               *  the canonical user-facing prompt). */}
              {onClearArchive && archivedSessions.length > 0 && (
                <button
                  onClick={() => onClearArchive(archivedSessions)}
                  className="mono text-[9px] text-ink-300 hover:text-red-500 transition-colors uppercase tracking-[0.18em]"
                  aria-label={`清空 ${archivedSessions.length} 条归档会话`}
                >
                  清空
                </button>
              )}
            </div>
            <div className="space-y-1">
              {archivedSessions.map((session) => (
                <div key={session.id} className="relative group">
                  <button
                    type="button"
                    onClick={() => handleSelectSession(session.id)}
                    className={`w-full text-left px-3 py-2 rounded-lg transition-all flex flex-col gap-0 relative ${
                      activeSessionId === session.id
                        ? "bg-neutral-100 border border-neutral-200"
                        : "hover:bg-neutral-50 border border-transparent"
                    }`}
                  >
                    <TruncatedTitle
                      text={session.title}
                      className={`text-[11px] font-medium truncate pr-6 ${
                        activeSessionId === session.id
                          ? "text-black"
                          : "text-neutral-500 group-hover:text-black"
                      }`}
                    />
                  </button>
                  <DeleteSessionButton
                    session={session}
                    iconClassName="w-2.5 h-2.5"
                    onDeleteSession={onDeleteSession}
                  />
                </div>
              ))}
            </div>
          </div>

          {/* Load-more affordance — only rendered when the cursor-paginated
            backend reports there's another page. Sits inside the same
            scroll container so it appears at the natural "bottom of the
            list" position. */}
          {hasMore && (
            <div className="px-3 pt-1 pb-3">
              <button
                type="button"
                onClick={() => {
                  void onLoadMore?.();
                }}
                disabled={isLoadingMore}
                className="mono w-full text-[10px] tracking-[0.18em] uppercase font-medium text-ink-400 hover:text-ember-600 bg-transparent hover:bg-paper-100 border border-ink-100 rounded-md py-2 transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
              >
                {isLoadingMore ? "LOADING…" : "LOAD · MORE"}
              </button>
            </div>
          )}
        </div>

        {/* User bar — pinned to sidebar bottom. Hidden until /sso/auth/me
          resolves so we don't briefly flash an empty row. */}
        {currentUser && (
          <div className="border-t border-neutral-100 px-3 py-2.5 flex items-center justify-between gap-2 shrink-0">
            <div className="flex items-center gap-2 min-w-0">
              {currentUser.avatar ? (
                <img
                  src={currentUser.avatar}
                  alt={currentUser.nickname}
                  className="w-6 h-6 rounded-full shrink-0 object-cover"
                />
              ) : (
                <div className="w-6 h-6 rounded-full bg-neutral-900 text-white flex items-center justify-center text-[10px] font-bold shrink-0">
                  {String(currentUser.user_id).slice(-2)}
                </div>
              )}
              <div className="flex flex-col min-w-0">
                <span className="text-[11px] font-medium text-neutral-700 truncate">
                  {currentUser.nickname}
                </span>
              </div>
            </div>
            <button
              onClick={async () => {
                // `finally` guarantees the redirect even if logout's network
                // call throws (backend unreachable) — otherwise the user is
                // stranded on the page with no way back to login.
                try {
                  await datavibeApi.logout();
                } finally {
                  datavibeApi.redirectToLogin();
                }
              }}
              className="p-1.5 hover:bg-neutral-100 rounded-lg transition-colors text-neutral-400 hover:text-red-500 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-red-500/40"
              title="退出登录"
              aria-label="退出登录"
            >
              <svg
                aria-hidden="true"
                className="w-4 h-4"
                fill="none"
                stroke="currentColor"
                viewBox="0 0 24 24"
              >
                <path
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  strokeWidth="2"
                  d="M17 16l4-4m0 0l-4-4m4 4H7m6 4v1a3 3 0 01-3 3H6a3 3 0 01-3-3V7a3 3 0 013-3h4a3 3 0 013 3v1"
                />
              </svg>
            </button>
          </div>
        )}
      </aside>
    </>
  );
};
