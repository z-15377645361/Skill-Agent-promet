/**
 * Project logger.
 *
 * Levels: debug < info < warn < error. Default depends on build mode:
 *
 *   - dev:  `info` — chatty enough to follow flows in the console
 *   - prod: `warn` — hot paths (per-SSE-event prints) get silenced; the
 *           important "something is wrong" lines still surface
 *
 * `VITE_LOG_LEVEL=...` at build time overrides the default in either
 * mode.
 *
 * Hot paths (per-event SSE dispatch, per-delta typewriters) MUST use
 * `logger.debug` — those are silent in prod. Anything that should leave
 * a paper trail (connect/open/close, reconnect attempts, parse errors,
 * unexpected event types) uses `info` / `warn` / `error` accordingly.
 */

export type LogLevel = "debug" | "info" | "warn" | "error";

const LEVEL_PRIORITY: Record<LogLevel, number> = {
  debug: 0,
  info: 1,
  warn: 2,
  error: 3,
};

// `as unknown as` (not `as ImportMeta & …`): Vite's ImportMetaEnv declares an
// `[key: string]: any` index signature, so intersecting with it would leak
// `any` back into every VITE_* read and trip no-unsafe-*. Casting through
// `unknown` gives us the precise Record type we actually rely on.
const metaEnv = (
  import.meta as unknown as {
    env?: Record<string, string | boolean | undefined>;
  }
).env;

function resolveLevel(): LogLevel {
  const explicit = metaEnv?.VITE_LOG_LEVEL;
  if (
    typeof explicit === "string" &&
    Object.prototype.hasOwnProperty.call(LEVEL_PRIORITY, explicit)
  ) {
    return explicit as LogLevel;
  }
  return metaEnv?.PROD ? "warn" : "info";
}

const CURRENT_LEVEL: LogLevel = resolveLevel();

function shouldLog(level: LogLevel): boolean {
  return LEVEL_PRIORITY[level] >= LEVEL_PRIORITY[CURRENT_LEVEL];
}

function safeStringify(data: Record<string, unknown>): string {
  try {
    return JSON.stringify(data);
  } catch {
    // Circular references or non-serialisable values (e.g. DOM nodes)
    // would crash the logger; fall back to a stable string form so the
    // line still goes out.
    return Object.prototype.toString.call(data);
  }
}

/**
 * Bag of correlation fields merged into every log record produced by
 * a scoped logger. Kept open-ended so call sites can attach whatever
 * makes the line traceable end-to-end (sessionId, userId, turnId,
 * resourceId, …) without needing a logger schema change.
 */
export type LogScope = Record<string, string | number | boolean | null | undefined>;

function formatMessage(
  level: LogLevel,
  module: string,
  message: string,
  data?: unknown,
  scope?: LogScope,
): string {
  // ISO-8601 with millisecond precision; parses cleanly in any log
  // pipeline and is locale-independent (the previous zh-CN locale
  // string broke `jq`/`grep -E` style filters).
  const prefix = `[${new Date().toISOString()}] [${level.toUpperCase()}] [${module}]`;
  const merged: Record<string, unknown> = {};
  if (scope) {
    for (const [key, value] of Object.entries(scope)) {
      if (value === undefined) continue;
      merged[key] = value;
    }
  }
  if (data !== undefined) {
    if (typeof data === "object" && data !== null && !Array.isArray(data)) {
      for (const [key, value] of Object.entries(data)) {
        merged[key] = value;
      }
    } else {
      merged.data = data;
    }
  }
  const tail = Object.keys(merged).length > 0 ? ` | ${safeStringify(merged)}` : "";
  return `${prefix} ${message}${tail}`;
}

/**
 * Structured record passed to the optional remote sink.
 *
 * Fields are kept flat (rather than nested under `data:`) so a JSON log
 * pipeline can index them directly — the same shape that `formatMessage`
 * stringifies for the console.
 */
export interface LogRecord {
  ts: string;
  level: LogLevel;
  module: string;
  message: string;
  scope?: LogScope;
  data?: unknown;
}

export type LoggerRemoteSink = (record: LogRecord) => void;

let remoteSink: LoggerRemoteSink | null = null;

const rootScopedLoggerCache = new Map<string, Logger>();
const scopedLoggerCacheByParent = new WeakMap<LogScope, Map<string, Logger>>();

/**
 * Wire a remote sink for log records that pass `shouldLog()`. In prod
 * (`warn` default) this means warns and errors get shipped; debug/info
 * stay local. The sink runs *after* the console write, so a broken
 * shipper never silences the local log.
 */
export function setLoggerRemoteSink(sink: LoggerRemoteSink | null): void {
  remoteSink = sink;
}

export interface Logger {
  debug(module: string, message: string, data?: unknown): void;
  info(module: string, message: string, data?: unknown): void;
  warn(module: string, message: string, data?: unknown): void;
  error(module: string, message: string, data?: unknown): void;
  /**
   * Returns a child logger that auto-injects the given scope fields into
   * every record. Repeated `scoped()` calls compose — the child carries
   * the parent's scope plus its own, with the child's keys winning on
   * collision.
   */
  scoped(scope: LogScope): Logger;
}

function makeLogger(parentScope?: LogScope): Logger {
  let scopedLoggerCache = rootScopedLoggerCache;
  if (parentScope !== undefined) {
    let cacheForParent = scopedLoggerCacheByParent.get(parentScope);
    if (cacheForParent === undefined) {
      cacheForParent = new Map<string, Logger>();
      scopedLoggerCacheByParent.set(parentScope, cacheForParent);
    }
    scopedLoggerCache = cacheForParent;
  }

  const emit = (level: LogLevel, module: string, message: string, data?: unknown) => {
    if (!shouldLog(level)) return;
    const line = formatMessage(level, module, message, data, parentScope);
    switch (level) {
      case "debug":
        console.debug(line);
        break;
      case "info":
        console.info(line);
        break;
      case "warn":
        console.warn(line);
        break;
      case "error":
        console.error(line);
        break;
    }
    if (remoteSink) {
      try {
        remoteSink({
          ts: new Date().toISOString(),
          level,
          module,
          message,
          scope: parentScope,
          data,
        });
      } catch {
        // Never let a flaky shipper bubble back into the call site —
        // we'd rather lose telemetry than break the user's session.
      }
    }
  };
  return {
    debug: (module, message, data) => emit("debug", module, message, data),
    info: (module, message, data) => emit("info", module, message, data),
    warn: (module, message, data) => emit("warn", module, message, data),
    error: (module, message, data) => emit("error", module, message, data),
    scoped(scope: LogScope): Logger {
      const mergedScope = { ...(parentScope ?? {}), ...scope };
      const cacheKey = Object.entries(mergedScope)
        .filter(([, value]) => value !== undefined)
        .sort(([left], [right]) => left.localeCompare(right))
        .map(([key, value]) => `${encodeURIComponent(key)}=${encodeURIComponent(String(value))}`)
        .join("&");
      const cached = scopedLoggerCache.get(cacheKey);
      if (cached) return cached;

      const child = makeLogger(mergedScope);
      scopedLoggerCache.set(cacheKey, child);
      return child;
    },
  };
}

export const logger: Logger = makeLogger();
