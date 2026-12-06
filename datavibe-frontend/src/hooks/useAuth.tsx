/**
 * Auth context — single SSO `/sso/auth/me` probe shared by every consumer.
 *
 * Shape:
 *
 *   <AuthProvider>            ← runs the boot probe exactly once
 *     <App />
 *   </AuthProvider>
 *
 *   const { user, loading, error, retry } = useAuth();   // anywhere inside
 *
 * Why a context (not a vanilla hook):
 *   - The previous design ran `useAuth()` inside `App.tsx` and prop-drilled
 *     `currentUser` to `<SessionSidebar>`. With a second consumer on the
 *     horizon (and to keep the sidebar self-sufficient) the context boundary
 *     is the natural fit.
 *   - The `/sso/auth/me` fetch is initiated by the provider, so multiple
 *     `useAuth()` calls share one request — no duplicate network traffic.
 *
 * Outcomes the provider distinguishes:
 *   - 401 → `datavibeApi` request interceptor triggers a top-level navigation
 *     to `/sso/auth/login`. Hook value stays `{ user: null, loading: true }` for
 *     the brief instant before the page unloads.
 *   - Network error / 502 / 503 / 504 → backend isn't reachable. Hook value
 *     becomes `{ user: null, loading: false, error: 'unreachable' }` and the
 *     provider schedules an exponential-backoff auto-retry (2s → 4s → 8s →
 *     16s → 30s, then 30s indefinitely). Callers render the friendly
 *     `<BackendUnreachable>` page instead of the SPA shell, which would
 *     otherwise look misleadingly normal (empty landing screen + empty
 *     sidebar). The user can also click "立即重试" to short-circuit the
 *     current backoff window.
 *   - Other failures → `{ user: null, loading: false, error: null }` with a
 *     warn-level log. App falls through to the public/anonymous render path.
 */

import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";

import {
  BackendUnreachableError,
  ServiceUnavailableError,
  UnauthenticatedError,
  datavibeApi,
  type CurrentUser,
} from "../services/datavibeApi.ts";
import { logger } from "../services/logger.ts";

const MODULE = "useAuth";

export type AuthError = "unreachable" | null;

export interface AuthState {
  user: CurrentUser | null;
  loading: boolean;
  error: AuthError;
  /** Force an immediate re-probe, bypassing the current backoff window. */
  retry: () => void;
  /**
   * Patch ``user.credit_used_percentage`` from a live signal (SSE
   * ``credit_status``). Cheaper + lower-latency than refetching /sso/auth/me
   * after every chat round-trip. No-op when ``user`` is null.
   */
  updateCreditPercentage: (pct: number) => void;
}

// Exponential backoff capped at 30s. Index = previous attempt count;
// attempts beyond the array length re-use the last value.
const RETRY_DELAYS_MS = [2_000, 4_000, 8_000, 16_000, 30_000];

const AuthContext = createContext<AuthState | null>(null);

export const AuthProvider: React.FC<{ children: ReactNode }> = ({ children }) => {
  const [state, setState] = useState<{
    user: CurrentUser | null;
    loading: boolean;
    error: AuthError;
  }>({ user: null, loading: true, error: null });
  // Bumping this token re-runs the probe effect immediately. Used by both
  // the manual "retry" callback and (transitively) the boot path.
  const [retryToken, setRetryToken] = useState(0);
  const attemptRef = useRef(0);

  const retry = useCallback(() => {
    attemptRef.current = 0;
    setState((s) => ({ ...s, loading: true, error: null }));
    setRetryToken((n) => n + 1);
  }, []);

  const updateCreditPercentage = useCallback((pct: number) => {
    setState((s) => {
      if (!s.user) return s;
      // Same-reference short-circuit: spurious re-renders kill the
      // input-area badge transitions otherwise.
      if (s.user.credit_used_percentage === pct) return s;
      return { ...s, user: { ...s.user, credit_used_percentage: pct } };
    });
  }, []);

  useEffect(() => {
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | null = null;

    const probe = async () => {
      try {
        const user = await datavibeApi.getCurrentUser();
        if (cancelled) return;
        attemptRef.current = 0;
        setState({ user, loading: false, error: null });
      } catch (err) {
        if (cancelled) return;
        if (err instanceof UnauthenticatedError) {
          // Redirect already in flight via datavibeApi interceptor — leave
          // loading=true so the UI shows a quiet spinner instead of flashing
          // a "logged out" state right before navigation.
          return;
        }
        if (err instanceof BackendUnreachableError || err instanceof ServiceUnavailableError) {
          const attempt = attemptRef.current;
          logger.warn(MODULE, "/sso/auth/me unreachable", {
            err: err instanceof Error ? err.message : String(err),
            attempt,
          });
          setState({ user: null, loading: false, error: "unreachable" });
          const delay = RETRY_DELAYS_MS[Math.min(attempt, RETRY_DELAYS_MS.length - 1)];
          attemptRef.current = attempt + 1;
          timer = setTimeout(() => {
            timer = null;
            void probe();
          }, delay);
          return;
        }
        logger.warn(MODULE, "/sso/auth/me failed", {
          err: err instanceof Error ? err.message : String(err),
        });
        setState({ user: null, loading: false, error: null });
      }
    };

    void probe();

    return () => {
      cancelled = true;
      if (timer !== null) clearTimeout(timer);
    };
  }, [retryToken]);

  return (
    <AuthContext.Provider value={{ ...state, retry, updateCreditPercentage }}>
      {children}
    </AuthContext.Provider>
  );
};

// hook 与其 Provider 同文件是惯用写法；该告警仅影响 HMR 快刷，非运行时问题。
// eslint-disable-next-line react-refresh/only-export-components
export function useAuth(): AuthState {
  const ctx = useContext(AuthContext);
  if (ctx === null) {
    throw new Error("useAuth must be used inside <AuthProvider>");
  }
  return ctx;
}
