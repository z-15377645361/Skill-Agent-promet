/**
 * Global error capture — bridges things React's ErrorBoundary doesn't see
 * (event handlers, setTimeout callbacks, unhandled promise rejections)
 * into the project logger.
 *
 * Install once, at module entry, *before* `<App />` mounts. The
 * `installGlobalErrorHandlers()` call is idempotent so HMR re-runs of
 * `index.tsx` don't double-register.
 *
 * Forward sink:
 *   Today this just goes to `logger.error`. A remote sink (Sentry, the
 *   backend's own /errors endpoint, etc.) plugs in via `setRemoteSink()`
 *   without callers having to change.
 */

import { logger } from "./logger.ts";

const MODULE = "globalError";

export type ErrorPayload = {
  kind: "window-error" | "unhandled-rejection";
  message: string;
  stack?: string;
  source?: string;
  lineno?: number;
  colno?: number;
};

type RemoteSink = (payload: ErrorPayload) => void;

let installed = false;
let remoteSink: RemoteSink | null = null;

export function setRemoteSink(sink: RemoteSink | null): void {
  remoteSink = sink;
}

function report(payload: ErrorPayload): void {
  logger.error(MODULE, payload.kind, payload);
  if (remoteSink) {
    try {
      remoteSink(payload);
    } catch (err) {
      // A failing sink must never become its own source of new errors;
      // swallow it after a single warn so we don't enter a feedback loop.
      logger.warn(MODULE, "remote sink threw", {
        err: err instanceof Error ? err.message : String(err),
      });
    }
  }
}

export function installGlobalErrorHandlers(): void {
  if (installed || typeof window === "undefined") return;
  installed = true;

  window.addEventListener("error", (event) => {
    // ResizeObserver loop warnings throw a synthetic ErrorEvent in some
    // browsers. They're noise — filter them out so the real signal isn't
    // drowned.
    if (event.message?.includes("ResizeObserver loop")) return;

    report({
      kind: "window-error",
      message: event.message || "unknown error",
      stack: event.error instanceof Error ? event.error.stack : undefined,
      source: event.filename,
      lineno: event.lineno,
      colno: event.colno,
    });
  });

  window.addEventListener("unhandledrejection", (event) => {
    const reason: unknown = event.reason;
    const isError = reason instanceof Error;
    report({
      kind: "unhandled-rejection",
      message: isError
        ? reason.message
        : typeof reason === "string" && reason
          ? reason
          : "unknown rejection",
      stack: isError ? reason.stack : undefined,
    });
  });
}
