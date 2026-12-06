/**
 * datavibeApi.ts — datavibe-backend API client
 *
 * Endpoints:
 *   POST /api/sessions                    → create session
 *   GET  /api/sessions                   → list sessions
 *   GET  /api/sessions/{id}              → get session + messages
 *   POST /api/sessions/{id}/messages      → send message (returns immediately)
 *   GET  /api/sessions/{id}/stream        → SSE stream
 */

import { z } from "zod";

import { logger } from "./logger.ts";
import type { ResourceInfo } from "./agentSkillTypes.ts";
import {
  CreateSessionResponseSchema,
  CurrentUserSchema,
  SendMessageResponseSchema,
  SessionListResponseSchema,
  SessionResourcesSchema,
  SessionStatusResponseSchema,
  ShareLinkResponseSchema,
} from "./datavibeSchemas.ts";

export const DEFAULT_BASE_URL = "";
const MODULE = "DatavibeApi";

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

export interface SessionState {
  stage_id?: string | null;
  stage_label?: string | null;
  gate_id?: string | null;
  gate_label?: string | null;
  status?: string | null;
  user_action_required?: string | null;
  blocking_reason?: string | null;
  summary?: string | null;
  is_final?: boolean;
}

export interface ProbeMessage {
  id?: string;
  role: "user" | "assistant";
  content: string;
  timestamp: string;
}

export interface SessionStatusResponse {
  session_id: string;
  title: string;
  topic: string;
  /** ISO-8601 UTC timestamp from the backend. */
  created_at: string;
  /** ISO-8601 UTC timestamp from the backend. */
  updated_at: string;
  done: boolean;
  /** ``true`` once the user explicitly clicked "确认完成". Until then the
   * session stays open even if ``done=true`` — see also ``ChatSession``. */
  user_confirmed_done?: boolean;
  /** Library bin flag. ``true`` means the session is hidden from the
   * active sidebar list and shown under "Library" instead. Toggled via
   * ``PATCH /api/sessions/{id}``; pre-migration-v4 rows surface as
   * ``undefined`` (treated as ``false`` by the projector). */
  is_archived?: boolean;
  session_state: SessionState | null;
  /** Empty in list responses (per backend N+1 fix); populated on GET /api/sessions/{id}. */
  messages: ProbeMessage[];
  /** Empty in list responses; populated on GET /api/sessions/{id}. */
  resources: ResourceInfo[];
}

/** Cursor-paginated wrapper for ``GET /api/sessions``.
 *
 * ``next_cursor`` is the ISO-8601 ``updated_at`` of the last item when
 * the page is full (== requested limit), else ``null`` meaning "no
 * more rows". A page that's exactly full might still have more rows
 * — the client follows the cursor and stops only when ``next_cursor``
 * comes back ``null``.
 */
export interface SessionListResponse {
  sessions: SessionStatusResponse[];
  next_cursor: string | null;
}

// ---------------------------------------------------------------------------
// SSE event types
// ---------------------------------------------------------------------------

export type PhaseName = "thinking" | "tool_use" | "text" | "finalizing";

export type SSEEvent =
  | { event: "session_state"; data: SessionState }
  | { event: "message"; data: { id?: string; role: string; content: string } }
  // ``auto_continue=true`` means backend will spawn the next turn
  // immediately (mid-auto-stage). Frontend should keep the SSE
  // connection open + leave the in-flight loading UI in place so the
  // spawned turn's events stream into the same bubble. Default
  // ``false`` (omitted) means real end-of-turn; tear the in-flight UI
  // down and close the SSE.
  | {
      event: "done";
      // ``final_message_id``: id of the assistant message this turn persisted,
      // or absent when the turn produced none. The client compares it against
      // its transcript to detect a dropped ``message`` frame and self-heal.
      // ``terminal_reason``: platform's terminal classification (logged).
      data: {
        done: boolean;
        auto_continue?: boolean;
        terminal_reason?: string;
        final_message_id?: string;
      };
    }
  | { event: "waiting"; data: { user_action_required: string; session_state: SessionState } }
  | { event: "resources"; data: { resources: ResourceInfo[] } }
  | { event: "error"; data: { error: string; code?: string } }
  | { event: "ping"; data: unknown }
  // --- Streaming additions per STREAMING-CONTRACT.md (Backend → Frontend) ---
  | { event: "phase"; data: { phase: PhaseName; label?: string } }
  | { event: "heartbeat"; data: { elapsed_ms?: number; phase?: PhaseName; label?: string } }
  | { event: "text_delta"; data: { delta: string } }
  | { event: "tool_call"; data: { name: string; input_preview: string } }
  | { event: "tool_result"; data: { name: string; len: number; is_error: boolean } }
  // Whitelisted live status for known long-running tools (KB queries,
  // web fetches, skill loads). One ``tool_progress`` opens a row, one
  // ``tool_progress_done`` (paired by ``tool_use_id``) closes it. The
  // platform sanitizes ``label`` ≤80 chars before emit.
  | {
      event: "tool_progress";
      data: { kind: "kb_query" | "web_fetch"; tool_use_id: string; label: string };
    }
  | { event: "tool_progress_done"; data: { tool_use_id: string; ok: boolean } }
  // Backend emits this after each /chat round-trip with the user's
  // post-request credit usage. Pushed in real time so the input-area
  // "已使用 X% 额度" badge updates without a /sso/auth/me refetch.
  | { event: "credit_status"; data: { credit_used_percentage: number } }
  // Mid-turn refresh recovery — emitted at SSE-subscribe time when a
  // producer is still running for this session. ``elapsed_ms`` is the
  // delta between subscription instant and turn start, both measured
  // in the backend's wall clock so the SPA can anchor in browser-clock
  // space via ``Date.now() - elapsed_ms`` and tick the "已思考 Ns"
  // timer immune to browser/backend clock skew. ``accumulated_text``
  // carries everything already streamed pre-reconnect so the in-flight
  // bubble rebuilds without flicker.
  | { event: "turn_resume"; data: { elapsed_ms: number; accumulated_text: string } }
  // Connect-replay reconciliation — emitted at SSE-subscribe time when NO
  // producer is running for this session. ``done``/``waiting`` are
  // fire-and-forget and never replayed, so a client that slept through the
  // turn's terminal frame (laptop lid closed mid-turn) wakes up with the
  // loading latch stuck: wall-clock timer in the tens of thousands of
  // seconds, confirm buttons disabled, stall watchdog reconnect-looping
  // (geo 2026-06-11 incident; same code lineage). This frame tells the
  // dispatcher to release the latch. Mutually exclusive with
  // ``turn_resume`` on any given connect.
  | { event: "turn_idle"; data: Record<string, never> }
  // Forward-compat escape hatch: unknown event names from the backend are
  // surfaced as-is so callers can opt into new server-side events without a
  // client release. ``data`` is left ``unknown`` because the schema is, by
  // definition, not yet known here.
  | { event: string; data: unknown };

// Sidecar (`/api/sessions/{id}/thinking`) only emits these:
export type ThinkingSSEEvent =
  | { event: "thinking_delta"; data: { delta: string } }
  | { event: "thinking_full"; data: { text: string } }
  | { event: "done"; data: Record<string, unknown> }
  | { event: "error"; data: { error: string; code?: string } };

// All event names we actively register listeners for on the main stream.
// `EventSource` only fires named handlers we explicitly bind, so any new
// server-side event name must be appended here (or registered ad-hoc by a
// caller) for the typewriter / tool / phase plumbing to receive it.
const MAIN_STREAM_EVENT_NAMES = [
  "session_state",
  "message",
  "done",
  "waiting",
  "resources",
  "error",
  "ping",
  "phase",
  "heartbeat",
  "text_delta",
  "tool_call",
  "tool_result",
  "tool_progress",
  "tool_progress_done",
  "turn_resume",
  "turn_idle",
  "credit_status",
] as const;

const THINKING_STREAM_EVENT_NAMES = ["thinking_delta", "thinking_full", "done", "error"] as const;

// ---------------------------------------------------------------------------
// Auth types
// ---------------------------------------------------------------------------

export interface CurrentUser {
  user_id: number;
  /** @deprecated Removed from /sso/auth/me response (no frontend consumer).
   * Still optional in the type so older deployments that ship it don't
   * fail TypeScript narrowing. Drop entirely once no live backend
   * returns it. */
  tenant_id?: number;
  scopes: string[];
  expires_in: number;
  /**
   * Used quota expressed as 0-100 (e.g. 90.25 = "已使用 90.25%").
   * Backend computes this from raw token usage against the configured
   * credit pool (CREDITS_PER_USER × TOKENS_PER_CREDIT); the frontend
   * never sees the underlying token figure. May change in real time —
   * see the ``credit_status`` SSE event.
   *
   * Optional because older backend deployments don't ship this field;
   * the credit badge is suppressed when the value is missing.
   */
  credit_used_percentage?: number;
  nickname: string;
  avatar: string | null;
  /**
   * Whether this account may use the functional API under the optional
   * account whitelist (backend ``ACCESS_WHITELIST_USER_IDS``). ``/sso/auth/me``
   * is NOT gated, so the SPA reads this to render <NoAccess> when logged in
   * but explicitly ``false`` — instead of letting the user hit a 403 on the
   * first functional call. Optional / treat missing as allowed: older
   * backends don't ship it, and an absent field means the feature is off.
   */
  has_access?: boolean;
}

// ---------------------------------------------------------------------------
// API client
// ---------------------------------------------------------------------------

/**
 * Sentinel error thrown when the backend returns 401. The default request
 * interceptor below converts this into a hard navigation to /sso/auth/login;
 * callers that want to handle unauth themselves (e.g. a future probe that
 * tolerates a logged-out boot) can catch it before that point.
 */
export class UnauthenticatedError extends Error {
  constructor() {
    super("unauthenticated");
    this.name = "UnauthenticatedError";
  }
}

/**
 * Backend returned 429 — caller is over the per-user rate limit on
 * ``POST /api/sessions/{id}/messages``. Carries the ``Retry-After``
 * window so the UI can render a "稍后重试" hint instead of a stack
 * trace. Importantly NOT a fatal class: the user just needs to wait;
 * nothing about their session is broken.
 */
export class RateLimitedError extends Error {
  // Constructor uses explicit field assignment instead of TS's parameter
  // property shorthand because Node's ``--experimental-strip-types`` mode
  // (the test runner) doesn't support that syntax — it can only strip
  // types, not transform code.
  readonly retryAfterSeconds: number;

  constructor(retryAfterSeconds: number, message: string) {
    super(message);
    this.name = "RateLimitedError";
    this.retryAfterSeconds = retryAfterSeconds;
  }
}

/**
 * Backend returned 402 (Payment Required) — the user has exhausted their
 * credit quota and can't send messages or create sessions until it's
 * topped up by an admin. Distinct error class so the UI can render a
 * "credit 余额不足 / 去升级" affordance instead of the generic error toast.
 */
export class CreditExhaustedError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "CreditExhaustedError";
  }
}

/**
 * Backend returned 503 — typically SSO introspection failed (transport
 * error or upstream 5xx; see backend's
 * ``auth._introspect_with_upstream_isolation``). Distinct from 401 on
 * purpose: a 401 means "you, specifically, are logged out — bounce to
 * SSO". A 503 means SSO itself is degraded, and stampeding every
 * concurrent session through ``/sso/auth/login`` would make the outage
 * worse. Callers should treat this as a transient retry-later signal.
 */
export class ServiceUnavailableError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "ServiceUnavailableError";
  }
}

/**
 * Backend returned 409 — a turn is already in-flight for this session.
 * The user is already watching the SSE stream; they just need to wait.
 * Surface as a toast and let the existing stream continue — do NOT
 * inject a fake error message into the transcript.
 */
export class ConflictError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "ConflictError";
  }
}

/**
 * 409 with structured detail `{code: 'stale_messages'}` — the user sent a
 * message while a reply they hadn't seen already existed (typically a dropped
 * SSE `message` event; a reload would surface it). Distinct from the
 * in-flight `ConflictError` (string detail): the recovery is to refetch the
 * session so the missed reply renders, restore the user's text to the input,
 * and let them decide whether to resend — NOT to wait.
 */
export class StaleMessagesError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "StaleMessagesError";
  }
}

/**
 * 410 with structured detail `{code: 'platform_session_expired'}` — the
 * platform TTL-evicted the session (default 24h idle) so it no longer exists
 * upstream and this conversation can't be continued. Distinct from other 410s
 * (e.g. an expired share link, which carries a string detail): we key on the
 * code. The recovery is to start a NEW conversation, so the UI surfaces a clear
 * message and keeps the user's text — it does not inject a fake assistant error
 * row, because the turn never failed; the session simply aged out.
 */
export class SessionExpiredError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "SessionExpiredError";
  }
}

/**
 * Backend can't be reached at all — `fetch()` rejected (DNS / network /
 * browser offline / CORS preflight) or nginx returned a gateway error
 * (502 / 504) because the upstream isn't responding.
 *
 * Distinct from 503 (`ServiceUnavailableError`): a 503 means the backend
 * IS reachable but reporting itself degraded; this error means we
 * couldn't even talk to it. The boot probe in `useAuth` buckets both
 * into the same friendly retry screen, but downstream code can still
 * differentiate when it matters (e.g. surfacing the 503's SSO-degraded
 * detail message vs a generic "服务不可用").
 */
export class BackendUnreachableError extends Error {
  readonly cause?: unknown;

  constructor(message: string, cause?: unknown) {
    super(message);
    this.name = "BackendUnreachableError";
    this.cause = cause;
  }
}

/**
 * A backend response was reachable and HTTP-OK but didn't match the schema we
 * expect for that endpoint — i.e. the wire contract drifted (renamed field,
 * changed type, a proxy injected an error page that still 200s). Thrown by
 * ``request`` after logging the Zod issues so contract breakage surfaces at
 * the network boundary instead of as an undefined-access crash deep in the UI.
 */
export class ResponseValidationError extends Error {
  readonly issues: z.ZodError["issues"];

  constructor(path: string, issues: z.ZodError["issues"]) {
    super(`后端响应格式异常 (${path})`);
    this.name = "ResponseValidationError";
    this.issues = issues;
  }
}

/** True once we've started a login redirect — prevents redirect loops if
 * multiple in-flight requests all 401 at once. */
let _redirecting = false;

/** Module-level singleton for in-flight refresh requests. Concurrent 401s
 * share one ``POST /sso/auth/refresh`` call instead of fanning out N parallel
 * refreshes (which would each consume a one-time-use refresh_token in the
 * worst case and possibly race the SSO rotation logic). Cleared in
 * ``finally`` once the first awaiter resolves so a later wave of 401s
 * (post-rotation grace, etc.) can trigger a fresh refresh. */
let _refreshInFlight: Promise<boolean> | null = null;

/** POST ``/sso/auth/refresh`` (uses the refresh-token cookie automatically).
 * Returns true on 204 (new access-token cookie written), false otherwise.
 *
 * Exposed at module level so both ``DatavibeApiService._fetchWithRefresh``
 * and the SSE reconnect path in ``openTypedEventSource`` can share the
 * same in-flight singleton — avoids 1 fetch refresh + 1 SSE refresh
 * racing each other.
 */
async function trySilentRefresh(baseUrl: string): Promise<boolean> {
  if (_refreshInFlight) return _refreshInFlight;
  _refreshInFlight = (async () => {
    try {
      const r = await fetch(`${baseUrl}/sso/auth/refresh`, {
        method: "POST",
        credentials: "include",
      });
      // SDK returns 204 on success (cookie-mode); 401 means refresh-token
      // also expired (>30d inactive). Anything else is upstream weirdness
      // — treat as failure so caller falls through to login redirect.
      return r.status === 204;
    } catch {
      // Network failure on refresh — fall through to login. Don't try
      // to be clever about retrying; the user's about to get bounced
      // anyway.
      return false;
    }
  })();
  try {
    return await _refreshInFlight;
  } finally {
    _refreshInFlight = null;
  }
}

class DatavibeApiService {
  private baseUrl: string;

  constructor(baseUrl: string) {
    this.baseUrl = baseUrl.replace(/\/$/, "");
  }

  /** Absolute URL of the backend `/sso/auth/login` redirect target, with the
   * caller's current page captured in `?next` so SSO bounces them back
   * to where they were instead of always landing on the SPA root. */
  loginUrl(next?: string): string {
    const target = next ?? (typeof window !== "undefined" ? window.location.href : "/");
    return `${this.baseUrl}/sso/auth/login?next=${encodeURIComponent(target)}`;
  }

  /** Trigger a top-level navigation to the SSO login flow. Idempotent —
   * concurrent 401s won't cause multiple redirects. */
  redirectToLogin(): void {
    if (typeof window === "undefined" || _redirecting) return;
    _redirecting = true;
    window.location.href = this.loginUrl();
  }

  /** Public hook so the SSE handler can drive silent refresh on its
   * first transport_error — see ``openTypedEventSource`` for the call
   * site. Cookie expiry on a long-running stream surfaces as an opaque
   * EventSource ``onerror`` (no status code reachable); trying refresh
   * first turns "every ~1h connection lost" into seamless reconnect. */
  trySilentRefresh(): Promise<boolean> {
    return trySilentRefresh(this.baseUrl);
  }

  /** fetch() wrapper that silently renews the access-token cookie on 401.
   *
   * Flow:
   *   1. fetch(input, init)
   *   2. If status !== 401 → return as-is
   *   3. If status === 401 → POST /sso/auth/refresh (singleton)
   *      a. Refresh OK → retry the original fetch once
   *      b. Refresh fails OR retry still 401 → redirectToLogin + throw
   *
   * Network errors propagate raw — caller decides whether to wrap them
   * as BackendUnreachableError or surface them directly (resource preview
   * / deleteSession keep the raw-throw behaviour they had before).
   */
  private async _fetchWithRefresh(input: RequestInfo, init: RequestInit): Promise<Response> {
    let response = await fetch(input, init);
    if (response.status !== 401) return response;
    // We're already mid-redirect from an earlier 401 — don't bother
    // refreshing, the page is about to unload anyway.
    if (_redirecting) throw new UnauthenticatedError();

    if (await trySilentRefresh(this.baseUrl)) {
      response = await fetch(input, init);
      if (response.status !== 401) return response;
      // Refresh wrote a cookie but the retry still 401s. Either SSO
      // returned a token that the backend immediately rejected (rare —
      // means SSO rotation + introspect cache disagree) or the endpoint
      // requires authorisation the user just doesn't have. Either way:
      // bounce to login as final fallback.
    }

    this.redirectToLogin();
    throw new UnauthenticatedError();
  }

  private async request<T>(path: string, init?: RequestInit, schema?: z.ZodType<T>): Promise<T> {
    const url = `${this.baseUrl}${path}`;
    const finalInit: RequestInit = {
      ...init,
      // Required for cross-origin cookie auth: without `include`, the
      // browser drops the SSO session cookie and every call gets 401.
      credentials: "include",
      headers: {
        "Content-Type": "application/json",
        ...(init?.headers || {}),
      },
    };

    let response: Response;
    try {
      response = await this._fetchWithRefresh(url, finalInit);
    } catch (err) {
      // UnauthenticatedError flowing out of _fetchWithRefresh has already
      // triggered redirectToLogin — let it propagate so callers (useAuth
      // / UI handlers) can short-circuit gracefully.
      if (err instanceof UnauthenticatedError) throw err;
      // fetch() rejects on DNS failure, transport error, browser offline,
      // or CORS preflight failure. Surface as a single typed error so the
      // boot probe can render the friendly retry screen instead of letting
      // a raw TypeError bubble into the UI.
      throw new BackendUnreachableError("无法连接到服务，请检查网络后重试", err);
    }

    // 502 (Bad Gateway) / 504 (Gateway Timeout): nginx is up but the
    // upstream backend isn't answering. User-visible symptom is identical
    // to the network-error case above, so bucket them together.
    if (response.status === 502 || response.status === 504) {
      const message = await this._readDetail(response, `服务暂时不可达 (HTTP ${response.status})`);
      throw new BackendUnreachableError(message);
    }

    if (response.status === 402) {
      // Credit quota exhausted — see backend ``is_user_over_quota``.
      // Surface via a dedicated error class so the UI shows "余额不足 /
      // 去升级" rather than a generic error toast. Also flip the local
      // ``credit_used_percentage`` to 100 so any pending UI lag clears.
      const message = await this._readDetail(response, "Credit 余额不足,请联系管理员升级额度");
      throw new CreditExhaustedError(message);
    }

    if (response.status === 429) {
      // Backend extracts `detail` like "Rate limit exceeded — retry in 23s";
      // we also pull Retry-After to feed the toast's auto-dismiss timer.
      // Default to 60 if the header is missing or malformed (matches the
      // limiter's window).
      const retryHeader = response.headers.get("Retry-After");
      const retrySeconds = (() => {
        const n = Number.parseInt(retryHeader ?? "", 10);
        return n > 0 ? n : 60;
      })();
      const message = await this._readDetail(response, `请求太频繁，请在 ${retrySeconds} 秒后再试`);
      throw new RateLimitedError(retrySeconds, message);
    }

    if (response.status === 503) {
      const message = await this._readDetail(response, "服务暂时不可用，请稍后重试");
      throw new ServiceUnavailableError(message);
    }

    // 409 Conflict — two flavours, distinguished by the detail shape:
    //   • structured `{code: 'stale_messages'}` → the client's view is stale
    //     (missed a reply); recover by refetching, not waiting.
    //   • string detail → a previous turn is still in-flight; the SSE stream
    //     is already open, the user just waits. NOT a fatal error.
    // The body can only be read once, so parse it here and branch.
    if (response.status === 409) {
      let detail: unknown = null;
      try {
        detail = ((await response.json()) as { detail?: unknown } | null)?.detail;
      } catch {
        // Non-JSON body — fall through to the generic in-flight conflict.
      }
      if (
        detail &&
        typeof detail === "object" &&
        (detail as { code?: string }).code === "stale_messages"
      ) {
        throw new StaleMessagesError(
          (detail as { message?: string }).message ?? "刚收到新回复，请确认后再发送",
        );
      }
      throw new ConflictError(
        typeof detail === "string" ? detail : "上一条消息还在处理中，请等待完成后再发送",
      );
    }

    // 410 Gone — structured `{code: 'platform_session_expired'}` means the
    // platform TTL-evicted the session; this conversation can't continue. Key
    // on the code so other 410s (e.g. an expired share link, string detail)
    // fall through to generic handling. Body reads once, so parse and branch
    // here rather than deferring to _readDetail below.
    if (response.status === 410) {
      let detail: unknown = null;
      try {
        detail = ((await response.json()) as { detail?: unknown } | null)?.detail;
      } catch {
        // Non-JSON body — fall through to the generic message.
      }
      if (
        detail &&
        typeof detail === "object" &&
        (detail as { code?: string }).code === "platform_session_expired"
      ) {
        throw new SessionExpiredError(
          (detail as { message?: string }).message ?? "此会话已过期，请新建会话重新开始。",
        );
      }
      throw new Error(typeof detail === "string" ? detail : "请求失败 (HTTP 410)");
    }

    if (!response.ok) {
      const message = await this._readDetail(response, `请求失败 (HTTP ${response.status})`);
      throw new Error(message);
    }

    const body: unknown = await response.json();
    if (!schema) return body as T;

    const result = schema.safeParse(body);
    if (!result.success) {
      // Log the structured Zod issues (not the raw body, which may carry
      // user content) so contract drift is debuggable from telemetry.
      logger.error(MODULE, "response validation failed", {
        path,
        issues: result.error.issues,
      });
      throw new ResponseValidationError(path, result.error.issues);
    }
    return result.data;
  }

  /** Pull the backend's ``detail`` field out of an error response, falling
   * back to a Chinese-language default when the body isn't readable JSON.
   * Centralised so 4xx/5xx branches don't repeat the try/catch. */
  private async _readDetail(response: Response, fallback: string): Promise<string> {
    try {
      const errorPayload = (await response.json()) as { detail?: unknown } | null;
      const detail = errorPayload?.detail;
      if (detail != null && detail !== "") {
        return typeof detail === "string" ? detail : JSON.stringify(detail);
      }
    } catch {
      // Body wasn't JSON or wasn't readable. Fall through to fallback.
    }
    return fallback;
  }

  /** Fetch the currently logged-in user. Throws UnauthenticatedError on
   * 401 (after triggering the login redirect). */
  async getCurrentUser(): Promise<CurrentUser> {
    return this.request("/sso/auth/me", undefined, CurrentUserSchema);
  }

  /**
   * Global cascade logout: revoke this token + ask SSO to fan out to every
   * other Colab-SSO-protected app the user is signed into, then clear local
   * cookies and wipe localStorage.
   *
   * Why /sso/auth/logout-all (not /sso/auth/logout): a single "退出" inside any one
   * app should sign the user out of every YS application — that's the
   * default expectation for SSO-backed products. The per-app /sso/auth/logout
   * endpoint still exists in the SDK but we deliberately don't expose it
   * in the UI.
   *
   * The localStorage wipe is the security-critical part: without it, the
   * NEXT user logging in on the same browser would briefly see the
   * previous user's session titles flashing in the sidebar (loaded from
   * cache before the boot listSessions() arrives). With cookie auth and
   * SSO, that's a privacy leak.
   */
  async logout(): Promise<void> {
    const url = `${this.baseUrl}/sso/auth/logout-all`;
    try {
      await fetch(url, { method: "POST", credentials: "include" });
    } finally {
      if (typeof window !== "undefined") {
        try {
          window.localStorage.removeItem("datavibe:sessions");
          window.localStorage.removeItem("datavibe:active-session-id");
        } catch {
          // localStorage might be disabled — best-effort.
        }
      }
    }
  }

  /**
   * Resolve a relative resource URL (returned by the backend in
   * `ResourceInfo.download_url`) into an absolute fetch target on this
   * datavibe-backend instance.
   */
  resourceUrl(downloadUrl: string): string {
    if (/^https?:\/\//.test(downloadUrl)) {
      // Defensive: legacy responses might still be absolute. Cross-origin
      // platform URLs would bypass auth, so treat them as a hard error.
      logger.warn(MODULE, "absolute download_url received — refusing to fetch", {
        downloadUrl,
      });
      throw new Error(
        "Refusing to fetch absolute download_url; backend must return relative paths",
      );
    }
    return `${this.baseUrl}${downloadUrl}`;
  }

  /**
   * Fetch a resource preview (text-style media) via the backend reverse
   * proxy. Silently renews the SSO cookie on 401; throws
   * UnauthenticatedError only when refresh also fails (and the redirect
   * has already been triggered).
   */
  async fetchResourcePreview(downloadUrl: string): Promise<string> {
    const url = this.resourceUrl(downloadUrl);
    const response = await this._fetchWithRefresh(url, { credentials: "include" });
    if (!response.ok) {
      throw new Error(`Resource fetch failed (${response.status})`);
    }
    return response.text();
  }

  /**
   * Create a new conversation session (does NOT start the run).
   *
   * Backend maps the request to platform (project, skill) coordinates
   * internally. The optional ``business`` field on the wire is reserved
   * for future multi-business support; not exposed here yet.
   */
  async createSession(topic: string): Promise<{ session_id: string; title: string }> {
    logger.info(MODULE, "createSession", { topic: topic.slice(0, 50) });
    return this.request(
      "/api/sessions",
      {
        method: "POST",
        body: JSON.stringify({ topic }),
      },
      CreateSessionResponseSchema,
    );
  }

  /** List sessions for the current user, newest first.
   *
   * Cursor-paginated: pass ``opts.cursor`` (the previous page's
   * ``next_cursor``) to fetch the next page. Default page size is the
   * backend's default (50); pass ``opts.limit`` to override (capped
   * server-side at 200, validated as 422 below 1).
   */
  async listSessions(opts?: {
    cursor?: string | null;
    limit?: number;
  }): Promise<SessionListResponse> {
    const params = new URLSearchParams();
    if (opts?.limit !== undefined) params.set("limit", String(opts.limit));
    if (opts?.cursor) params.set("before", opts.cursor);
    const path = params.toString() ? `/api/sessions?${params.toString()}` : "/api/sessions";
    return this.request(path, undefined, SessionListResponseSchema);
  }

  // Get a single session with messages
  async getSession(sessionId: string): Promise<SessionStatusResponse> {
    return this.request(`/api/sessions/${sessionId}`, undefined, SessionStatusResponseSchema);
  }

  // Lazy-fetch resources separately so opening a session doesn't block on
  // the platform's resources call. Backend split this off in C3.
  async getSessionResources(sessionId: string): Promise<{ resources: ResourceInfo[] }> {
    return this.request(`/api/sessions/${sessionId}/resources`, undefined, SessionResourcesSchema);
  }

  // Delete a session (cascades to messages + platform run cancel).
  // 204 on success; 404 if not found / cross-user.
  async deleteSession(sessionId: string): Promise<void> {
    const url = `${this.baseUrl}/api/sessions/${sessionId}`;
    const response = await this._fetchWithRefresh(url, {
      method: "DELETE",
      credentials: "include",
    });
    if (response.status === 404) {
      // Treat as success — frontend wanted it gone, backend says it's
      // already gone or never existed. Idempotent.
      return;
    }
    if (!response.ok) {
      throw new Error(`Delete failed (${response.status})`);
    }
  }

  /** Toggle the Library bin flag on a session.
   *
   * Was localStorage-only pre-2026-05-11; promoted to backend persistence
   * so cross-device + post-cache-clear archives don't silently disappear.
   * Backend rejects with 404 on cross-user access (same shape as GET).
   */
  async patchSession(
    sessionId: string,
    patch: { is_archived?: boolean },
  ): Promise<SessionStatusResponse> {
    logger.info(MODULE, "patchSession", { sessionId, patch });
    return this.request(
      `/api/sessions/${sessionId}`,
      {
        method: "PATCH",
        body: JSON.stringify(patch),
      },
      SessionStatusResponseSchema,
    );
  }

  /** Create a share link for a resource.
   *
   * Returns short URL with hash. Link expires in 3 days and is claimable
   * by the first logged-in visitor.
   */
  async createShareLink(
    uri: string,
  ): Promise<{ hash: string; short_url: string; original_uri: string; expires_at: string }> {
    logger.info(MODULE, "createShareLink", { uri });
    return this.request(
      "/api/share",
      {
        method: "POST",
        body: JSON.stringify({ uri }),
        credentials: "include",
      },
      ShareLinkResponseSchema,
    );
  }

  // Send a message — returns immediately, run happens async
  async sendMessage(
    sessionId: string,
    content: string,
    // Optimistic-concurrency token: the id of the last message the client has
    // rendered. The backend rejects (409 stale_messages) if it's no longer
    // the session tail — i.e. a reply landed that the client never showed.
    // Omit (null) to opt out, e.g. the very first message of a session.
    expectedLastMessageId?: string | null,
  ): Promise<{ session_id: string; status: string; message_id?: string }> {
    logger.info(MODULE, "sendMessage", { sessionId, content: content.slice(0, 50) });
    return this.request(
      `/api/sessions/${sessionId}/messages`,
      {
        method: "POST",
        body: JSON.stringify({
          content,
          expected_last_message_id: expectedLastMessageId ?? null,
        }),
      },
      SendMessageResponseSchema,
    );
  }

  /** Interrupt the in-flight turn on this session without closing it.
   *
   * Backend proxies to the platform's ``/interrupt`` endpoint — the SDK
   * cancels the current turn but the session stays alive so the user
   * can re-input. Idempotent: clicking stop on an idle session is a
   * no-op (backend + platform both return 204).
   *
   * The frontend's idle state derives from the SSE stream closing, not
   * from this fetch resolving — backend cancels the producer task
   * as part of the platform interrupt, which closes the stream and
   * triggers ``stopLoadingUi`` via the existing SSE handler.
   */
  async interruptSession(sessionId: string): Promise<void> {
    logger.info(MODULE, "interruptSession", { sessionId });
    const url = `${this.baseUrl}/api/sessions/${sessionId}/interrupt`;
    const response = await this._fetchWithRefresh(url, {
      method: "POST",
      credentials: "include",
    });
    if (!response.ok) {
      throw new Error(`Interrupt failed (${response.status})`);
    }
  }

  /** Mark a session as user-confirmed done.
   *
   * Called when the user clicks "确认完成" in the UI. Allows the user to
   * review results and explicitly close the session rather than having
   * ``is_final=True`` from the platform immediately lock the session.
   */
  async confirmDone(sessionId: string): Promise<void> {
    logger.info(MODULE, "confirmDone", { sessionId });
    // Endpoint returns 204 No Content, so bypass ``request()`` which
    // unconditionally calls ``response.json()`` and would throw on empty body.
    const url = `${this.baseUrl}/api/sessions/${sessionId}/confirm-done`;
    const response = await this._fetchWithRefresh(url, {
      method: "POST",
      credentials: "include",
    });
    if (!response.ok) {
      throw new Error(`Confirm done failed (${response.status})`);
    }
  }

  /**
   * Connect to SSE stream for a session.
   *
   * `onGiveUp` fires once when the reconnect loop exceeds
   * SSE_MAX_RECONNECT_ATTEMPTS — the stream is permanently dead and the
   * caller should surface a "connection lost" message to the user.
   *
   * Returns a cleanup function to disconnect.
   */
  connectSSE(
    sessionId: string,
    onEvent: (event: SSEEvent) => void,
    onError?: (error: Event) => void,
    onGiveUp?: () => void,
  ): () => void {
    const url = `${this.baseUrl}/api/sessions/${sessionId}/stream`;
    return openTypedEventSource<SSEEvent>(
      url,
      MAIN_STREAM_EVENT_NAMES,
      sessionId,
      onEvent,
      onError,
      onGiveUp,
      () => this.trySilentRefresh(),
    );
  }

  /**
   * Connect to the per-session "thinking" sidecar SSE stream.
   * Lazy-mounted: only call when the user expands the thinking pane.
   * Returns a cleanup function to close the EventSource.
   */
  streamThinking(
    sessionId: string,
    onEvent: (event: ThinkingSSEEvent) => void,
    onError?: (error: Event) => void,
  ): () => void {
    const url = `${this.baseUrl}/api/sessions/${sessionId}/thinking`;
    return openTypedEventSource<ThinkingSSEEvent>(
      url,
      THINKING_STREAM_EVENT_NAMES,
      sessionId,
      onEvent,
      onError,
      undefined,
      () => this.trySilentRefresh(),
    );
  }
}

// ---------------------------------------------------------------------------
// Internal: shared SSE wiring used by both /stream and /thinking
// ---------------------------------------------------------------------------

/**
 * Open an EventSource and route each named event into a typed dispatcher.
 *
 * Exported via the class methods above; kept module-private so the parsing /
 * empty-payload / non-object guards live in one place.
 */
/**
 * Open an EventSource and route each named event into a typed dispatcher.
 *
 * Native EventSource auto-reconnects every ~3s on disconnect with no
 * backoff cap — when the backend is down the browser hammers the URL
 * forever and the dev console fills with 502s. We override that behaviour:
 * close the underlying ES on every error and schedule our own reconnect
 * with exponential backoff (1s, 2s, 4s, 8s, 16s) capped at MAX_ATTEMPTS.
 * After the cap we stop trying and let the caller's onError observe the
 * giving-up state if it cares.
 *
 * Cleanup function returned by this helper is the SOURCE OF TRUTH for
 * "user wants this stream off"; callers that hold it must invoke it on
 * unmount, otherwise reconnect timers leak across React re-renders.
 *
 * Exported via the class methods above; kept module-private so the parsing /
 * empty-payload / non-object guards live in one place.
 */
const SSE_MAX_RECONNECT_ATTEMPTS = 5;
const SSE_BACKOFF_BASE_MS = 1000;
const SSE_BACKOFF_CAP_MS = 30_000;
// Hard ceiling on stall → reconnect cycles when the new connection never
// receives a real event. ``attempt`` resets on each successful ``onopen``,
// so it can't detect "TCP opens fine but no producer is publishing"
// (uvicorn worker killed mid-stream, run_id evicted, etc.). Without this
// secondary counter, the frontend reconnects forever and the user stares
// at "已运行 1100s" with no error UI. Reset to 0 on any progress event
// (anything besides ``error`` — heartbeat counts because heartbeat means
// the producer is alive).
const SSE_MAX_CONSECUTIVE_STALLS = 3;

// Known-benign ``code`` values that backend ships in ``event: error``
// SSE frames during normal operation. These map to ``logger.info``
// instead of WARN so the audit log isn't flooded with expected noise.
//
// - ``stream_disabled`` — sidecar (typically /thinking) is intentionally
//   absent because no in-flight turn is bound to it. Fires every turn
//   boundary when the SPA auto-attaches eagerly.
const _BENIGN_SSE_CLOSE_CODES = new Set(["stream_disabled"]);

function isBenignSseClose(msgData: unknown): boolean {
  if (typeof msgData !== "string" || !msgData) return false;
  try {
    const parsed: unknown = JSON.parse(msgData);
    if (parsed && typeof parsed === "object") {
      const code = (parsed as Record<string, unknown>).code;
      if (typeof code === "string") return _BENIGN_SSE_CLOSE_CODES.has(code);
    }
  } catch {
    // Body wasn't JSON; can't classify. Stay at WARN.
  }
  return false;
}

// Stall detection. The platform's ``_heartbeat_emitter`` ships an event
// every ``STREAM_HEARTBEAT_INTERVAL_MS`` (default 1000ms) during quiet
// stretches; if 15 seconds elapse with no event of any kind while the
// socket reads OPEN, the upstream producer is gone (killed worker /
// container restart / wedged proxy) even though the TCP socket is still
// up. EventSource native error handler won't fire in this case — the
// connection looks healthy from the kernel's perspective. We have to
// detect it ourselves and route through the same reconnect / give-up
// flow so the UI gets a chance to surface "connection lost / retry".
const SSE_STALL_THRESHOLD_MS = 15_000;
const SSE_STALL_CHECK_INTERVAL_MS = 5_000;

// Per-endpoint stall thresholds. The main /stream has a server-side
// heartbeat every ~1s during quiet stretches, so silence >15s reliably
// signals an upstream wedge. The /thinking sidecar is event-driven only
// — when the model is in a long tool call (web search 40-90s), no
// thinking_chunk emits and no heartbeats fill the gap, so silence is
// legitimately long. Using the same 15s threshold there caused a hot
// reconnect loop every ~20s during normal Stage 3 web research (2026-
// 05-12 finding). Bump thinking-specific threshold high enough to
// cover the slowest realistic tool latency.
function getStallThreshold(url: string): number {
  if (url.includes("/thinking")) return 180_000;
  return SSE_STALL_THRESHOLD_MS;
}

function openTypedEventSource<E extends { event: string; data: unknown }>(
  url: string,
  eventNames: readonly string[],
  sessionId: string,
  onEvent: (event: E) => void,
  onError?: (error: Event) => void,
  onGiveUp?: () => void,
  /** When set, the first transport failure of each connection-life cycle
   * triggers a silent ``POST /sso/auth/refresh`` before scheduling reconnect.
   * Returns true if the refresh wrote a new cookie (caller will then
   * reconnect immediately with attempt count reset); false if refresh
   * itself failed (caller falls through to normal exponential backoff).
   *
   * Why this exists: EventSource gives ``onerror`` an opaque ``Event``
   * with no HTTP status. When the access-token cookie expires on a
   * long-running stream, the underlying reconnect attempts silently
   * 401 until SSE_MAX_RECONNECT_ATTEMPTS and the user sees "connection
   * lost". Trying refresh on the first hiccup turns the ~1h token
   * expiry into a seamless one-frame stutter. */
  tryRefresh?: () => Promise<boolean>,
): () => void {
  logger.info(MODULE, "SSE connect", { sessionId, url });

  let cancelled = false;
  let attempt = 0;
  let es: EventSource | null = null;
  let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  let stallTimer: ReturnType<typeof setInterval> | null = null;
  let lastActivityAt = Date.now();
  // Stall watchdog only fires while a turn is in flight. Heartbeats,
  // turn_resume, and phase events imply an active producer; done /
  // waiting mark the producer parked until the next user reply. Without
  // this gate, every user-reading window >15s false-positives the stall
  // check, spamming reconnect/reopen cycles (28× reconnects per session
  // in the 2026-05-12 房地产 E2E baseline).
  let inflightTurn = false;
  // See SSE_MAX_CONSECUTIVE_STALLS docstring. Reset on real progress
  // events (anything ≠ ``error``).
  let consecutiveStallsWithoutProgress = 0;
  // Per-connection-lifecycle refresh attempt flag. Cleared whenever
  // a fresh ES successfully opens — so a stream that runs for hours
  // can survive multiple cookie rotations (each via one refresh).
  let refreshAttempted = false;

  const dispatch = (name: string, raw: unknown) => {
    // Update stall watchdog clock on EVERY raw event (including
    // heartbeat / ping) — these signal the producer is alive even when
    // they don't carry useful data.
    lastActivityAt = Date.now();
    if (name === "turn_resume" || name === "phase" || name === "heartbeat") {
      inflightTurn = true;
    } else if (name === "done" || name === "waiting" || name === "turn_idle") {
      inflightTurn = false;
    }
    // Any event other than an explicit ``error`` proves the producer is
    // alive — drop the stall counter back to 0. heartbeat counts here
    // because the platform emits one every ~1s during active turns, so
    // seeing it is the strongest signal that "the upstream is fine."
    if (name !== "error") {
      consecutiveStallsWithoutProgress = 0;
    }
    try {
      logger.debug(MODULE, "SSE raw event", {
        event: name,
        rawType: typeof raw,
        raw: String(raw).slice(0, 100),
      });
      const rawStr = typeof raw === "string" ? raw : JSON.stringify(raw);
      if (!rawStr || rawStr === "undefined" || rawStr === "null") {
        if (name !== "ping") {
          logger.warn(MODULE, "SSE skipping event with empty data", {
            event: name,
            rawType: typeof raw,
          });
        }
        return;
      }
      const data: unknown = JSON.parse(rawStr);
      if (data === null || typeof data !== "object" || Array.isArray(data)) {
        logger.warn(MODULE, "SSE skipping event with non-object data", { event: name, data });
        return;
      }
      onEvent({ event: name, data } as E);
    } catch (err) {
      logger.warn(MODULE, "SSE parse error", {
        event: name,
        err: err instanceof Error ? err.message : String(err),
      });
    }
  };

  // Shared teardown + reconnect path. Called from both ``es.onerror``
  // (kernel-detected disconnect) and the stall watchdog (silent socket
  // with no events for >SSE_STALL_THRESHOLD_MS).
  const handleFailure = async (reason: "transport_error" | "stall", err?: Event) => {
    if (cancelled) return;
    if (err) onError?.(err);
    // Tear down BEFORE the native auto-reconnect kicks in. We control
    // the reconnect cadence ourselves so a dead backend doesn't get
    // hammered every 3s forever.
    es?.close();
    es = null;
    attempt += 1;

    // First failure of this connection lifecycle: try silent
    // refresh-on-401 before falling into backoff. SSE swallows status
    // codes so we can't tell auth failure from network failure here;
    // attempting refresh either succeeds (cookie was the issue, reset
    // the attempt counter and reconnect immediately) or fails fast
    // (network / 30d-stale refresh_token → fall through to normal
    // backoff so a degraded backend doesn't get hammered).
    if (!refreshAttempted && tryRefresh && reason === "transport_error" && !cancelled) {
      refreshAttempted = true;
      const refreshed = await tryRefresh();
      if (cancelled) return;
      if (refreshed) {
        logger.info(MODULE, "SSE silent refresh succeeded — reconnecting", {
          sessionId,
          url,
        });
        attempt = 0;
        reconnectTimer = setTimeout(() => {
          reconnectTimer = null;
          if (cancelled) return;
          open();
        }, 0);
        return;
      }
      logger.info(MODULE, "SSE silent refresh failed — falling through to backoff", {
        sessionId,
        url,
        attempt,
      });
    }
    if (attempt > SSE_MAX_RECONNECT_ATTEMPTS) {
      logger.error(MODULE, "SSE giving up — max reconnect attempts hit", {
        sessionId,
        url,
        attempt,
        reason,
      });
      onGiveUp?.();
      return;
    }
    const delay = Math.min(SSE_BACKOFF_BASE_MS * 2 ** (attempt - 1), SSE_BACKOFF_CAP_MS);
    // Defer the "scheduled" log until the timer actually fires. If the
    // application-level error handler runs in the same microtask and
    // calls cleanup (e.g. platform sent ``event: error`` then closed —
    // both ``onerror`` and the ``error`` named event arrive together),
    // the cancellation flips ``cancelled = true`` synchronously and we
    // skip the (now-misleading) reconnect entirely.
    reconnectTimer = setTimeout(() => {
      if (cancelled) return;
      logger.warn(MODULE, "SSE reconnect scheduled", { sessionId, attempt, delay, reason });
      open();
    }, delay);
  };

  function open() {
    if (cancelled) return;
    lastActivityAt = Date.now();
    // withCredentials is the SSE counterpart to fetch's `credentials:'include'` —
    // EventSource drops cookies cross-origin without it, so the SSO session
    // cookie never reaches /api/sessions/{id}/stream and every connect 401s.
    es = new EventSource(url, { withCredentials: true });

    es.onopen = () => {
      attempt = 0;
      // A successful re-open means whatever caused the prior failure
      // (cookie expiry / transient transport flap) is resolved. Re-arm
      // the silent-refresh quota so the next cookie rotation (hours
      // later, on really long streams) also gets one free attempt.
      refreshAttempted = false;
      // Reset stall counter — each fresh ES connection is a clean slate.
      // If the producer is still silent the next stall will re-increment
      // from 0, avoiding indefinite accumulation during long silent
      // stretches (e.g. thinking phase, slow tool calls).
      consecutiveStallsWithoutProgress = 0;
      lastActivityAt = Date.now();
      logger.info(MODULE, "SSE open", { sessionId, url });
    };

    es.onerror = (err) => {
      if (cancelled) return;
      const rs = es?.readyState;
      const rsName = rs === 0 ? "CONNECTING" : rs === 1 ? "OPEN" : rs === 2 ? "CLOSED" : "UNKNOWN";
      const msgData: unknown = err instanceof MessageEvent ? err.data : undefined;
      // Backend ships a structured ``{"code": "stream_disabled"}`` payload
      // when a sidecar is intentionally absent (e.g. /thinking attached
      // between turns — no in-flight producer). That is an expected
      // benign signal during normal operation, not an error worth
      // flooding the audit log with WARN. Downgrade to INFO. All other
      // shapes (transport failure, 5xx, unknown body) stay at WARN.
      const benign = isBenignSseClose(msgData);
      const logFn = benign ? logger.info.bind(logger) : logger.warn.bind(logger);
      logFn(MODULE, benign ? "SSE expected close" : "SSE error", {
        sessionId,
        url,
        attempt,
        readyState: rsName,
        data: msgData,
      });
      void handleFailure("transport_error", err);
    };

    for (const name of eventNames) {
      es.addEventListener(name, (e) => dispatch(name, e.data));
    }
  }

  open();

  // Stall watchdog. ``es.onerror`` only fires when the kernel detects a
  // broken TCP connection — but a wedged upstream (uvicorn worker died,
  // reverse proxy keeps socket open) looks healthy to the kernel. The
  // platform's heartbeat emitter ships an event every ~1s during quiet
  // stretches, so >15s of silence on an OPEN socket means the producer
  // is gone. Route through the same reconnect / give-up flow so the UI
  // surfaces "connection lost / retry" via the existing onGiveUp path.
  //
  // Round 2 2026-05-12 incident pinned this: I edited platform code,
  // uvicorn --reload killed the in-flight turn mid-stream, frontend
  // sat on "已思考 234s" with no recovery.
  const stallThresholdMs = getStallThreshold(url);
  const shouldSkipStallCheck = () =>
    cancelled ||
    !inflightTurn ||
    Date.now() - lastActivityAt < stallThresholdMs ||
    !es ||
    es.readyState !== EventSource.OPEN;

  stallTimer = setInterval(() => {
    // Skip stall checks while no turn is in flight (between turns, the
    // producer is parked and silence is the expected state — see
    // ``inflightTurn`` declaration above).
    if (shouldSkipStallCheck()) return;
    const openEventSource = es;
    if (!openEventSource) return;
    consecutiveStallsWithoutProgress += 1;
    logger.warn(MODULE, "SSE stall detected on OPEN socket", {
      sessionId,
      url,
      sinceMs: Date.now() - lastActivityAt,
      thresholdMs: stallThresholdMs,
      consecutiveStalls: consecutiveStallsWithoutProgress,
    });
    if (consecutiveStallsWithoutProgress >= SSE_MAX_CONSECUTIVE_STALLS) {
      // Producer is silently gone (uvicorn worker died, run_id evicted,
      // wedged proxy). Reconnect loop won't recover because TCP keeps
      // opening fine. Surface to caller so the UI shows a banner.
      logger.error(MODULE, "SSE giving up — too many consecutive stalls without progress", {
        sessionId,
        url,
        consecutiveStalls: consecutiveStallsWithoutProgress,
        maxStalls: SSE_MAX_CONSECUTIVE_STALLS,
      });
      openEventSource.close();
      es = null;
      if (stallTimer) {
        clearInterval(stallTimer);
        stallTimer = null;
      }
      onGiveUp?.();
      return;
    }
    void handleFailure("stall");
  }, SSE_STALL_CHECK_INTERVAL_MS);

  return () => {
    cancelled = true;
    if (reconnectTimer) {
      clearTimeout(reconnectTimer);
      reconnectTimer = null;
    }
    if (stallTimer) {
      clearInterval(stallTimer);
      stallTimer = null;
    }
    if (es) {
      logger.info(MODULE, "SSE close", { sessionId, url });
      es.close();
      es = null;
    }
  };
}

// `as unknown as` (not `as ImportMeta & …`): Vite's ImportMetaEnv has an
// `[key: string]: any` index signature that would leak `any` back into the
// VITE_* read. Casting through unknown keeps the precise Record type.
const metaEnv = (
  import.meta as unknown as {
    env?: Record<string, string | undefined>;
  }
).env;

// `??` not `||`: an explicit empty-string env (`VITE_DATAVIBE_API_BASE_URL=""`)
// is the documented way to switch to same-origin / relative-URL mode for
// production deploys (see docs/DEPLOY.md §3A). We must NOT fall through to
// the localhost default just because the value is falsy.
const apiBaseUrl = metaEnv?.VITE_DATAVIBE_API_BASE_URL ?? DEFAULT_BASE_URL;

export const datavibeApi = new DatavibeApiService(apiBaseUrl);
