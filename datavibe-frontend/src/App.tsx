/**
 * App.tsx — root component for the Datavibe SPA.
 *
 * The component itself stays focused on three things:
 *
 *   1. Composition  — wire shared hooks (`useAuth`, `useSessionsStore`,
 *      `useChatTimer`, `useThinkingStream`, `useResourceHydration`).
 *   2. Orchestration — `sendMessage` drives the create-session → POST
 *      message → connect SSE pipeline; `applySseEvent` handles per-event
 *      side effects.
 *   3. Layout       — sidebar / chat / result-panel three-pane shell, plus
 *      the landing screen for the empty state.
 *
 * State owned exclusively by the chat shell (input, layout collapses,
 * streamState) lives here. Anything with its own lifecycle now lives in
 * a dedicated hook under `hooks/`.
 */

import React, { Suspense, lazy, useCallback, useEffect, useMemo, useRef, useState } from "react";

import { InFlightBubble } from "./components/InFlightBubble.tsx";
import { BackendUnreachable } from "./components/BackendUnreachable.tsx";
import { NoAccess } from "./components/NoAccess.tsx";
import { CreditBadge } from "./components/CreditBadge.tsx";
import { LandingScreen } from "./components/LandingScreen.tsx";
import { MessageBubble } from "./components/MessageBubble.tsx";
import { StageGateChips } from "./components/StageGateChips.tsx";
import { SessionSidebar } from "./components/SessionSidebar.tsx";
import { useToast } from "./components/Toast.tsx";
import { UIPanel } from "./components/UIPanel.tsx";

// ResultPanel only mounts after the workflow produces resources, which
// can be many seconds (or never) into a session. Defer its bundle —
// including its react-markdown/remark configuration — until that point
// so the cold-boot payload doesn't carry the rendering pipeline.
const ResultPanel = lazy(() =>
  import("./components/ResultPanel.tsx").then((m) => ({ default: m.ResultPanel })),
);
import { useAuth } from "./hooks/useAuth.tsx";
import { useChatTimer } from "./hooks/useChatTimer.ts";
import { useDocumentTitle } from "./hooks/useDocumentTitle.ts";
import { useResourceHydration } from "./hooks/useResourceHydration.ts";
import { useSessionsStore } from "./hooks/useSessionsStore.ts";
import { useThinkingStream } from "./hooks/useThinkingStream.ts";
import {
  datavibeApi,
  ConflictError,
  CreditExhaustedError,
  RateLimitedError,
  ServiceUnavailableError,
  SessionExpiredError,
  StaleMessagesError,
  UnauthenticatedError,
  type SSEEvent,
} from "./services/datavibeApi.ts";
import { logger } from "./services/logger.ts";
import { recordTurnMetric } from "./services/metrics.ts";
import {
  buildSessionTitle,
  isStalledMidFlow,
  loadStoredRightPanelCollapsed,
  mapBackendToChatSession,
  persistRightPanelCollapsed,
  resolveActiveBadges,
  resolveUIMode,
  sortResourcesForDisplay,
} from "./services/sessionUtils.ts";
import { applySseEvent } from "./services/sseDispatch.ts";
import { createStreamState, type StreamState } from "./services/streamingState.ts";
import type { ChatSession, ProbeMessage } from "./types";

function serializeSSEError(err: unknown): string {
  if (err instanceof Error) return err.message;
  if (err instanceof MessageEvent && typeof err.data === "string")
    return `event=${err.type} data=${err.data}`;
  if (err instanceof Event) return `event=${err.type}`;
  return String(err);
}

// Grace period after a turn ends with its reply unrendered (dropped
// ``message`` frame) before the watchdog silently re-fetches the session.
// 10s leaves room for a late live ``message`` to still land on its own —
// most dropped-frame gaps self-heal well under this — while keeping the
// user's wait short when it genuinely won't.
const REPLY_RECOVERY_DELAY_MS = 10_000;

const App: React.FC = () => {
  // --- Auth + session store ----------------------------------------------
  // Boot probe: 401 redirects to /sso/auth/login via the datavibeApi interceptor,
  // so unauthenticated users never reach a usable render of the app.
  const {
    user: currentUser,
    loading: authLoading,
    error: authError,
    retry: retryAuth,
    updateCreditPercentage,
  } = useAuth();
  const {
    sessions,
    setSessions,
    activeSessionId,
    setActiveSessionId,
    replaceSession,
    hydratedSessionIds,
    hasMore: hasMoreSessions,
    isLoadingMore: isLoadingMoreSessions,
    loadMoreSessions,
  } = useSessionsStore(currentUser?.user_id ?? null);
  const toast = useToast();
  // Shared callback for both SSE connect sites (auto-attach + sendMessage)
  // so they emit the same toast shape for terminal SSE errors.
  const showSseError = useCallback(
    (msg: string) => toast.show(msg, { variant: "error", durationMs: 8_000 }),
    [toast],
  );

  // --- Local UI state ----------------------------------------------------
  const [input, setInput] = useState("");
  const [isLoading, setIsLoading] = useState(false);
  // ``isInterrupting`` stays true from the click until the in-flight turn
  // actually winds down (SSE closes, ``isLoading``/``currentTurnStartedAt``
  // both clear). Two effects below handle the transitions:
  //   1. inFlight transition false → clear isInterrupting (the real
  //      "interrupted" signal as the user observes it).
  //   2. Safety timeout: if neither the POST nor the SSE close happens
  //      within 10s the user shouldn't be stuck staring at 中断中…; we
  //      flip back so they can try something else (refresh, retry).
  const [isInterrupting, setIsInterrupting] = useState(false);
  // Global preference persisted to localStorage so a refresh keeps the user's
  // last open/collapsed choice instead of always re-popping the result panel.
  const [isRightPanelCollapsed, setIsRightPanelCollapsed] = useState(loadStoredRightPanelCollapsed);
  const [selectedResourceId, setSelectedResourceId] = useState<string | null>(null);
  // Auto-collapse the sidebar AND narrow the chat column once a workflow
  // produces resources, so the result panel gets the bulk of the viewport.
  // Manual toggles override the auto behaviour so the user can still browse
  // sessions while looking at a finished result.
  const [isSidebarCollapsedManual, setIsSidebarCollapsedManual] = useState<boolean | null>(null);
  const [isChatCollapsedManual, setIsChatCollapsedManual] = useState<boolean | null>(null);
  // Mobile-only: sidebar is fixed-position drawer instead of an inline
  // column, opened from the chat header's hamburger button. Always
  // closed on session change so the new conversation is visible.
  const [isMobileSidebarOpen, setIsMobileSidebarOpen] = useState(false);

  // Transient in-flight streaming bubble. Cleared on `message` (final summary
  // appended), `done` / `waiting` / error / new turn / session change.
  const [streamState, setStreamState] = useState<StreamState | null>(null);

  // --- Hooks: timer + thinking sidecar + resource hydration --------------
  const {
    elapsedMs,
    placeholderTick,
    start: startTimer,
    stop: stopTimer,
  } = useChatTimer(streamState, isLoading);
  const thinking = useThinkingStream(streamState, setStreamState, activeSessionId);

  // Cleanup function for the main /api/sessions/{id}/stream EventSource.
  const sseCleanupRef = useRef<(() => void) | null>(null);
  // Session id that ``sseCleanupRef`` belongs to. Tracked so a force-close
  // path (sendMessage's "kill prior SSE before opening a new one") can
  // clear the prior session's ``currentTurnStartedAt`` — otherwise the
  // prior session's dispatcher never sees a ``done``/``waiting`` event
  // and ``currentTurnStartedAt`` leaks, making the
  // ``activeSession.currentTurnStartedAt != null && !streamState`` fallback
  // bubble linger on a long-finished session.
  const sseOwnerSessionRef = useRef<string | null>(null);
  // Timestamp of the most recent main-stream close so the auto-attach
  // effect can suppress a noisy immediate re-attach after a turn-level
  // ``done``/``waiting`` event. See the comment in the effect for why.
  const recentlyClosedRef = useRef<{ sessionId: string | null; at: number }>({
    sessionId: null,
    at: 0,
  });

  // --- Derived view-model -------------------------------------------------
  // Memoise the derived projections: SSE ``text_delta`` events fire on
  // every model token, each one bumps ``sessions`` (via replaceSession)
  // and re-renders App. Without memo, every delta re-runs find / 2×
  // filter / envelope resolution AND hands a brand-new array reference
  // to ``SessionSidebar`` (which then can't bail in React's diff).
  const activeSession = useMemo(
    () => sessions.find((s) => s.id === activeSessionId) ?? null,
    [sessions, activeSessionId],
  );
  const activeSessions = useMemo(() => sessions.filter((s) => !s.isArchived), [sessions]);
  const archivedSessions = useMemo(() => sessions.filter((s) => s.isArchived), [sessions]);
  const activeEnvelope = useMemo(() => resolveActiveBadges(activeSession), [activeSession]);
  const hasResultPanel = Boolean(activeSession && activeSession.resources.length > 0);
  // Single ordering source: declared `final` deliverables pinned first.
  // Both the picker list and the default-selected resource read off this.
  const orderedResources = useMemo(
    () => sortResourcesForDisplay(activeSession?.resources ?? []),
    [activeSession?.resources],
  );
  const activeResource = useMemo(
    () =>
      orderedResources.find((r) => r.resource_id === selectedResourceId) ??
      orderedResources[0] ??
      null,
    [orderedResources, selectedResourceId],
  );
  const activePreview = activeResource
    ? (activeSession?.resourcePreviews?.[activeResource.resource_id]?.content ?? null)
    : null;
  const chatEndRef = useRef<HTMLDivElement>(null);

  // Drive resource list / preview hydration off the active session.
  useResourceHydration(activeSession, activeResource, setSessions);

  // Reflect the active session's title in the browser tab — falls back
  // to the brand title when no session is open.
  useDocumentTitle(activeSession?.title ?? null);

  // --- Effects: scroll, resource selection, cleanup -----------------------
  useEffect(() => {
    chatEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [activeSession?.messages, streamState?.deltaText, streamState?.thinking.text]);

  useEffect(() => {
    if (!activeSession) return;
    if (activeSession.resources.length === 0) {
      if (selectedResourceId !== null) setSelectedResourceId(null);
      return;
    }
    const stillExists = selectedResourceId
      ? activeSession.resources.some((r) => r.resource_id === selectedResourceId)
      : false;
    if (!stillExists) {
      // Default to the pinned final (first after ordering), not raw[0].
      // Guard the empty case: a stale selection plus an emptied list would
      // otherwise index undefined here.
      const firstResource = orderedResources[0];
      if (firstResource) setSelectedResourceId(firstResource.resource_id);
    }
    // deps 故意只跟 activeSession 的 id/resources 两个字段（effect 仅用到这两者），
    // 不依赖整个 activeSession 对象，避免其它字段变化时多余重跑。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeSession?.id, activeSession?.resources, orderedResources, selectedResourceId]);

  // Drop any leftover streaming bubble when the active session changes.
  useEffect(() => {
    setStreamState((prev) => (prev && prev.sessionId !== activeSessionId ? null : prev));
    setIsMobileSidebarOpen(false);
  }, [activeSessionId]);

  // Once an interrupt is fired, hold ``isInterrupting`` until the
  // in-flight turn observably winds down. ``isLoading`` is set
  // synchronously in ``sendMessage``; ``currentTurnStartedAt`` flips
  // null in ``stopLoadingUi`` when the SSE producer closes. Both
  // going false means the assistant turn we asked to interrupt has
  // actually finished — which is the only moment it's honest to
  // tell the user "中断完成" (button back to 发送).
  useEffect(() => {
    if (!isInterrupting) return;
    const inFlight = isLoading || activeSession?.currentTurnStartedAt != null;
    if (!inFlight) setIsInterrupting(false);
  }, [isInterrupting, isLoading, activeSession?.currentTurnStartedAt]);

  // Safety net: if neither the fetch nor the SSE close ever signals
  // completion, flip the button back after 10s so the user isn't
  // stuck. Reach here only on actually-broken paths (backend down,
  // SSE pipe stuck) — happy path always clears via the effect above.
  useEffect(() => {
    if (!isInterrupting) return;
    const id = setTimeout(() => setIsInterrupting(false), 10_000);
    return () => clearTimeout(id);
  }, [isInterrupting]);

  // Listen for fullscreen result panel request from ResultPanel.
  useEffect(() => {
    const handler = () => {
      setIsSidebarCollapsedManual(true);
      setIsChatCollapsedManual(true);
      setIsRightPanelCollapsed(false); // ensure result panel is visible
    };
    document.addEventListener("datavibe:result-fullscreen", handler);
    return () => document.removeEventListener("datavibe:result-fullscreen", handler);
  }, []);

  // Persist the right-panel open/collapsed choice globally so refreshes
  // restore it (see ``loadStoredRightPanelCollapsed`` init above).
  useEffect(() => {
    persistRightPanelCollapsed(isRightPanelCollapsed);
  }, [isRightPanelCollapsed]);

  // Always-latest mirror of ``sessions`` so the SSE dispatch cursor (below)
  // can resolve the freshest version of a socket's OWNER session by id. This
  // picks up lazy-fetched messages without a stale closure capture (the
  // ``handleSessionState`` → ``replaceSession`` with messages=[] hazard) AND
  // — critically — without binding the cursor to the *active* session, which
  // crossed streams into the wrong session when the single main socket
  // outlived a sidebar switch. Assigned during render so it's current before
  // any post-commit SSE event fires.
  const sessionsRef = useRef(sessions);
  sessionsRef.current = sessions;

  // Mid-turn refresh recovery: when the active session is not done and
  // we don't yet have an open SSE for it (page just mounted, or user
  // switched to a still-running session from the sidebar), auto-attach
  // a listener. The backend's ``turn_resume`` event will rebuild
  // streamState + restore ``currentTurnStartedAt`` so the in-flight
  // bubble + "已思考 Ns" timer pick up where they left off. If no
  // producer is actually running, the backend just replays the last
  // ``session_state`` and the socket sits idle on its 30s ping cycle —
  // fine. Pinned 2026-05-11 — without this effect, ``connectSSE`` only
  // fires from ``sendMessage``, leaving refreshes with a dead SSE
  // socket and no way to see the in-flight bubble.
  //
  // ``status==='in_progress'`` is NOT a sufficient guard because the
  // persisted ``session_state`` lags real producer state: when the user
  // clicks a confirm gate, status remains ``waiting_for_confirmation``
  // until the LLM emits a new state event mid-turn. By that time we'd
  // already need to be subscribed.
  const activeSessionDone = activeSession?.done;
  // Hydration gate: a fresh refresh lands with sessions populated from
  // listSessions (metadata only — messages stripped for N+1 reasons) BUT
  // ``useSessionsStore``'s lazy-fetch hasn't returned yet, so
  // ``activeSession.messages`` is ``[]``. If we open the SSE socket now,
  // the backend's first replayed ``session_state`` runs through
  // ``handleSessionState`` which does ``{...sessionRef.current, sessionState}``
  // — and ``sessionRef.current`` is the empty-messages snapshot.
  // ``replaceSession(updated)`` then writes ``messages=[]`` into the store,
  // racing against the lazy-fetch that's about to land with the real
  // transcript. Outcome: previous conversation flashes empty on refresh.
  //
  // Fix: hold off auto-attaching the SSE socket until lazy-fetch has at
  // least attempted to populate messages (``hydratedSessionIds`` flips for
  // both success AND failure, so we don't hang on a server error).
  // Costs ~50-200ms of "in-flight bubble appears slightly later" — far
  // less jarring than seeing the previous conversation evaporate. The
  // ``messages.length > 0`` short-circuit covers fresh sessions started
  // via ``sendMessage`` (which already has the user's first message in
  // the array) so we don't burden them with the wait.
  const hydrationPending =
    activeSession != null &&
    activeSession.messages.length === 0 &&
    !hydratedSessionIds.has(activeSession.id);
  useEffect(() => {
    if (!activeSession) return;
    if (activeSessionDone) return;
    if (sseCleanupRef.current) return; // already attached (sendMessage path)
    if (hydrationPending) return;
    // Suppress re-attach for a brief window after the dispatcher closed
    // the socket on a turn-level ``done``/``waiting`` event. Without
    // this guard, any state update that touches the active session (e.g.
    // ``stopLoadingUi`` nulling ``currentTurnStartedAt``) re-fires this
    // effect, opens a fresh EventSource, and the backend immediately
    // emits a CONNECTING-state error because there's no in-flight
    // producer to subscribe to. Manifested as one
    // "auto-attach SSE error attempt:0 readyState:CONNECTING" warning
    // per turn-end. ``sendMessage`` re-opens explicitly when the user
    // sends the next message; page-refresh-mid-turn recovery still
    // works because that path hits this effect cold (no prior close).
    if (
      recentlyClosedRef.current.sessionId === activeSession.id &&
      Date.now() - recentlyClosedRef.current.at < 2000
    ) {
      return;
    }

    const sessionId = activeSession.id;
    // Wrap the always-current ref in the cursor shape the dispatcher
    // expects. Getter so the dispatcher reads the latest activeSession
    // at event time (not the stale closure capture from when this
    // effect first ran), but ``sessionRef.current = updated`` writes
    // still flow back through the same ref slot so subsequent handlers
    // in the same SSE flush see each other's mutations.
    const sessionRef = {
      get current() {
        // Bind to the socket's OWNER session (``sessionId``), resolved fresh
        // from the store each event — NOT the active session. The single main
        // socket can outlive a sidebar switch (see the ``sseCleanupRef``
        // early-return guard above), so reading the active session here
        // misattributed this stream's events to whatever the user switched to.
        // Reading the latest owner row also keeps lazy-fetched messages from
        // being clobbered. If the owner row vanished, fall back to the
        // captured activeSession — the dispatcher's ownerSessionId guard then
        // drops the event rather than writing it to the wrong session.
        return sessionsRef.current.find((s) => s.id === sessionId) ?? activeSession;
      },
      set current(_next: ChatSession) {
        // No-op: owner mutations persist via ``replaceSession`` (keyed by id)
        // and the getter re-reads the owner each event. Writing back to a
        // shared active ref here is exactly what caused the cross-session bug.
      },
    };
    const stopLoadingUi = () => {
      stopTimer();
      setIsLoading(false);
      setSessions((prev) =>
        prev.map((s) => (s.id === sessionId ? { ...s, currentTurnStartedAt: null } : s)),
      );
    };
    const closeMainStream = () => {
      if (sseCleanupRef.current) {
        sseCleanupRef.current();
        sseCleanupRef.current = null;
        sseOwnerSessionRef.current = null;
        recentlyClosedRef.current = { sessionId, at: Date.now() };
      }
    };
    const handle = (event: SSEEvent) => {
      applySseEvent(event, {
        sessionRef,
        ownerSessionId: sessionId,
        actions: {
          replaceSession,
          stopLoadingUi,
          closeThinkingStream: thinking.closeStream,
          setStreamState,
          closeMainStream,
          updateCreditPercentage,
          showError: showSseError,
        },
      });
    };
    sseCleanupRef.current = datavibeApi.connectSSE(
      sessionId,
      handle,
      (err) =>
        logger.warn("App", "auto-attach SSE error", {
          sessionId,
          err: serializeSSEError(err),
        }),
      () => {
        // Reconnect loop exhausted on an auto-attach. The user-visible
        // surface mirrors ``sendMessage``'s give-up branch (toast +
        // session error banner) so a turn that was killed mid-stream
        // (uvicorn worker died, run_id evicted) doesn't leave the user
        // staring at a placeholder bubble with no signal.
        logger.warn("App", "auto-attach SSE give-up", { sessionId });
        stopLoadingUi();
        closeMainStream();
        setSessions((prev) =>
          prev.map((s) =>
            s.id === sessionId
              ? { ...s, error: "与服务器的连接已断开。请刷新页面或稍后重试。" }
              : s,
          ),
        );
        toast.show("与服务器的连接已断开。请刷新页面或稍后重试。", {
          variant: "error",
          durationMs: 0,
        });
      },
    );
    sseOwnerSessionRef.current = sessionId;

    return () => {
      // Active session changed (or component unmounted) — drop the
      // listener so a new attach can run cleanly.
      if (sseCleanupRef.current) {
        sseCleanupRef.current();
        sseCleanupRef.current = null;
        sseOwnerSessionRef.current = null;
      }
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeSession?.id, activeSessionDone, hydrationPending, authLoading]);

  // --- Handlers -----------------------------------------------------------

  // Reply-recovery: silently re-fetch a session whose just-ended turn left
  // its reply unrendered (``replyMissingAt`` set by the SSE ``done`` handler
  // when the committing ``message`` frame was dropped). ``getSession`` pulls
  // the persisted reply with zero page reload / scroll loss. On failure (or
  // the reply still genuinely absent) flips ``replyRecoveryFailed`` so the
  // inline card surfaces a manual escape hatch. Idempotent + non-destructive:
  // a false-positive trigger just re-syncs state with backend truth.
  const recoverMissingReply = useCallback(
    async (sessionId: string) => {
      const prev = sessionsRef.current.find((s) => s.id === sessionId);
      if (!prev || prev.replyMissingAt == null) return;
      try {
        const resp = await datavibeApi.getSession(sessionId);
        const refreshed = mapBackendToChatSession(resp, prev);
        const recovered = refreshed.messages[refreshed.messages.length - 1]?.role === "assistant";
        // ``mapBackendToChatSession`` already nulls the recovery pair when the
        // refreshed tail is an assistant reply; only the still-missing case
        // needs an explicit ``failed`` flip to stop the watchdog re-arming.
        replaceSession(recovered ? refreshed : { ...refreshed, replyRecoveryFailed: true });
        logger[recovered ? "info" : "warn"](
          "App",
          recovered ? "reply recovery succeeded" : "reply recovery still missing after refetch",
          { sessionId },
        );
      } catch (err) {
        logger.warn("App", "reply recovery refetch failed", {
          sessionId,
          error: err instanceof Error ? err.message : "unknown",
        });
        setSessions((list) =>
          list.map((s) => (s.id === sessionId ? { ...s, replyRecoveryFailed: true } : s)),
        );
      }
    },
    // sessionsRef / replaceSession / setSessions are stable; deps intentionally empty.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [],
  );

  // Reply-recovery watchdog: a turn ended with its reply unrendered
  // (``replyMissingAt`` set in the SSE ``done`` handler). Wait out the grace
  // period — a late live ``message`` may still self-heal the gap — then
  // silently re-fetch. ``replyRecoveryFailed`` short-circuits so a failed
  // attempt doesn't re-arm; the only re-entry is the card's manual retry.
  const activeReplyMissingAt = activeSession?.replyMissingAt ?? null;
  const activeReplyRecoveryFailed = activeSession?.replyRecoveryFailed ?? false;
  useEffect(() => {
    if (!activeSession || activeReplyMissingAt == null || activeReplyRecoveryFailed) return;
    const sessionId = activeSession.id;
    const timer = window.setTimeout(() => {
      void recoverMissingReply(sessionId);
    }, REPLY_RECOVERY_DELAY_MS);
    return () => window.clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeSession?.id, activeReplyMissingAt, activeReplyRecoveryFailed]);

  // The "+" button used to insert a placeholder session into the sidebar
  // with a local-only id, which forced us to track a separate
  // ``backendSessionId`` field until the real id arrived. Simpler: just
  // bounce to the landing input and let the real session_id come back from
  // POST /api/sessions in one step.
  const openBlankSession = () => {
    setActiveSessionId(null);
    setInput("");
    // Clear isLoading too: if the user hits "新会话" while a prior turn's
    // sendMessage is mid-flight (or stuck after a 409 — see chaos pass
    // 2026-05-12), the landing screen otherwise renders "启动中…" disabled
    // with no recovery short of a page reload. Landing has no SSE, so
    // nothing else will flip this flag back.
    setIsLoading(false);
  };

  const sendMessage = async (overrideInput?: string) => {
    const text = (overrideInput || input).trim();
    if (!text || isLoading) return;

    // Optimistic-concurrency token: the id of the last message the user has
    // actually seen, captured BEFORE we optimistically append their new one.
    // If a reply landed but never rendered (dropped SSE `message` event), the
    // client's tail id is stale and the backend rejects the send
    // (StaleMessagesError) so the user reviews the missed reply first. Null
    // for a brand-new session (no prior message) → backend skips the check.
    const expectedLastMessageId = activeSession?.messages.at(-1)?.id ?? null;

    // Close existing SSE before starting a new run. Snapshot the owner
    // BEFORE invoking the cleanup so the comparison below can wipe the
    // orphaned ``currentTurnStartedAt`` on the *prior* session if it
    // differs from the new turn's target. Without that wipe, the prior
    // session's dispatcher never gets a ``done``/``waiting`` event (the
    // SSE is dead before they arrive), so its ``currentTurnStartedAt``
    // leaks and the per-session loading fallback lingers on a session
    // whose turn was killed long ago.
    const priorOwnerSessionId = sseOwnerSessionRef.current;
    if (sseCleanupRef.current) {
      sseCleanupRef.current();
      sseCleanupRef.current = null;
      sseOwnerSessionRef.current = null;
    }

    let session: ChatSession;

    // No active session = first message of a brand-new conversation.
    // (The second clause used to exist for "blank placeholder sessions
    // with backendSessionId === null", but that path was removed when
    // we collapsed id == backendSessionId — sessions only exist after
    // POST /api/sessions returns now.)
    if (!activeSession) {
      try {
        const { session_id, title } = await datavibeApi.createSession(text);
        const newSession: ChatSession = {
          id: session_id,
          title,
          messages: [{ role: "user" as const, content: text, timestamp: Date.now() }],
          createdAt: Date.now(),
          done: false,
          error: null,
          sessionState: null,
          resources: [],
          resourcePreviews: {},
          currentTurnStartedAt: null,
          lastDoneAt: null,
          replyMissingAt: null,
        };
        setSessions((prev) => [newSession, ...prev]);
        setActiveSessionId(session_id);
        session = newSession;
        setInput("");
      } catch (error) {
        if (error instanceof UnauthenticatedError) {
          // Login redirect already in flight via the request interceptor;
          // bail without surfacing a confusing toast.
          return;
        }
        const message = error instanceof Error ? error.message : "创建会话失败";
        logger.error("App", "createSession error", { error: message });
        if (error instanceof CreditExhaustedError) {
          // Quota exhausted on create. Snap the local badge to 100% so the
          // composer no longer suggests headroom, and emit an explicit
          // toast (no auto-dismiss — the user needs to act on this).
          updateCreditPercentage(100);
          toast.show(message, { variant: "error", durationMs: 10_000 });
        } else if (error instanceof RateLimitedError || error instanceof ServiceUnavailableError) {
          // Rate-limit / SSO-degraded → toast with the backend's message.
          // No session was created, so there's no chip-row to attach this
          // to — toast is the only UI surface that can carry it.
          toast.show(message, {
            variant: "warn",
            durationMs:
              error instanceof RateLimitedError
                ? Math.min(error.retryAfterSeconds * 1000, 10_000)
                : 6_000,
          });
        } else {
          toast.show(`创建会话失败：${message}`, { variant: "error" });
        }
        return;
      }
    } else {
      // Block only after the user has explicitly clicked "确认完成";
      // ``done=true`` alone keeps the conversation open for follow-ups
      // (matches the button disable / input placeholder logic below and
      // the design comment on ``isResultFocused``).
      if (activeSession.done && activeSession.userConfirmedDone === true) return;
      // Append user message locally (backend also stores it).
      const nextSession: ChatSession = {
        ...activeSession,
        title: activeSession.messages.length === 0 ? buildSessionTitle(text) : activeSession.title,
        messages: [
          ...activeSession.messages,
          { role: "user" as const, content: text, timestamp: Date.now() },
        ],
        error: null,
      };
      replaceSession(nextSession);
      session = nextSession;
      setInput("");
    }

    // Wipe orphaned ``currentTurnStartedAt`` on the prior SSE owner if we
    // just force-closed its stream above and the new turn targets a
    // different session. See the matching comment at the force-close.
    if (priorOwnerSessionId && priorOwnerSessionId !== session.id) {
      setSessions((prev) => {
        // Skip the array rebuild when there's nothing to clear so we
        // don't fan out a no-op re-render to every memo'd consumer
        // (sidebar list, activeSessions/archivedSessions, etc.).
        const target = prev.find((s) => s.id === priorOwnerSessionId);
        if (!target || target.currentTurnStartedAt == null) return prev;
        return prev.map((s) =>
          s.id === priorOwnerSessionId ? { ...s, currentTurnStartedAt: null } : s,
        );
      });
    }

    setIsLoading(true);
    startTimer();
    const turnStartedAt = Date.now();
    // Every log line below this point that goes through `turnLog` will
    // automatically carry sessionId + userId, so a single grep can pull
    // all events for one user's turn out of the firehose.
    const turnLog = logger.scoped({
      sessionId: session.id,
      userId: currentUser?.user_id ?? null,
    });
    const metricScope = { sessionId: session.id, userId: currentUser?.user_id ?? null };
    let firstTokenRecorded = false;
    // ``stopLoadingUi`` can be called from two SSE branches in the same
    // turn — ``session_state`` with ``status === 'completed'`` AND the
    // subsequent ``done`` / ``waiting`` event. Without a guard, the
    // turn.total_ms metric fires twice (audit caught this 2026-05-10).
    // Latch on first call.
    let turnEnded = false;

    // New turn → fresh in-flight bubble. Close any leftover thinking sidecar
    // from a previous turn (it would otherwise keep appending into the wrong
    // bubble's pane).
    thinking.closeStream();
    setStreamState(createStreamState(session.id));

    // Clear the previous turn's gate state so the "确认，继续 / 修订意见"
    // buttons disappear the moment the user takes an action. Without this
    // reset they linger from the prior session_state until the new turn's
    // state event arrives — making it look like the gate is still active
    // even though the LLM is already working on the next response.
    // Also stamp ``currentTurnStartedAt`` so '已思考 Ns' survives a page
    // refresh — the timer reads this persisted timestamp instead of the
    // in-memory ``elapsedMs``.
    replaceSession({
      ...session,
      currentTurnStartedAt: turnStartedAt,
      sessionState: session.sessionState
        ? { ...session.sessionState, status: "in_progress", user_action_required: "none" }
        : { status: "in_progress", user_action_required: "none" },
    });

    turnLog.info("App", "sendMessage start");

    const stopLoadingUi = () => {
      // Idempotent — see ``turnEnded`` declaration. The metric fires
      // exactly once per turn even if both ``session_state(completed)``
      // and ``done`` arrive.
      if (turnEnded) return;
      turnEnded = true;
      stopTimer();
      setIsLoading(false);
      recordTurnMetric("turn.total_ms", Date.now() - turnStartedAt, metricScope);
      // Clear the persisted turn-start timestamp so '已思考 Ns' disappears
      // along with the in-flight bubble.
      const sessionId = session.id;
      setSessions((prev) =>
        prev.map((s) => (s.id === sessionId ? { ...s, currentTurnStartedAt: null } : s)),
      );
    };

    const closeMainStream = () => {
      if (sseCleanupRef.current) {
        sseCleanupRef.current();
        sseCleanupRef.current = null;
        sseOwnerSessionRef.current = null;
        recentlyClosedRef.current = { sessionId: session.id, at: Date.now() };
      }
    };

    try {
      // Send the user message; backend returns immediately and runs async.
      // ``expectedLastMessageId`` is the stale-view guard token.
      const sendResult = await datavibeApi.sendMessage(session.id, text, expectedLastMessageId);

      // Stamp the server id onto the optimistic user message (still the
      // transcript tail — the assistant reply arrives later via SSE). Without
      // this the user's own messages carry no id, so the NEXT send's
      // stale-check token would be null and a missed reply wouldn't be caught
      // (the missed-reply case leaves this user message as the tail).
      if (sendResult.message_id) {
        const stampedId = sendResult.message_id;
        setSessions((prev) =>
          prev.map((s) => {
            if (s.id !== session.id) return s;
            const last = s.messages[s.messages.length - 1];
            if (!last || last.role !== "user" || last.id) return s;
            return {
              ...s,
              messages: [...s.messages.slice(0, -1), { ...last, id: stampedId }],
            };
          }),
        );
      }

      // Mutable cursor for the SSE dispatcher — each handler that mutates
      // the active session updates this so subsequent events see the latest
      // version (mirrors the `let session = ...` pattern that lived inline).
      const sessionRef = { current: session };
      const handleSSEEvent = (event: SSEEvent) => {
        turnLog.debug("App", "SSE event", { event: event.event });
        // First *content-bearing* event marks the user-perceived
        // "agent started replying" instant. We treat text_delta and
        // tool_call as the trigger — phase/heartbeat are housekeeping
        // and don't show up in the bubble immediately.
        if (!firstTokenRecorded && (event.event === "text_delta" || event.event === "tool_call")) {
          firstTokenRecorded = true;
          recordTurnMetric("turn.first_token_ms", Date.now() - turnStartedAt, metricScope);
        }
        applySseEvent(event, {
          sessionRef,
          ownerSessionId: session.id,
          actions: {
            replaceSession,
            stopLoadingUi,
            closeThinkingStream: thinking.closeStream,
            setStreamState,
            closeMainStream,
            updateCreditPercentage,
            showError: showSseError,
          },
        });
      };

      sseCleanupRef.current = datavibeApi.connectSSE(
        session.id,
        handleSSEEvent,
        (err) => turnLog.warn("App", "SSE error", { error: err }),
        () => {
          // Reconnect loop exhausted — the user is staring at a frozen
          // in-flight bubble with no idea what's happening. Tear down
          // the streaming UI and surface a visible message via the
          // session-level error channel (rendered as the red banner
          // under the input).
          turnLog.error("App", "SSE give-up surfaced to user");
          stopLoadingUi();
          closeMainStream();
          thinking.closeStream();
          setStreamState(null);
          setSessions((prev) =>
            prev.map((s) =>
              s.id === session.id
                ? { ...s, error: "与服务器的连接已断开。请刷新页面或稍后重试。" }
                : s,
            ),
          );
          toast.show("与服务器的连接已断开。请刷新页面或稍后重试。", {
            variant: "error",
            durationMs: 0,
          });
        },
      );
      sseOwnerSessionRef.current = session.id;
    } catch (error) {
      if (error instanceof UnauthenticatedError) {
        // Login redirect already in flight; tear down transient UI but
        // don't pollute the session with a fake assistant error message.
        stopLoadingUi();
        closeMainStream();
        thinking.closeStream();
        setStreamState(null);
        return;
      }

      const message = error instanceof Error ? error.message : "未知接口错误";
      logger.error("App", "sendMessage error", { error: message });
      stopLoadingUi();
      closeMainStream();
      thinking.closeStream();
      setStreamState(null);

      // Stale view: the user sent while a reply they never saw already
      // existed (dropped SSE `message` event). Refetch the session so the
      // missed reply + any session_state it carried render — this also rolls
      // back our optimistic user-message append. Put their text back in the
      // input so they review and decide whether to resend; do NOT auto-resend.
      if (error instanceof StaleMessagesError) {
        try {
          const resp = await datavibeApi.getSession(session.id);
          const refreshed = mapBackendToChatSession(resp, session);
          // Clear the optimistic in-flight timer (mapBackendToChatSession
          // preserves it from prev) so the bubble fallback doesn't linger.
          replaceSession({ ...refreshed, currentTurnStartedAt: null, error: null });
        } catch (refetchErr) {
          logger.warn("App", "stale-messages refetch failed", {
            sessionId: session.id,
            error: refetchErr instanceof Error ? refetchErr.message : "unknown",
          });
        }
        setInput(text);
        toast.show("刚收到新回复，已为你加载；你的内容已放回输入框，确认后再发送。", {
          variant: "warn",
          durationMs: 6_000,
        });
        return;
      }

      // 410 → the platform TTL-evicted this session; it can't be continued.
      // This is NOT a turn failure, so don't inject a fake assistant error row
      // (the generic fallback would). Tell the user plainly to start a new
      // conversation, keep their text so it isn't lost, and clear the in-flight
      // error chip.
      if (error instanceof SessionExpiredError) {
        toast.show(message, { variant: "error", durationMs: 10_000 });
        setInput(text);
        replaceSession({ ...session, error: null });
        return;
      }

      // 402 → credit exhausted. Surface prominently (error toast, longer
      // dwell) and snap the local credit badge to 100% so it stops
      // suggesting headroom that the backend just rejected.
      if (error instanceof CreditExhaustedError) {
        updateCreditPercentage(100);
        toast.show(message, { variant: "error", durationMs: 10_000 });
        replaceSession({ ...session, error: null });
        return;
      }

      // 429 / 503 are transient — surface as a toast so the user knows
      // to retry, but do NOT inject a fake assistant message into the
      // transcript. The user's outgoing message is already there; on
      // retry the same content can be re-sent and will land cleanly.
      // Other errors (4xx/5xx that are session-specific) DO warrant the
      // chip + assistant-error row so the failure is visible inline.
      if (error instanceof RateLimitedError) {
        toast.show(message, {
          variant: "warn",
          durationMs: Math.min(error.retryAfterSeconds * 1000, 10_000),
        });
        // Clear the previous error chip if any — this turn just got
        // pushed back by the limiter, not failed for content reasons.
        replaceSession({ ...session, error: null });
        return;
      }
      if (error instanceof ConflictError) {
        // 409 means a turn is already streaming — the SSE stream from
        // the previous sendMessage is still alive. Surface as a toast
        // and let the stream continue; do NOT inject a fake error
        // message or tear down the stream state.
        toast.show(message, { variant: "warn", durationMs: 4_000 });
        replaceSession({ ...session, error: null });
        return;
      }
      if (error instanceof ServiceUnavailableError) {
        toast.show(message, { variant: "warn", durationMs: 6_000 });
        replaceSession({ ...session, error: null });
        return;
      }

      const failedSession: ChatSession = {
        ...session,
        error: message,
        messages: [
          ...session.messages,
          {
            role: "assistant" as const,
            content: `接口调用失败：${message}`,
            timestamp: Date.now(),
          },
        ],
      };
      replaceSession(failedSession);
    }
  };

  // Fire the interrupt request for the active session's in-flight turn.
  // Idempotent on the backend.
  //
  // ``isInterrupting`` is NEVER cleared by this function — not on POST
  // resolve, not on POST failure. The POST only acknowledges the
  // request reached the backend; "interrupted" as the user observes
  // it means the SSE stream closed and the loading state has gone
  // away. Two effects drive the clear:
  //
  //   1. ``isLoading`` + ``currentTurnStartedAt`` both flip false →
  //      the assistant turn we asked to interrupt has actually
  //      finished. Happy path.
  //   2. 10s safety timeout — if for any reason neither the POST nor
  //      the SSE close ever produces a signal, flip back so the user
  //      isn't stuck.
  //
  // Why not let POST failure clear ``isInterrupting``: the user
  // explicitly asked the button NOT to flip back to a clickable
  // "中断" before completion — otherwise a double-click during a
  // network blip lands a second POST against the now-cancelling
  // session. POST failure stays as "中断中…" until either the turn
  // finishes on its own (SSE close → effect clears) or the safety
  // timer expires.
  const interruptActive = async () => {
    if (!activeSession || isInterrupting) return;
    setIsInterrupting(true);
    try {
      await datavibeApi.interruptSession(activeSession.id);
    } catch (err) {
      const message = err instanceof Error ? err.message : String(err);
      logger.warn("App", "interrupt failed", { error: message });
      // Intentional: do not clear ``isInterrupting`` here. See block
      // comment above for the reasoning.
    }
  };

  // Archive flips the Library bin flag on the backend (PATCH /api/sessions/{id}).
  // Was localStorage-only before 2026-05-11 — across devices / after cache
  // clear, archives silently vanished. Now optimistic-update locally and
  // roll back on API failure so the sidebar reflects truth even if the
  // network hiccups.
  const archiveSession = (id: string) => {
    const prevSession = sessions.find((s) => s.id === id);
    setSessions((prev) => prev.map((s) => (s.id === id ? { ...s, isArchived: true } : s)));
    setActiveSessionId(null);
    void (async () => {
      try {
        await datavibeApi.patchSession(id, { is_archived: true });
      } catch (err) {
        logger.warn("App", "archive failed; rolling back", {
          sessionId: id,
          err: err instanceof Error ? err.message : String(err),
        });
        if (prevSession) {
          setSessions((prev) =>
            prev.map((s) => (s.id === id ? { ...s, isArchived: prevSession.isArchived } : s)),
          );
        }
        toast.show("存档失败，请稍后重试", { variant: "error" });
      }
    })();
  };

  const clearArchive = (toClear: ChatSession[]) => {
    if (toClear.length === 0) return;
    // One confirm for the whole batch — typing through 30 individual
    // dialogs would be intolerable. The wording surfaces the count so
    // the user can't accidentally nuke a larger set than expected.
    const ok = window.confirm(
      `确认清空 ${toClear.length} 条归档会话？\n\n此操作会同时停止后端任务并清除对话记录，不可恢复。`,
    );
    if (!ok) return;
    const ids = toClear.map((s) => s.id);
    // Optimistic batch removal — UI updates instantly. Backend deletes
    // run in parallel; per-call errors are toasted but do not block the
    // local removal of other sessions in the batch.
    setSessions((prev) => prev.filter((s) => !ids.includes(s.id)));
    if (activeSessionId && ids.includes(activeSessionId)) setActiveSessionId(null);
    let failed = 0;
    void Promise.all(
      toClear.map((s) =>
        datavibeApi.deleteSession(s.id).catch((err) => {
          failed += 1;
          logger.warn("App", "backend deleteSession failed (bulk)", {
            backendId: s.id,
            err: err instanceof Error ? err.message : String(err),
          });
        }),
      ),
    ).then(() => {
      if (failed === 0) {
        toast.show(`已清空 ${toClear.length} 条归档会话`, { variant: "success" });
      } else {
        toast.show(`清空完成，但 ${failed} 条删除失败`, { variant: "error" });
      }
    });
  };

  const deleteSession = (id: string, e: React.MouseEvent) => {
    e.stopPropagation();
    const target = sessions.find((s) => s.id === id);
    if (!target) return;
    // Native confirm is loud on purpose — delete cascades the backend
    // run + transcript and there is no Trash to recover from. The
    // alternative (undo toast) was tempting but fails closed-tab and
    // network-flap edge cases.
    const ok = window.confirm(
      `确认删除会话「${target.title}」？\n\n此操作会同时停止后端任务并清除对话记录，不可恢复。`,
    );
    if (!ok) return;

    // Optimistic local removal — UI feels instant. Backend call
    // cascades platform run cancel + DB delete; idempotent so a race
    // with another tab is fine.
    setSessions((prev) => prev.filter((s) => s.id !== id));
    if (activeSessionId === id) setActiveSessionId(null);
    void datavibeApi
      .deleteSession(target.id)
      .then(() => {
        toast.show(`会话「${target.title}」已删除`, { variant: "success" });
      })
      .catch((err) => {
        logger.warn("App", "backend deleteSession failed", {
          backendId: target.id,
          err: err instanceof Error ? err.message : String(err),
        });
        toast.show("删除失败，请稍后重试", { variant: "error" });
      });
  };

  // --- Layout flags -------------------------------------------------------
  // Workflow-done UX: once the active session is done and there's a result
  // panel to show, default to "result-focused" layout — sidebar collapsed
  // to a thin strip, chat narrowed. Manual toggles override these defaults.
  // Only activate result-focused when user has explicitly confirmed done
  // (userConfirmedDone). Until then, is_final may be true but the user
  // can still ask follow-up questions.
  const isResultFocused =
    activeSession?.done === true && activeSession?.userConfirmedDone === true && hasResultPanel;
  const isSidebarCollapsed = isSidebarCollapsedManual ?? isResultFocused;
  // Collapse the chat column to w-0 only when the result panel will actually
  // render. Otherwise (right panel collapsed, or no result panel), keep it
  // flex-1 to avoid a blank page: "chat at w-0 + result panel not rendered
  // because isRightPanelCollapsed" leaves both sides empty (reproducible for
  // confirmed-done sessions with the right panel collapsed).
  const isChatNarrow =
    hasResultPanel && !isRightPanelCollapsed && (isChatCollapsedManual ?? isResultFocused);

  const handleConfirmDone = (sessionId: string) => {
    const session = sessions.find((s) => s.id === sessionId);
    if (!session) return;
    replaceSession({ ...session, userConfirmedDone: true });
  };

  // Boot probe still in flight. Render nothing so we don't mount
  // `<LandingScreen>` — its lazy `<LandingScene>` chunk would start
  // fetching, then get aborted by the imminent SSO redirect on 401,
  // and Suspense would re-throw the rejection ("error loading
  // dynamically imported module") into `<ErrorBoundary>`, flashing the
  // "页面出现异常" recovery page right before the navigation completes.
  // Matches the "quiet spinner instead of flashing a 'logged out'
  // state" intent documented in useAuth.
  if (authLoading && !currentUser) {
    return null;
  }

  // Boot probe couldn't reach the backend (network error / 502 / 503 / 504).
  // Replace the whole viewport with a friendly retry screen — rendering the
  // SPA shell would look misleadingly normal (empty landing screen, empty
  // sidebar, no user avatar) and let the user type into a dead app.
  // `useAuth` already drives the exponential-backoff auto-retry; this branch
  // just surfaces the state. Must come after all hook calls above to
  // satisfy React's rules of hooks.
  if (authError === "unreachable") {
    return <BackendUnreachable onRetry={retryAuth} />;
  }

  // Authenticated but not on the backend account whitelist
  // (ACCESS_WHITELIST_USER_IDS). /sso/auth/me is ungated and returns
  // has_access=false; the functional API 403s for this user, so render a
  // dedicated screen rather than the broken SPA shell (empty sidebar +
  // landing input that 403s on submit). Only when explicitly false —
  // missing / true means allowed (feature off or older backend).
  if (currentUser && currentUser.has_access === false) {
    return (
      <NoAccess
        userId={currentUser.user_id}
        nickname={currentUser.nickname}
        onSwitchAccount={() => {
          // Mirror the sidebar logout: revoke then bounce to SSO login so
          // the user can try another account. ``finally`` guarantees the
          // redirect even if the logout call itself fails.
          void datavibeApi.logout().finally(() => datavibeApi.redirectToLogin());
        }}
      />
    );
  }

  return (
    <div className="flex h-screen overflow-hidden bg-white text-neutral-800">
      <SessionSidebar
        collapsed={isSidebarCollapsed}
        mobileOpen={isMobileSidebarOpen}
        onMobileClose={() => setIsMobileSidebarOpen(false)}
        activeSessionId={activeSessionId}
        activeSessions={activeSessions}
        archivedSessions={archivedSessions}
        onSelectSession={setActiveSessionId}
        onClearActiveSession={() => setActiveSessionId(null)}
        onNewSession={openBlankSession}
        onDeleteSession={deleteSession}
        onClearArchive={clearArchive}
        hasMore={hasMoreSessions}
        isLoadingMore={isLoadingMoreSessions}
        onLoadMore={loadMoreSessions}
      />

      <main className="flex-1 flex flex-col overflow-hidden relative">
        {!activeSession ? (
          <LandingScreen
            input={input}
            isLoading={isLoading}
            onInputChange={setInput}
            onLaunch={() => sendMessage()}
            creditUsedPercentage={currentUser?.credit_used_percentage}
          />
        ) : (
          <div className="flex-1 flex overflow-hidden relative">
            <div
              className={`print-hidden flex flex-col bg-white transition-[width,border-color] duration-500 ease-in-out ${
                isChatNarrow
                  ? "w-0 border-r-0 overflow-hidden"
                  : hasResultPanel && !isRightPanelCollapsed
                    ? "w-[480px] shrink-0 border-r border-neutral-100"
                    : "flex-1 border-r border-neutral-100"
              }`}
            >
              <header className="h-16 border-b border-ink-100 flex items-center justify-between px-6 bg-white/90 backdrop-blur-sm shrink-0 z-10">
                <div className="flex items-center gap-2.5">
                  <button
                    type="button"
                    onClick={() => setIsMobileSidebarOpen(true)}
                    className="md:hidden p-1.5 -ml-1.5 rounded-lg hover:bg-paper-100 text-ink-400 hover:text-ink-900 transition-colors"
                    aria-label="打开会话列表"
                  >
                    <svg
                      aria-hidden="true"
                      className="w-5 h-5"
                      fill="none"
                      stroke="currentColor"
                      viewBox="0 0 24 24"
                    >
                      <path
                        strokeLinecap="round"
                        strokeLinejoin="round"
                        strokeWidth="2"
                        d="M4 6h16M4 12h16M4 18h16"
                      />
                    </svg>
                  </button>
                  {/* Status chip family — terminal-mono, tabular nums.
                   *  Each chip is a discrete fact (status / stage / gate /
                   *  blocking) the analyst can scan left-to-right. */}
                  <span
                    className={
                      activeSession.done
                        ? "chip-mono chip-mono--good"
                        : "chip-mono chip-mono--accent"
                    }
                  >
                    <span
                      className={`inline-block w-1.5 h-1.5 rounded-full ${
                        activeSession.done ? "bg-emerald-600" : "bg-ember-500 animate-ember-pulse"
                      }`}
                      aria-hidden
                    />
                    {activeSession.done ? "FILED" : "LIVE"}
                  </span>
                  <StageGateChips envelope={activeEnvelope} />
                </div>
                <div className="flex gap-2">
                  {hasResultPanel && (
                    <button
                      onClick={() => setIsRightPanelCollapsed((prev) => !prev)}
                      className="p-2 hover:bg-paper-100 rounded-md transition-colors text-ink-400 hover:text-ember-600"
                      title={isRightPanelCollapsed ? "展开结果面板" : "折叠结果面板"}
                      aria-label={isRightPanelCollapsed ? "展开结果面板" : "折叠结果面板"}
                      aria-expanded={!isRightPanelCollapsed}
                    >
                      <svg
                        aria-hidden="true"
                        className={`w-4 h-4 transition-transform duration-200 ${isRightPanelCollapsed ? "rotate-180" : ""}`}
                        fill="none"
                        stroke="currentColor"
                        viewBox="0 0 24 24"
                      >
                        <path
                          strokeLinecap="round"
                          strokeLinejoin="round"
                          strokeWidth="2"
                          d="M13 5l7 7-7 7M5 5l7 7-7 7"
                        />
                      </svg>
                    </button>
                  )}
                </div>
              </header>

              <div className="flex-1 overflow-y-auto px-6 py-8 flex flex-col gap-6 bg-paper-50/40">
                {activeSession.messages.length === 0 && (
                  <div className="mx-auto max-w-md text-center space-y-3 mt-12 animate-rise-in">
                    <span className="chip-mono chip-mono--ghost inline-flex">
                      <span className="ember-dot animate-ember-pulse" aria-hidden />
                      AWAITING TOPIC
                    </span>
                    <p className="text-sm text-ink-500 leading-relaxed">
                      输入研究主题后，平台将按 <span className="mono text-ink-700">Stage</span> /{" "}
                      <span className="mono text-ink-700">Gate</span> 逐阶段推进，并产出可交付报告。
                    </p>
                  </div>
                )}
                {activeSession.messages.map((message: ProbeMessage, index: number) => (
                  <MessageBubble key={index} message={message} />
                ))}
                {streamState && streamState.sessionId === activeSession.id && (
                  <InFlightBubble
                    streamState={streamState}
                    isLoading={isLoading}
                    elapsedMs={elapsedMs}
                    placeholderTick={placeholderTick}
                    currentTurnStartedAt={activeSession.currentTurnStartedAt ?? null}
                    thinkingDisplayText={thinking.displayText}
                    onToggleThinking={thinking.toggleExpanded}
                  />
                )}
                {activeSession.currentTurnStartedAt != null && !streamState && (
                  // Per-session signal — global ``isLoading`` would leak the
                  // bubble into other sessions during a cross-session switch.
                  // ``currentTurnStartedAt`` is persisted on the session row
                  // and cleared by every ``stopLoadingUi`` path.
                  <div className="flex justify-start animate-rise-in">
                    <div className="bg-paper-50 p-4 rounded-2xl rounded-tl-sm border border-ink-100 shadow-paper text-xs text-ink-500 inline-flex items-center gap-2.5">
                      <span className="ember-dot animate-ember-pulse" aria-hidden />
                      <span>Datavibe 工作流执行中…</span>
                      <span className="mono text-ink-300 tabular-nums">
                        {(elapsedMs / 1000).toFixed(1)}s
                      </span>
                    </div>
                  </div>
                )}
                {activeSession.replyMissingAt != null && activeSession.replyRecoveryFailed && (
                  // Silent re-fetch couldn't recover the dropped reply — give
                  // the user a manual escape hatch. "重试加载" re-runs the
                  // non-destructive refetch; "刷新页面" is the hard fallback.
                  <div className="flex justify-start animate-rise-in">
                    <div className="bg-paper-50 max-w-[520px] p-4 rounded-2xl rounded-tl-sm border border-ember-500/30 shadow-paper">
                      <div className="flex items-center gap-2 text-sm text-ink-700">
                        <span className="text-ember-600" aria-hidden>
                          ⚠
                        </span>
                        <span>这条回复似乎没能加载出来</span>
                      </div>
                      <p className="mt-1 text-xs text-ink-400 leading-relaxed">
                        回复已在服务器生成，但传输中断未能显示。可重试加载，或刷新页面恢复。
                      </p>
                      <div className="mt-3 flex items-center gap-2">
                        <button
                          onClick={() => void recoverMissingReply(activeSession.id)}
                          className="px-3 py-1.5 rounded-lg bg-ember-500 text-white text-xs font-medium hover:bg-ember-600 transition-colors"
                        >
                          重试加载
                        </button>
                        <button
                          onClick={() => window.location.reload()}
                          className="px-3 py-1.5 rounded-lg border border-ink-200 text-ink-600 text-xs font-medium hover:bg-paper-100 transition-colors"
                        >
                          刷新页面
                        </button>
                      </div>
                    </div>
                  </div>
                )}
                <div ref={chatEndRef} />
              </div>

              <div className="p-6 border-t border-neutral-100 bg-white">
                {(() => {
                  const baseUiMode = resolveUIMode(
                    activeEnvelope?.userActionRequired ?? null,
                    activeEnvelope?.blockingReason ?? null,
                  );
                  // Mid-turn refresh recovery + post-click race: treat an
                  // in-flight turn as loading so the action strip
                  // disappears until the producer emits its next state.
                  // ``isLoading`` alone misses the auto-attach SSE path
                  // (refresh-mid-turn) which doesn't go through
                  // ``setIsLoading(true)``. ``lastIsUser`` covers the
                  // mount-after-refresh race where session_state still
                  // reports the prior gate because the next SDK turn
                  // hasn't emitted its first ``[STATE: ...]`` marker;
                  // without it, gate buttons flash for 1-2s on reload
                  // during a Stage N→N+1 transition.
                  //
                  // The ``lastDoneAt`` rider on the ``lastIsUser`` guard
                  // closes the empty-prose terminal hole: when the
                  // current turn ended cleanly (terminal state event
                  // received, ``done`` event fired) but the model's
                  // final_text was empty (mostly-marker turn), the
                  // backend never broadcasts ``message``, so
                  // ``lastIsUser`` stays true even though the current
                  // turn is over. Comparing the per-session ``lastDoneAt``
                  // against the latest user message's timestamp tells
                  // us whether the most recent done belongs to the
                  // current turn — if yes, trust ``sessionState`` and
                  // render the gate UI. See ``ChatSession.lastDoneAt``.
                  const lastIsUser = activeSession.messages.at(-1)?.role === "user";
                  const lastUserMessageAt = activeSession.messages.at(-1)?.timestamp ?? 0;
                  const currentTurnFinished =
                    activeSession.lastDoneAt != null &&
                    activeSession.lastDoneAt > lastUserMessageAt;
                  const turnInFlight =
                    isLoading ||
                    activeSession.currentTurnStartedAt != null ||
                    (lastIsUser && !activeSession.done && !currentTurnFinished);
                  // Stage 4+ chunked-output stall — see ``isStalledMidFlow``
                  // docstring for the full predicate.
                  const stalled = isStalledMidFlow({
                    done: activeSession.done,
                    isLoading: turnInFlight,
                    messageCount: activeSession.messages.length,
                    userActionRequired: activeSession.sessionState?.user_action_required,
                    isFinal: activeSession.sessionState?.is_final,
                    baseUiMode,
                  });
                  // Mid-turn: suppress the action strip entirely. The
                  // streaming bubble is rendered separately so the user
                  // still sees the model thinking — we just don't put
                  // stale gate buttons next to it.
                  const uiMode = turnInFlight ? "none" : stalled ? "continue_nudge" : baseUiMode;
                  return (
                    <UIPanel
                      key={activeSession.id}
                      uiMode={uiMode}
                      gateLabel={activeEnvelope?.gateLabel ?? null}
                      stageLabel={activeEnvelope?.stageLabel ?? null}
                      blockingReason={activeEnvelope?.blockingReason ?? null}
                      disabled={turnInFlight}
                      onConfirm={() => sendMessage("确认，继续")}
                      // Defensive: when the SPA can't recognise the
                      // pending question (no marker), the nudge button
                      // just focuses the input so the user can type
                      // their own answer — do NOT silently send a
                      // literal "继续" that won't satisfy whatever the
                      // model actually asked.
                      onContinue={() => {
                        document.querySelector<HTMLTextAreaElement>("textarea")?.focus();
                      }}
                      onRevise={() => {
                        const prefix = "请提供修订意见：";
                        setInput(prefix);
                        const ta = document.querySelector<HTMLTextAreaElement>("textarea");
                        ta?.focus();
                        // setSelectionRange after focus — browsers otherwise
                        // park the cursor at position 0 on a programmatic
                        // setInput, so users start typing in front of the
                        // prefix.
                        ta?.setSelectionRange(prefix.length, prefix.length);
                      }}
                      onRetry={() => sendMessage("重试")}
                    />
                  );
                })()}
                {/* Workflow-completion gate: backend reached ``is_final`` but
                 * the user hasn't acknowledged. Rendered above the textarea so
                 * the closing action lives in the chat flow (matches the
                 * existing UIPanel confirm-mode placement) rather than being
                 * stranded on the result panel. Disabled while a follow-up
                 * turn is mid-stream so the user can't double-fire confirm
                 * during an in-flight response. */}
                {activeSession.done &&
                  activeSession.sessionState?.is_final &&
                  !activeSession.userConfirmedDone && (
                    <div className="mb-3 text-xs bg-ember-50 border border-ember-200 rounded-lg px-3 py-2">
                      <div className="font-bold text-ember-800 mb-1">工作流已完成</div>
                      <div className="text-ember-700 mb-2">
                        最终结果已在右侧。可继续追问，或点击下方按钮归档本会话。
                      </div>
                      <button
                        onClick={async () => {
                          try {
                            await datavibeApi.confirmDone(activeSession.id);
                            handleConfirmDone(activeSession.id);
                          } catch (err) {
                            logger.error("App", "confirmDone failed", { error: String(err) });
                          }
                        }}
                        disabled={isLoading || activeSession.currentTurnStartedAt != null}
                        className="px-4 py-2 bg-ember-600 hover:bg-ember-500 disabled:bg-neutral-300 disabled:cursor-not-allowed disabled:hover:bg-neutral-300 text-white rounded-md text-xs font-bold transition-all shadow"
                      >
                        确认完成
                      </button>
                    </div>
                  )}
                <div className="relative group">
                  {/* Disabled gate covers both "user just clicked send"
                   * (isLoading) and "a producer is mid-turn but THIS tab
                   * didn't initiate it" (currentTurnStartedAt != null,
                   * after a page refresh during an in-flight turn). The
                   * second predicate is what stops the chaos sequence
                   * `refresh-mid-turn → send` from killing the original
                   * KB run via datavibe-backend's "cancel prior streamer
                   * on new send" path AND surfacing the resulting
                   * upstream 409 silently. */}
                  <textarea
                    value={input}
                    onChange={(e) => setInput(e.target.value)}
                    onKeyDown={(e) => {
                      if (
                        e.key === "Enter" &&
                        !e.shiftKey &&
                        // Don't send while an IME is mid-composition: the Enter
                        // that confirms a 候选词/pinyin must commit text to the
                        // box, not fire sendMessage. ``isComposing`` is true on
                        // the keydown that ends composition.
                        !e.nativeEvent.isComposing &&
                        // Allow follow-up Enter sends while ``done`` is true
                        // but the user hasn't ``确认完成`` yet — matches the
                        // disabled / placeholder logic below.
                        !(activeSession.done && activeSession.userConfirmedDone === true) &&
                        !isLoading &&
                        activeSession.currentTurnStartedAt == null
                      ) {
                        e.preventDefault();
                        void sendMessage();
                      }
                    }}
                    disabled={
                      // Lock only once the user has explicitly clicked "确认完成";
                      // ``done=true`` alone (workflow reached is_final) keeps the
                      // input usable so the user can still ask follow-ups, matching
                      // the ``isResultFocused`` design comment above.
                      (activeSession.done && activeSession.userConfirmedDone === true) ||
                      isLoading ||
                      activeSession.currentTurnStartedAt != null
                    }
                    placeholder={(() => {
                      if (activeSession.done && activeSession.userConfirmedDone === true) {
                        return "该会话已完成，可在右侧查看最终结果。";
                      }
                      if (activeSession.done) {
                        return '工作流已完成 — 可继续追问，或点击上方"确认完成"归档本会话。';
                      }
                      if (isLoading || activeSession.currentTurnStartedAt != null) {
                        return "等待当前回复完成…";
                      }
                      if (activeSession.messages.length === 0) {
                        return "输入研究主题——研究对象、决策目的、时间窗口或想验证的问题…";
                      }
                      return '继续补充背景；遇到确认节点时回复"确认 / 修改意见 / 继续"…';
                    })()}
                    aria-label="对话输入框"
                    className={`w-full bg-paper-50 border border-ink-100 rounded-xl p-4 pr-32 pb-10 focus:outline-none focus:border-ember-500/50 focus:bg-white min-h-[88px] text-sm leading-relaxed resize-none transition-all duration-200 text-ink-900 placeholder:text-ink-300 ${(activeSession.done && activeSession.userConfirmedDone === true) || isLoading || activeSession.currentTurnStartedAt != null ? "opacity-60 cursor-not-allowed" : ""}`}
                    style={{ letterSpacing: "-0.005em" }}
                  />
                  {/* Hotkey hint — terminal mono, lower-left of the
                   *  composer. Mirrors the LandingScreen affordance so
                   *  power users build muscle memory across screens. */}
                  <div className="absolute left-4 bottom-3 chip-mono chip-mono--ghost pointer-events-none select-none">
                    <kbd className="font-mono">↵</kbd>
                    <span>发送</span>
                    <span className="text-ink-200 mx-0.5">·</span>
                    <kbd className="font-mono">⇧ ↵</kbd>
                    <span>换行</span>
                  </div>
                  {/* Credit-quota badge — bottom-center of the composer.
                   *  Mirrors the K2.6-style "已使用 X% 额度 去升级" affordance
                   *  but adapted to ember tokens. Hidden until auth
                   *  resolves to avoid a 0% flash on first paint.
                   *  Also hidden when the backend doesn't ship
                   *  ``credit_used_percentage`` (older deployments) — better
                   *  to suppress the badge than crash on undefined.toFixed. */}
                  {currentUser && (
                    <div className="absolute left-1/2 -translate-x-1/2 bottom-3">
                      <CreditBadge percentage={currentUser.credit_used_percentage} />
                    </div>
                  )}
                  <div className="absolute bottom-3 right-3">
                    {(() => {
                      // While the turn is in flight, the send button
                      // is useless (composer disabled, no input to
                      // submit anyway). Swap it for an interrupt
                      // button so the user has a way out instead of
                      // sitting in front of a greyed-out send.
                      //
                      // ``isInterrupting`` keeps the interrupt button
                      // visible after SSE closes — otherwise a fast
                      // server-side cancel races ahead of the fetch
                      // resolving and the button flips back to "发送"
                      // before the user sees any feedback.
                      const inFlight = isLoading || activeSession.currentTurnStartedAt != null;
                      const archived =
                        activeSession.done && activeSession.userConfirmedDone === true;
                      if ((inFlight || isInterrupting) && !archived) {
                        return (
                          <button
                            onClick={() => void interruptActive()}
                            disabled={isInterrupting}
                            aria-label="中断当前回复"
                            aria-busy={isInterrupting}
                            // ``disabled:bg-red-600`` keeps the colour
                            // saturated while disabled — the filament
                            // sweep + spinner do the "working" signal.
                            // A dimmed disabled style competed with the
                            // animation and read as "button died".
                            className={`group/btn inline-flex items-center gap-1.5 bg-red-600 hover:bg-red-500 disabled:bg-red-600 disabled:cursor-wait text-white text-xs font-medium pl-3 pr-3 py-2 rounded-lg shadow-ember transition-all duration-200 active:translate-y-px ${isInterrupting ? "filament-track" : ""}`}
                          >
                            {isInterrupting ? (
                              // Circular spinner — Tailwind's animate-spin
                              // rotates the whole SVG; the partial arc
                              // makes the rotation visible.
                              <svg aria-hidden viewBox="0 0 16 16" className="w-3 h-3 animate-spin">
                                <circle
                                  cx="8"
                                  cy="8"
                                  r="6"
                                  fill="none"
                                  stroke="currentColor"
                                  strokeOpacity="0.3"
                                  strokeWidth="2"
                                />
                                <path
                                  d="M14 8a6 6 0 0 0-6-6"
                                  fill="none"
                                  stroke="currentColor"
                                  strokeWidth="2"
                                  strokeLinecap="round"
                                />
                              </svg>
                            ) : (
                              // Stop glyph — solid square.
                              <svg aria-hidden viewBox="0 0 16 16" className="w-3 h-3 fill-current">
                                <rect x="3" y="3" width="10" height="10" rx="1.5" />
                              </svg>
                            )}
                            <span className="tracking-tight">
                              {isInterrupting ? "中断中…" : "中断"}
                            </span>
                          </button>
                        );
                      }
                      return (
                        <button
                          onClick={() => sendMessage()}
                          disabled={!input.trim() || archived}
                          className={`group/btn inline-flex items-center gap-1.5 bg-ember-600 hover:bg-ember-500 disabled:bg-ink-200 disabled:cursor-not-allowed text-white text-xs font-medium pl-3 pr-2.5 py-2 rounded-lg shadow-ember disabled:shadow-none transition-all duration-200 active:translate-y-px`}
                        >
                          <span className="tracking-tight">发送</span>
                          <span className="mono text-[9px] opacity-70 tracking-widest border border-white/30 rounded px-1 py-px">
                            ⌘↵
                          </span>
                        </button>
                      );
                    })()}
                  </div>
                </div>
                {activeSession.error && (
                  <div className="mt-3 text-xs text-red-600 bg-red-50 border border-red-100 rounded-lg px-3 py-2">
                    {activeSession.error}
                  </div>
                )}
              </div>
            </div>

            {hasResultPanel && !isRightPanelCollapsed && (
              <Suspense
                fallback={
                  <div className="flex-1 flex items-center justify-center text-xs text-neutral-400">
                    正在加载结果面板…
                  </div>
                }
              >
                <ResultPanel
                  activeSession={activeSession}
                  resources={orderedResources}
                  activeResource={activeResource}
                  activePreview={activePreview}
                  showCollapsePanelsButton={isSidebarCollapsed || isChatNarrow}
                  onSelectResource={setSelectedResourceId}
                  onCollapseOtherPanels={() => {
                    setIsSidebarCollapsedManual(false);
                    setIsChatCollapsedManual(false);
                  }}
                  onArchive={() => archiveSession(activeSession.id)}
                />
              </Suspense>
            )}
          </div>
        )}
      </main>
    </div>
  );
};

export default App;
