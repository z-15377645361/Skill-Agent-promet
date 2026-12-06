/**
 * Pure helpers extracted out of App.tsx (B6.2).
 *
 * Anything in here is referentially transparent — no React, no global state,
 * no I/O beyond ``window.localStorage`` (which is conditionally accessed so
 * the file is safe to import from a Node test runner).
 *
 * These were inlined in App.tsx for historical reasons; pulling them out
 * shrinks the God component and makes them unit-testable in isolation.
 */

import type { ProbeMessage, ChatSession } from "../types.ts";
import type { SessionStatusResponse } from "./datavibeApi.ts";
import {
  deriveBadgesFromSessionState,
  getLatestDatavibeEnvelope,
  parseDatavibeEnvelope,
} from "./datavibeFormat.ts";

// ---------------------------------------------------------------------------
// Storage keys (consumed by the boot-load path AND the logout flow)
// ---------------------------------------------------------------------------

export const SESSIONS_STORAGE_KEY = "datavibe:sessions";
export const ACTIVE_SESSION_STORAGE_KEY = "datavibe:active-session-id";
// Global (not per-session) preference for whether the right result panel is
// collapsed. Persisted so a refresh keeps the user's last open/closed choice
// instead of always re-popping the result panel.
export const RIGHT_PANEL_COLLAPSED_STORAGE_KEY = "datavibe:right-panel-collapsed";

// ---------------------------------------------------------------------------
// Session creation
// ---------------------------------------------------------------------------

export const buildSessionTitle = (text: string): string => {
  const trimmed = text.trim();
  return trimmed.slice(0, 30) + (trimmed.length > 30 ? "..." : "");
};

// ---------------------------------------------------------------------------
// localStorage cache (boot-time first paint only; backend is the source of truth)
//
// We persist only lightweight metadata — id / title / createdAt / done /
// sessionState / isArchived — NOT the message history, resources, or
// previews. Two reasons:
//
//   1. localStorage caps at 5 MB per origin. A handful of long sessions
//      with several markdown summaries and fetched resource previews
//      blew past that quickly under the previous "persist the whole
//      ChatSession" approach, raising QuotaExceededError mid-stream.
//   2. We don't actually NEED the messages cached. The backend is the
//      source of truth and ``GET /api/sessions/{id}`` returns the full
//      transcript on demand — useSessionsStore lazy-fetches when a
//      session becomes active. The boot listSessions() already excludes
//      messages by design (N+1 fix) for the same reason.
// ---------------------------------------------------------------------------

interface PersistedSession {
  id: string;
  title: string;
  createdAt: number;
  done: boolean;
  sessionState: ChatSession["sessionState"];
  isArchived?: boolean;
}

/**
 * Storage envelope: tags the cached metadata with the user_id it
 * belongs to. The boot reconcile (see ``useSessionsStore``) compares
 * ``ownerId`` against the just-resolved ``/sso/auth/me`` user_id; on
 * mismatch it nukes the cache before showing anything to the new user.
 *
 * Why this matters: the previous shape was a bare array, with no way
 * to tell whose sessions it held. On a shared browser (kiosk, dev
 * laptop, etc.) when user A logged out and user B logged in, B's first
 * paint would show A's session titles/stage badges in the sidebar
 * until the backend's listSessions() resolved — a privacy leak even
 * though the messages themselves are no longer cached. The envelope's
 * ownerId tag closes that window.
 */
interface PersistedEnvelope {
  ownerId: number;
  sessions: PersistedSession[];
}

export const toPersistedSession = (s: ChatSession): PersistedSession => ({
  id: s.id,
  title: s.title,
  createdAt: s.createdAt,
  done: s.done,
  sessionState: s.sessionState,
  isArchived: s.isArchived,
});

const fromPersistedSession = (p: PersistedSession): ChatSession => ({
  id: p.id,
  title: p.title,
  createdAt: p.createdAt,
  done: p.done,
  sessionState: p.sessionState,
  isArchived: p.isArchived,
  messages: [],
  error: null,
  resources: [],
  resourcePreviews: {},
  currentTurnStartedAt: null,
  lastDoneAt: null,
  replyMissingAt: null,
});

const parseEnvelope = (raw: string): PersistedEnvelope | null => {
  try {
    const parsed: unknown = JSON.parse(raw);
    if (
      parsed &&
      typeof parsed === "object" &&
      !Array.isArray(parsed) &&
      typeof (parsed as Record<string, unknown>).ownerId === "number" &&
      Array.isArray((parsed as Record<string, unknown>).sessions)
    ) {
      return parsed as PersistedEnvelope;
    }
    return null;
  } catch {
    return null;
  }
};

/** Hydrate the cached sessions for first paint.
 *
 * Returns whatever's in localStorage regardless of ownerId — the boot
 * reconcile in ``useSessionsStore`` is responsible for the cross-user
 * cleanup once it knows the current user's id. We could refuse to
 * return anything here without the caller passing an ownerId, but that
 * would defeat the purpose of the synchronous first paint.
 */
export const loadStoredSessions = (): ChatSession[] => {
  if (typeof window === "undefined") return [];
  try {
    const raw = window.localStorage.getItem(SESSIONS_STORAGE_KEY);
    if (!raw) return [];
    const envelope = parseEnvelope(raw);
    if (envelope) {
      return envelope.sessions.map(fromPersistedSession);
    }
    // Tolerate the legacy bare-array shape from before ownerId tagging
    // existed. ``useSessionsStore`` will treat any cache without an
    // ownerId as orphaned (see ``loadStoredOwnerId`` returning null) and
    // clear it on first reconcile.
    const parsed: unknown = JSON.parse(raw);
    if (Array.isArray(parsed)) {
      return parsed.map((p) => fromPersistedSession(p as PersistedSession));
    }
    return [];
  } catch {
    return [];
  }
};

/** ``ownerId`` of the currently cached session list, or ``null`` if the
 * cache predates ownerId tagging (legacy array shape) or doesn't exist.
 *
 * The boot reconcile uses this to decide whether to keep or wipe the
 * pre-paint cache: ``null`` AND a non-empty cache means "we don't know
 * whose this is, treat as untrusted". */
export const loadStoredOwnerId = (): number | null => {
  if (typeof window === "undefined") return null;
  try {
    const raw = window.localStorage.getItem(SESSIONS_STORAGE_KEY);
    if (!raw) return null;
    const envelope = parseEnvelope(raw);
    return envelope ? envelope.ownerId : null;
  } catch {
    return null;
  }
};

export const persistSessions = (ownerId: number, sessions: ChatSession[]): void => {
  if (typeof window === "undefined") return;
  const envelope: PersistedEnvelope = {
    ownerId,
    sessions: sessions.map(toPersistedSession),
  };
  window.localStorage.setItem(SESSIONS_STORAGE_KEY, JSON.stringify(envelope));
};

export const clearStoredSessions = (): void => {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.removeItem(SESSIONS_STORAGE_KEY);
    window.localStorage.removeItem(ACTIVE_SESSION_STORAGE_KEY);
  } catch {
    // localStorage might be disabled — best-effort.
  }
};

export const loadStoredActiveSessionId = (): string | null => {
  if (typeof window === "undefined") return null;
  try {
    return window.localStorage.getItem(ACTIVE_SESSION_STORAGE_KEY);
  } catch {
    return null;
  }
};

// Default ``false`` (panel open) preserves the pre-persistence behavior for
// first-time users; only an explicit collapse is remembered across refreshes.
export const loadStoredRightPanelCollapsed = (): boolean => {
  if (typeof window === "undefined") return false;
  try {
    return window.localStorage.getItem(RIGHT_PANEL_COLLAPSED_STORAGE_KEY) === "1";
  } catch {
    return false;
  }
};

export const persistRightPanelCollapsed = (collapsed: boolean): void => {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(RIGHT_PANEL_COLLAPSED_STORAGE_KEY, collapsed ? "1" : "0");
  } catch {
    // localStorage might be disabled — best-effort.
  }
};

// ---------------------------------------------------------------------------
// Backend → frontend session projection
// ---------------------------------------------------------------------------

/**
 * Project a backend session listing into the frontend's ChatSession shape.
 *
 * Backend is the source of truth for: id (== backendSessionId), title,
 * topic, projectName, skillName, createdAt, done, sessionState, run_id,
 * resources, messages.
 *
 * Local-only fields (resourcePreviews / currentTurnStartedAt / error /
 * replyMissingAt / replyRecoveryFailed) are preserved from the prior
 * client-side state when available, so an in-flight stream's transient UI
 * doesn't reset when the boot list refresh fires. The reply-recovery pair
 * is additionally auto-cleared whenever the freshest transcript ends in an
 * assistant reply — any refresh that observes the reply closes the gap.
 *
 * Critical invariant: ChatSession.id === SessionStatusResponse.session_id ===
 * ChatSession.backendSessionId. Placeholder/local IDs created in
 * createSessionRecord are short-lived and replaced after createSession
 * resolves; this mapper never preserves a placeholder ID over the backend's
 * real one.
 */
export const mapBackendToChatSession = (
  b: SessionStatusResponse,
  prev: ChatSession | undefined,
): ChatSession => {
  const createdAtMs = Date.parse(b.created_at) || prev?.createdAt || Date.now();
  const effectiveMessages = b.messages ?? prev?.messages ?? [];
  const replyPresent = effectiveMessages[effectiveMessages.length - 1]?.role === "assistant";
  return {
    id: b.session_id,
    title: b.title,
    messages: (b.messages ?? prev?.messages ?? []).map((m) => ({
      id: m.id,
      role: m.role,
      content: m.content,
      timestamp:
        typeof m.timestamp === "string"
          ? Date.parse(m.timestamp) || Date.now()
          : (m.timestamp as number),
    })),
    createdAt: createdAtMs,
    done: b.done,
    userConfirmedDone: b.user_confirmed_done,
    error: prev?.error ?? null,
    // Backend is now the source of truth for is_archived (migration v4).
    // Fall back to the local prev value when the backend field is
    // absent — that happens for the brief boot window before
    // listSessions resolves, or against a pre-v4 server in dev. The
    // prev value itself was hydrated from the previous backend
    // response, so it's still authoritative-derived data.
    isArchived: b.is_archived ?? prev?.isArchived,
    sessionState: b.session_state,
    resources: b.resources?.length ? b.resources : (prev?.resources ?? []),
    resourcePreviews: prev?.resourcePreviews ?? {},
    currentTurnStartedAt: prev?.currentTurnStartedAt ?? null,
    lastDoneAt: prev?.lastDoneAt ?? null,
    replyMissingAt: replyPresent ? null : (prev?.replyMissingAt ?? null),
    replyRecoveryFailed: replyPresent ? false : (prev?.replyRecoveryFailed ?? false),
  };
};

// ---------------------------------------------------------------------------
// Resource preview classification
// ---------------------------------------------------------------------------

export const PREVIEWABLE_TEXT_MEDIA_TYPES = new Set([
  "text/plain",
  "text/markdown",
  "application/json",
  "text/csv",
]);

export const isPreviewableResource = (mediaType: string): boolean =>
  mediaType === "text/html" || PREVIEWABLE_TEXT_MEDIA_TYPES.has(mediaType);

/**
 * Order resources for the result panel: declared `final` deliverables
 * first, everything else after, preserving the backend's capture order
 * within each group (Array.prototype.sort is stable). Returns a new
 * array — never mutates the input. Both the picker list and the
 * default-selected resource derive from this single ordering.
 */
export const sortResourcesForDisplay = <T extends { role: string }>(
  resources: readonly T[],
): T[] => {
  const rank = (role: string): number => (role === "final" ? 0 : 1);
  return [...resources].sort((a, b) => rank(a.role) - rank(b.role));
};

// ---------------------------------------------------------------------------
// Stage / gate badge resolution
// ---------------------------------------------------------------------------

export const resolveActiveBadges = (session: ChatSession | null) => {
  if (!session) return null;
  const fromState = deriveBadgesFromSessionState(session.sessionState);
  if (fromState.stageLabel || fromState.gateLabel || fromState.status) {
    return fromState;
  }
  return getLatestDatavibeEnvelope(session.messages);
};

export const resolveMessageBadges = (message: ProbeMessage) => {
  const fromState = deriveBadgesFromSessionState(message.sessionState ?? null);
  if (fromState.stageLabel || fromState.gateLabel || fromState.status) {
    return fromState;
  }
  return parseDatavibeEnvelope(message.content);
};

// ---------------------------------------------------------------------------
// Markdown helpers (used by the result panel TOC)
// ---------------------------------------------------------------------------

export interface HeadingItem {
  level: number;
  text: string;
  id: string;
}

export function extractHeadings(markdown: string): HeadingItem[] {
  const headings: HeadingItem[] = [];
  const lines = markdown.split("\n");
  for (const line of lines) {
    const match = line.match(/^(#{1,3})\s+(.+)$/);
    if (match) {
      // Groups 1 and 2 are guaranteed present when the regex matches.
      const level = match[1]!.length;
      const text = match[2]!.trim();
      const id = text
        .toLowerCase()
        .replace(/[^\w一-龥]+/g, "-")
        .replace(/^-|-$/g, "");
      headings.push({ level, text, id });
    }
  }
  return headings;
}

// ---------------------------------------------------------------------------
// User-action-required → UI mode mapping
// ---------------------------------------------------------------------------

export type UIMode = "none" | "input" | "confirm" | "revise" | "retry" | "continue_nudge";

export function resolveUIMode(
  userActionRequired: string | null,
  blockingReason: string | null,
): UIMode {
  if (blockingReason) return "retry";
  switch (userActionRequired) {
    case "confirm":
      return "confirm";
    // ``choose`` used to render an auto-parsed A/B/C button strip; the
    // parser too often disagreed with the model's actual question.
    // Dropped 2026-05-20. Backend can still signal ``choose`` semantically
    // — the user reads the question text and types their pick.
    case "choose":
      return "input";
    case "provide_info":
      return "input";
    case "revise":
      return "revise";
    default:
      return "none";
  }
}

/**
 * Stage 4+ chunked-output stall detector.
 *
 * The platform sometimes ends a turn with ``user_action_required = 'none'``
 * even though the workflow isn't finished — the LLM expects the user to
 * type "继续" before the next phase. ``resolveUIMode`` returns ``'none'``
 * for this case, so without an extra signal the chat input would just sit
 * there with no buttons or hint and the user thinks the system is broken.
 *
 * Returns ``true`` only when ALL of the following hold; the caller (App.tsx
 * UIPanel mode resolution) flips ``uiMode`` to ``'continue_nudge'`` and
 * renders a one-click 继续 button.
 *
 *   - session is not done (workflow still in progress)
 *   - no in-flight stream (turn has actually ended, not still typing)
 *   - mid-conversation (skip the empty landing screen)
 *   - sessionState.user_action_required is missing or 'none'
 *   - sessionState.is_final is not true (final_report turns aren't stalls)
 *   - the base UIMode mapping returned 'none' (don't override real gates)
 */
export function isStalledMidFlow(args: {
  done: boolean;
  isLoading: boolean;
  messageCount: number;
  userActionRequired: string | null | undefined;
  isFinal: boolean | null | undefined;
  baseUiMode: UIMode;
}): boolean {
  return (
    !args.done &&
    !args.isLoading &&
    args.messageCount > 0 &&
    (args.userActionRequired ?? "none") === "none" &&
    !args.isFinal &&
    args.baseUiMode === "none"
  );
}
