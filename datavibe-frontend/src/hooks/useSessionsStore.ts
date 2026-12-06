/**
 * `useSessionsStore` — owns the sessions list + active session id, the
 * boot-time hydration against the backend, and the localStorage persistence.
 *
 * Extracted out of `App.tsx` so the side-effect surface of the chat UI lives
 * next to the data it cares about (instead of as another effect among 14 in
 * the root component). Behaviour is preserved bit-for-bit:
 *
 *   * boot: render with whatever's in localStorage (instant first paint),
 *     then reconcile with the backend once `/sso/auth/me` resolves
 *   * sessions write: trailing-debounced 300 ms localStorage writes, plus a
 *     synchronous `beforeunload` flush so the cache is fresh if the user
 *     closes the tab mid-stream
 *   * active id write: immediate, no debounce (tiny string)
 *   * user changes: re-fetch + re-hydrate (handles logout → login as a
 *     different user without leaking the previous user's titles)
 */

import { useEffect, useRef, useState } from "react";

import {
  ACTIVE_SESSION_STORAGE_KEY,
  clearStoredSessions,
  loadStoredActiveSessionId,
  loadStoredOwnerId,
  mapBackendToChatSession,
  persistSessions,
} from "../services/sessionUtils.ts";
import { datavibeApi } from "../services/datavibeApi.ts";
import { logger } from "../services/logger.ts";
import type { ChatSession } from "../types.ts";

const PERSIST_DEBOUNCE_MS = 300;

export interface UseSessionsStore {
  sessions: ChatSession[];
  setSessions: React.Dispatch<React.SetStateAction<ChatSession[]>>;
  activeSessionId: string | null;
  setActiveSessionId: React.Dispatch<React.SetStateAction<string | null>>;
  /** Replace one session in place by id — common enough to inline as a helper. */
  replaceSession: (next: ChatSession) => void;
  /** Session ids that have already been through a lazy-fetch attempt
   *  (success OR fail). Auto-attach SSE in ``App.tsx`` reads this so it
   *  can defer opening the socket until the backend's authoritative
   *  message list has had a chance to land — otherwise SSE's first
   *  ``session_state`` replay would call ``replaceSession`` with the
   *  empty post-listSessions snapshot and clobber the in-flight fetch. */
  hydratedSessionIds: Set<string>;
  /** ``true`` while there's at least one more page worth of older
   *  sessions on the server. Drives the sidebar's 加载更多 affordance. */
  hasMore: boolean;
  /** ``true`` while a load-more request is in flight. Use this to
   *  disable the 加载更多 button so the user doesn't fan out duplicate
   *  requests. */
  isLoadingMore: boolean;
  /** Append the next page to the existing list. No-op when there's
   *  nothing more to fetch or when one is already in flight. */
  loadMoreSessions: () => Promise<void>;
}

// Window during which a local-only ChatSession (in ``prev`` but not in
// the backend list) is treated as "freshly created, races the backend"
// and kept on screen. Beyond this window we assume the absence is real
// (server-side wipe, expired, deleted from another tab) and let the
// reconcile drop it. 30s comfortably exceeds the sub-second race the
// guard targets and the >1s LLM-first-token latency that delays the
// user's next ``listSessions`` poll.
const RACE_GUARD_GRACE_MS = 30_000;

export function useSessionsStore(currentUserId: number | null | undefined): UseSessionsStore {
  // Sidebar starts empty even when localStorage has cached rows. The
  // optimistic first-paint from cache (changed 2026-05-11) was creating
  // surprise: after a server-side DB wipe / account purge, the cached
  // titles flashed on screen for ~50-500ms before reconcile dropped
  // them — felt like the wipe didn't take. With the LAN backend
  // returning listSessions in <50ms, paying that as cold-paint latency
  // is fine and the visual state always matches the server. The
  // activeSessionId DOES still seed from localStorage so a refresh
  // mid-session keeps the same conversation open after reconcile.
  const [sessions, setSessions] = useState<ChatSession[]>([]);
  const [activeSessionId, setActiveSessionId] = useState<string | null>(() =>
    loadStoredActiveSessionId(),
  );
  // True once the boot listSessions() has reconciled with the backend so we
  // don't re-enter the fetch on every re-render. Reset to `null` when the
  // user identity changes so a fresh login refetches.
  const [hydratedForUserId, setHydratedForUserId] = useState<number | null>(null);
  // Pagination cursor returned by the backend's last list response. ``null``
  // means "no more rows" — the sidebar hides 加载更多 in that case. ``''``
  // (initial sentinel) means "haven't asked yet".
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [isLoadingMore, setIsLoadingMore] = useState(false);
  // Ids that have been through a lazy-fetch round-trip (success OR fail).
  // Auto-attach SSE in App.tsx gates on this so the dispatcher's
  // session_state replay doesn't run with messages=[] before the backend
  // transcript arrives. Resets on remount (refresh) and on user switch
  // (next reconcile re-hydrates).
  const [hydratedSessionIds, setHydratedSessionIds] = useState<Set<string>>(new Set());

  const markHydrated = (id: string) => {
    setHydratedSessionIds((prev) => {
      if (prev.has(id)) return prev;
      const next = new Set(prev);
      next.add(id);
      return next;
    });
  };

  // --- Boot reconciliation ------------------------------------------------
  useEffect(() => {
    if (currentUserId == null) return;
    if (hydratedForUserId === currentUserId) return;

    // Cross-user privacy guard. The cache loaded synchronously into
    // ``sessions`` could belong to a different user (shared browser /
    // kiosk / dev laptop) or to the legacy untagged shape. Any of those
    // cases is "untrusted" — wipe BEFORE the listSessions response
    // lands, so the new user never sees the previous user's session
    // titles flash through.
    const cachedOwner = loadStoredOwnerId();
    if (cachedOwner !== currentUserId) {
      if (cachedOwner !== null) {
        logger.info("App", "clearing cached sessions from different owner", {
          cachedOwner,
          currentUserId,
        });
      }
      clearStoredSessions();
      setSessions([]);
      setActiveSessionId(null);
    }

    let cancelled = false;
    void (async () => {
      try {
        const page = await datavibeApi.listSessions();
        if (cancelled) return;
        setSessions((prev) => {
          const prevById = new Map<string, ChatSession>(prev.map((s) => [s.id, s]));
          const reconciled = page.sessions.map((b) =>
            mapBackendToChatSession(b, prevById.get(b.session_id)),
          );
          // Race guard: if the user clicked 启动研究 BETWEEN this listSessions
          // kickoff and its response, ``prev`` includes a freshly-created
          // session whose POST committed AFTER the backend snapshotted the
          // list. Plain replacement would drop it. Preserve any local-only
          // session — but ONLY when it was created within the last
          // ``RACE_GUARD_GRACE_MS`` window. Without the time bound, a
          // server-side wipe (DB reset, account purge) leaves every old
          // localStorage row as "local-only" forever — surfaced 2026-05-11
          // when a DB reset didn't show up in the UI.
          const now = Date.now();
          const backendIds = new Set(page.sessions.map((b) => b.session_id));
          const localOnly = prev.filter(
            (s) => !backendIds.has(s.id) && now - s.createdAt < RACE_GUARD_GRACE_MS,
          );
          return [...localOnly, ...reconciled];
        });
        setNextCursor(page.next_cursor);
        setHydratedForUserId(currentUserId);
      } catch (err) {
        logger.warn("App", "list sessions failed on boot", {
          err: err instanceof Error ? err.message : String(err),
        });
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [currentUserId, hydratedForUserId, setActiveSessionId]);

  // --- Load more (pagination) --------------------------------------------
  //
  // Single in-flight guard via ``isLoadingMore`` — the user can spam-
  // click 加载更多 (or scroll-paginate, if we ever wire that) without
  // duplicating requests or appending the same rows twice.
  //
  // Concurrency / freshness notes: if the user logs out mid-fetch we
  // could end up appending User A's older sessions onto User B's
  // hydrated list. Guard with ``currentUserId`` re-check after the
  // await; on mismatch, drop the result silently (the boot reconcile
  // for User B has already wiped state).
  const loadMoreSessions = async (): Promise<void> => {
    if (currentUserId == null) return;
    if (!nextCursor) return;
    if (isLoadingMore) return;
    setIsLoadingMore(true);
    const requestedFor = currentUserId;
    try {
      const page = await datavibeApi.listSessions({ cursor: nextCursor });
      if (currentUserId !== requestedFor) {
        // User switched while we were waiting — discard the older
        // user's data instead of contaminating the new state.
        return;
      }
      setSessions((prev) => {
        const existing = new Set(prev.map((s) => s.id));
        const newRows = page.sessions
          .filter((b) => !existing.has(b.session_id))
          .map((b) => mapBackendToChatSession(b, undefined));
        return [...prev, ...newRows];
      });
      setNextCursor(page.next_cursor);
    } catch (err) {
      logger.warn("App", "load more sessions failed", {
        err: err instanceof Error ? err.message : String(err),
      });
    } finally {
      setIsLoadingMore(false);
    }
  };

  // --- Persist sessions: 300ms trailing debounce + beforeunload flush ----
  // Without debounce every text_delta during a streaming reply rewrites the
  // entire JSON-encoded sessions array; long replies with hundreds of chunks
  // visibly stutter. Debounced flush + beforeunload covers the close-tab race.
  const sessionsRef = useRef(sessions);
  useEffect(() => {
    sessionsRef.current = sessions;
  }, [sessions]);

  useEffect(() => {
    if (typeof window === "undefined") return;
    // Don't persist before the user is known. Writing without an
    // ownerId would force every cache through the legacy-shape branch
    // on next load and re-trigger the cross-user wipe — net no
    // improvement and worse first paint after refresh during the
    // ``/sso/auth/me`` round-trip.
    if (currentUserId == null) return;
    const flush = () => {
      try {
        // ``persistSessions`` strips heavy fields (messages / resources
        // / resourcePreviews / transient streaming state) and tags the
        // envelope with ownerId. See ``toPersistedSession`` for why —
        // short version: localStorage caps at 5MB and message bodies
        // overflow it; ownerId tag is the cross-user privacy guard.
        persistSessions(currentUserId, sessionsRef.current);
      } catch (error) {
        logger.warn("App", "persist sessions failed", {
          error: error instanceof Error ? error.message : "unknown",
        });
      }
    };
    const timeoutId = window.setTimeout(flush, PERSIST_DEBOUNCE_MS);
    const onUnload = () => flush();
    window.addEventListener("beforeunload", onUnload);
    return () => {
      window.clearTimeout(timeoutId);
      window.removeEventListener("beforeunload", onUnload);
    };
  }, [sessions, currentUserId]);

  // --- Persist active session id (write-through, no debounce) ------------
  useEffect(() => {
    if (typeof window === "undefined") return;
    try {
      if (activeSessionId) {
        window.localStorage.setItem(ACTIVE_SESSION_STORAGE_KEY, activeSessionId);
      } else {
        window.localStorage.removeItem(ACTIVE_SESSION_STORAGE_KEY);
      }
    } catch (error) {
      logger.warn("App", "persist active session failed", {
        error: error instanceof Error ? error.message : "unknown",
      });
    }
  }, [activeSessionId]);

  // --- Lazy-fetch full session (messages + resources) on activate --------
  //
  // localStorage only carries metadata now (id/title/done/state), so a
  // session selected from the sidebar starts with messages=[]. Backend's
  // GET /api/sessions/{id} returns the transcript on demand — pull it
  // here. listSessions() on boot also returns empty messages for the
  // same N+1 reason, so this effect handles both paths uniformly.
  //
  // Skips:
  //   * messages already populated (recent activity, or just-finished SSE
  //     stream) — never overwrite live state with a stale fetch.
  //   * currentTurnStartedAt set — an SSE producer is filling messages
  //     in real-time, the lazy fetch would race with it.
  //
  // Reads sessions through ``sessionsRef`` so this effect doesn't re-fire
  // on every session-list mutation (every text_delta would otherwise
  // re-trigger the check). ``hydratedForUserId`` is in the deps so the
  // effect re-runs after boot reconcile flips it from null to a real
  // id — required since 2026-05-11 when ``sessions`` mounted as ``[]``
  // (option A): the first render had ``activeSessionId`` set from
  // localStorage but the session wasn't in ``sessions`` yet, so the
  // effect bailed at ``!session`` and never retried.
  const lastFetchedRef = useRef<string | null>(null);
  useEffect(() => {
    if (!activeSessionId) return;
    if (lastFetchedRef.current === activeSessionId) return;
    const session = sessionsRef.current.find((s) => s.id === activeSessionId);
    if (!session) return;
    if (session.messages.length > 0) {
      // Already populated (sendMessage path, prior cache, etc.) — flag
      // hydrated so the auto-attach SSE gate in App.tsx releases.
      markHydrated(activeSessionId);
      return;
    }
    if (session.currentTurnStartedAt) {
      // A streaming producer is already filling messages in real time
      // (e.g. the sendMessage SSE owned this session). Skip the HTTP
      // fetch — would race with the live stream — but mark hydrated so
      // any other consumer (e.g. a sidebar re-click during streaming)
      // doesn't sit waiting.
      markHydrated(activeSessionId);
      return;
    }

    lastFetchedRef.current = activeSessionId;
    let cancelled = false;
    void (async () => {
      try {
        const full = await datavibeApi.getSession(activeSessionId);
        if (cancelled) return;
        setSessions((prev) =>
          prev.map((s) => (s.id === activeSessionId ? mapBackendToChatSession(full, s) : s)),
        );
      } catch (err) {
        // Reset so the user can retry by re-clicking the sidebar entry.
        lastFetchedRef.current = null;
        logger.warn("App", "lazy-load session failed", {
          sessionId: activeSessionId,
          err: err instanceof Error ? err.message : String(err),
        });
      } finally {
        // Mark hydrated on BOTH success and failure paths so the SSE
        // auto-attach gate in App.tsx doesn't hang indefinitely on a
        // server error. The user will see whatever messages survived
        // (possibly none); SSE comes up and any in-flight turn resumes.
        if (!cancelled) {
          markHydrated(activeSessionId);
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [activeSessionId, hydratedForUserId]);

  const replaceSession = (next: ChatSession) => {
    setSessions((prev) => prev.map((s) => (s.id === next.id ? next : s)));
  };

  return {
    sessions,
    setSessions,
    activeSessionId,
    setActiveSessionId,
    replaceSession,
    hydratedSessionIds,
    hasMore: nextCursor !== null,
    isLoadingMore,
    loadMoreSessions,
  };
}
