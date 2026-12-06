/**
 * Buffered remote log shipper.
 *
 * Glues the project's three observability streams — `logger` (warn/error),
 * `errorReporting` (window.onerror + unhandledrejection), and `metrics`
 * (web-vitals + turn timings) — into a single batched POST to the
 * backend's `${VITE_DATAVIBE_API_BASE_URL}/api/client-logs` endpoint.
 *
 * Endpoint is derived from `VITE_DATAVIBE_API_BASE_URL` at build time —
 * same env var `datavibeApi` uses — so the shipper automatically lands on
 * the right path whether the backend is mounted at `/`, `/be`, or a
 * different origin entirely.
 *
 *
 * Wire format
 * -----------
 * The shipper POSTs `{ "records": [...] }` where each record is:
 *
 *   {
 *     "kind": "log" | "error" | "metric",
 *     "ts":   "<ISO-8601>",
 *     // kind-specific payload merged in flat:
 *     ...
 *   }
 *
 * Per-kind shape:
 *
 *   log:    { level, module, message, scope?, data? }
 *   error:  { kind: "window-error" | "unhandled-rejection",
 *             message, stack?, source?, lineno?, colno? }
 *   metric: { name, value, kind: "web-vital" | "turn", scope? }
 *
 * The backend MUST accept the request even if it doesn't recognise some
 * `kind` or extra field — schema evolves on the producer side and we
 * never want a frontend-only release to be blocked on a backend deploy.
 *
 *
 * Delivery semantics
 * ------------------
 * * Best-effort, fire-and-forget. We never retry on failure: a flaky
 *   backend or network blip would otherwise turn into a metric storm.
 *   Telemetry is loss-tolerant by design.
 * * Per-batch caps protect the backend: at most `MAX_BATCH` records
 *   per POST, capped buffer drops oldest beyond `MAX_BUFFER`.
 * * Flush triggers: timer (`FLUSH_INTERVAL_MS`), buffer-full, and page
 *   visibility transition to `hidden` / `pagehide` — the last two use
 *   `navigator.sendBeacon` so the request survives tab close.
 *
 *
 * Auth
 * ----
 * Same-origin endpoint + `credentials: 'include'` rides the existing
 * SSO session cookie. No tokens to manage on the client.
 *
 *
 * Enable / disable
 * ----------------
 * Default: enabled in `import.meta.env.PROD`, disabled in dev (HMR
 * noise would otherwise spam the backend). Override with build-time
 * `VITE_CLIENT_LOG_SHIPPING=1` (force-on) or `=0` (force-off).
 */

import { setLoggerRemoteSink, type LogRecord } from "./logger.ts";
import { setRemoteSink as setErrorRemoteSink, type ErrorPayload } from "./errorReporting.ts";
import { setMetricsSink, type MetricRecord } from "./metrics.ts";

const MODULE = "clientLogShipper";

interface ShippedRecord {
  kind: "log" | "error" | "metric";
  ts: string;
  [field: string]: unknown;
}

interface InstallOptions {
  /** Override the default `/api/client-logs` target. Same-origin only. */
  endpoint?: string;
  /** Override default flush cadence (ms). */
  flushIntervalMs?: number;
  /** Per-POST record cap. */
  maxBatch?: number;
  /** In-memory buffer cap; oldest records drop when exceeded. */
  maxBuffer?: number;
}

function defaultEndpoint(): string {
  const env = (
    import.meta as unknown as {
      env?: Record<string, string | boolean | undefined>;
    }
  ).env;
  const raw = env?.VITE_DATAVIBE_API_BASE_URL;
  // `??` not `||` so an empty string (root same-origin) is preserved.
  // Valid values: '' / '/be' / 'https://api.example.com'.
  const base = typeof raw === "string" ? raw.replace(/\/$/, "") : "";
  return `${base}/api/client-logs`;
}

const DEFAULTS = {
  flushIntervalMs: 10_000,
  maxBatch: 50,
  maxBuffer: 200,
};

let installed = false;
let endpoint = defaultEndpoint();
let maxBatch = DEFAULTS.maxBatch;
let maxBuffer = DEFAULTS.maxBuffer;
let buffer: ShippedRecord[] = [];
let timer: ReturnType<typeof setInterval> | null = null;

function shouldEnable(): boolean {
  const env = (
    import.meta as unknown as {
      env?: Record<string, string | boolean | undefined>;
    }
  ).env;
  const explicit = env?.VITE_CLIENT_LOG_SHIPPING;
  if (explicit === "1" || explicit === "true") return true;
  if (explicit === "0" || explicit === "false") return false;
  return env?.PROD === true;
}

function push(record: ShippedRecord): void {
  buffer.push(record);
  // Drop oldest when over cap so a long-lived tab doesn't grow without
  // bound when the shipper can't reach the backend.
  if (buffer.length > maxBuffer) {
    buffer.splice(0, buffer.length - maxBuffer);
  }
  if (buffer.length >= maxBatch) {
    flush();
  }
}

function flush(useBeacon = false): void {
  if (buffer.length === 0) return;
  // Pull at most `maxBatch` per POST; the rest stays for the next tick
  // so a sudden burst doesn't ship a multi-MB request.
  const batch = buffer.splice(0, maxBatch);
  const body = JSON.stringify({ records: batch });

  // sendBeacon is the only reliable transport during pagehide /
  // visibility-hidden — keepalive fetch is also documented but has
  // patchier real-world support across browsers.
  if (useBeacon && typeof navigator !== "undefined" && typeof navigator.sendBeacon === "function") {
    try {
      const ok = navigator.sendBeacon(endpoint, new Blob([body], { type: "application/json" }));
      if (ok) return;
    } catch {
      // fall through to fetch
    }
  }

  // keepalive: lets the browser finish the request even if the page is
  // navigating away; capped at ~64 KB per request which is fine here.
  try {
    void fetch(endpoint, {
      method: "POST",
      credentials: "include",
      headers: { "Content-Type": "application/json" },
      body,
      keepalive: true,
    }).catch(() => {
      // Network or 5xx — drop. Retrying a failing endpoint would just
      // turn one bad minute into a self-amplifying outage.
    });
  } catch {
    // fetch threw synchronously (e.g. invalid URL) — drop.
  }
}

/**
 * Install once, after `installGlobalErrorHandlers()` and
 * `installWebVitals()`. Idempotent — repeat calls are no-ops so HMR
 * reloads of `main.tsx` don't double-register.
 */
export function installClientLogShipper(opts: InstallOptions = {}): void {
  if (installed) return;
  if (!shouldEnable()) return;
  installed = true;

  endpoint = opts.endpoint ?? defaultEndpoint();
  const flushIntervalMs = opts.flushIntervalMs ?? DEFAULTS.flushIntervalMs;
  maxBatch = opts.maxBatch ?? DEFAULTS.maxBatch;
  maxBuffer = opts.maxBuffer ?? DEFAULTS.maxBuffer;

  setLoggerRemoteSink((record: LogRecord) => {
    // Forward warn+ only — info/debug stay local. In prod the logger
    // already filters at warn but enforce here too in case
    // VITE_LOG_LEVEL is loosened for diagnosis.
    if (record.level !== "warn" && record.level !== "error") return;
    push({ kind: "log", ...record });
  });

  setErrorRemoteSink((payload: ErrorPayload) => {
    // ErrorPayload also has a `kind` field (window-error /
    // unhandled-rejection); rename it to `errorKind` so the outer
    // shipper-level `kind: 'error'` discriminator stays intact.
    const { kind: errorKind, ...rest } = payload;
    push({
      kind: "error",
      ts: new Date().toISOString(),
      errorKind,
      ...rest,
    });
  });

  setMetricsSink((record: MetricRecord) => {
    push({
      kind: "metric",
      ts: new Date().toISOString(),
      name: record.name,
      value: record.value,
      metricKind: record.kind,
      ...(record.scope ?? {}),
    });
  });

  if (typeof window !== "undefined") {
    // Cadence flush — covers the common steady-state.
    timer = setInterval(() => flush(false), flushIntervalMs);
    // Tab hide / close — last-chance flush via beacon. visibilitychange
    // is more reliably fired than pagehide on mobile Safari, so listen
    // for both.
    window.addEventListener("pagehide", () => flush(true));
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "hidden") flush(true);
    });
  }

  // One init line so the operator can confirm shipping is on; uses the
  // logger (which now forwards to us, harmless circle since this
  // single record will just join the buffer).
  // Avoid the recursion: push directly.
  push({
    kind: "log",
    ts: new Date().toISOString(),
    level: "info",
    module: MODULE,
    message: "shipper installed",
    endpoint,
    flushIntervalMs,
  });
}

/**
 * Test hook — flushes the buffer immediately. Production code should
 * not need this; the cadence + page-hide handlers are sufficient.
 */
export function _flushForTests(): void {
  flush(false);
}

/**
 * Test hook — uninstall + clear buffer. Tests only.
 */
export function _resetForTests(): void {
  if (timer) clearInterval(timer);
  timer = null;
  buffer = [];
  installed = false;
  setLoggerRemoteSink(null);
  setErrorRemoteSink(null);
  setMetricsSink(null);
}
