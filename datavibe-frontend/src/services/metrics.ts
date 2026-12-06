/**
 * Front-end performance / behavioural metrics.
 *
 * Two surfaces:
 *
 *   1. **Web Vitals** — LCP, INP, CLS, FCP, TTFB. Captured via the
 *      `web-vitals` library which fires each metric exactly once per
 *      page lifecycle (with the final, settled value). Plumbed through
 *      `emit()` so the same sink handles app-level metrics too.
 *
 *   2. **Turn metrics** — agent-loop signals that don't exist anywhere
 *      else: time-to-first-token, total turn duration, error count per
 *      turn. Call sites use `recordTurnMetric()` from `App.tsx`.
 *
 * Sink:
 *   Today every metric is logged via `logger.info` so it shows up in
 *   the same console line format as everything else. A remote collector
 *   plugs in via `setMetricsSink()` without changing call sites.
 *
 *   In production the logger default is `warn`, so info-level metric
 *   lines are silenced — that is intentional. We don't want to log
 *   every web-vital firing as console noise; the value is in shipping
 *   them to a backend, which the sink hook will do once wired.
 */

import { onCLS, onFCP, onINP, onLCP, onTTFB, type Metric } from "web-vitals";

import { logger } from "./logger.ts";

const MODULE = "metrics";

export interface MetricRecord {
  name: string;
  value: number;
  /** Stable enough to bucket by but small — kept ASCII so log greps work. */
  kind: "web-vital" | "turn";
  /** Free-form correlation fields (sessionId, turnId, …). */
  scope?: Record<string, string | number | boolean | null | undefined>;
}

type MetricsSink = (record: MetricRecord) => void;

let remoteSink: MetricsSink | null = null;

export function setMetricsSink(sink: MetricsSink | null): void {
  remoteSink = sink;
}

function emit(record: MetricRecord): void {
  logger.info(MODULE, record.name, { value: record.value, kind: record.kind, ...record.scope });
  if (remoteSink) {
    try {
      remoteSink(record);
    } catch (err) {
      logger.warn(MODULE, "remote sink threw", {
        err: err instanceof Error ? err.message : String(err),
      });
    }
  }
}

/**
 * Subscribe to web-vitals. Idempotent — repeat calls are no-ops, so
 * `installWebVitals()` from module entry is safe even with HMR reloads.
 */
let webVitalsInstalled = false;
export function installWebVitals(): void {
  if (webVitalsInstalled) return;
  webVitalsInstalled = true;

  const handle = (metric: Metric) => {
    emit({
      name: metric.name,
      value: metric.value,
      kind: "web-vital",
      scope: { rating: metric.rating, navigationType: metric.navigationType },
    });
  };

  onCLS(handle);
  onFCP(handle);
  onINP(handle);
  onLCP(handle);
  onTTFB(handle);
}

/**
 * Record a turn-level metric. Caller stamps the wall-clock numbers
 * (start time, first-token timestamp) — `metrics.ts` only owns the
 * format and routing.
 */
export function recordTurnMetric(
  name: "turn.first_token_ms" | "turn.total_ms" | "turn.errors",
  value: number,
  scope: MetricRecord["scope"],
): void {
  emit({ name, value, kind: "turn", scope });
}
