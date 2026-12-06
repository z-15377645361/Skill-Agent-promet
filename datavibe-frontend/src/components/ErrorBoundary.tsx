/**
 * `ErrorBoundary` — root-level safety net that catches synchronous render
 * errors anywhere below it and renders a recovery surface instead of a
 * white screen.
 *
 * Scope:
 *   - Catches: render-time throws, lifecycle errors, child constructor
 *     errors. React 19 still routes those through `componentDidCatch`.
 *   - Does NOT catch: event handlers, setTimeout / setInterval callbacks,
 *     or unhandled promise rejections. Those are picked up by the global
 *     `window.onerror` / `unhandledrejection` listeners installed in
 *     `services/errorReporting.ts`.
 *
 * On error:
 *   - Logs via the project logger (so the same module-tagged line lands
 *     in console / future remote sink as every other error).
 *   - Shows a minimal "出错请刷新" panel with a reload button. We don't
 *     try to recover state — boundary resets are a footgun (you can end
 *     up in a loop where the broken component remounts and re-throws).
 */

import React from "react";

import { logger } from "../services/logger.ts";
import { isChunkLoadError, tryReloadForChunkError } from "../services/chunkReload.ts";

const MODULE = "ErrorBoundary";

interface ErrorBoundaryProps {
  children: React.ReactNode;
}

interface ErrorBoundaryState {
  error: Error | null;
  // Wall-clock when the error was caught — shown to the user so they can
  // reference it when reporting. Replaces rendering ``error.message`` to
  // the DOM, which leaked raw module URLs / internal source paths (e.g.
  // ``Failed to fetch dynamically imported module:
  // http://.../fe/src/components/LandingScene.tsx``) on Vite dev
  // chunk-load failures. Discovered 2026-05-17 §4 跑测 r18/r20.
  occurredAt: string | null;
  // A stale-chunk crash (tab predates the current deploy). We auto-reload to
  // pull the fresh chunk graph and show a neutral "更新中" screen instead of
  // the scary error card. Demoted to a normal error if the reload cooldown
  // already fired, so a persistent failure can't loop the page.
  reloading: boolean;
}

export class ErrorBoundary extends React.Component<ErrorBoundaryProps, ErrorBoundaryState> {
  state: ErrorBoundaryState = { error: null, occurredAt: null, reloading: false };

  static getDerivedStateFromError(error: Error): ErrorBoundaryState {
    return {
      error,
      occurredAt: new Date().toLocaleString(),
      reloading: isChunkLoadError(error),
    };
  }

  componentDidCatch(error: Error, info: React.ErrorInfo): void {
    // Full error detail (message + stack + componentStack) goes to the
    // logger sink only — not to the DOM. Support can grep the sink by
    // the timestamp the user reports.
    logger.error(MODULE, "render error caught", {
      message: error.message,
      stack: error.stack,
      componentStack: info.componentStack,
    });
    // Stale chunk after a deploy: reload to recover. If the cooldown already
    // fired (likely a real, persistent failure) fall back to the error card.
    if (isChunkLoadError(error) && !tryReloadForChunkError()) {
      this.setState({ reloading: false });
    }
  }

  render(): React.ReactNode {
    if (this.state.error && this.state.reloading) {
      return (
        <div className="min-h-screen flex items-center justify-center bg-white text-sm text-neutral-500">
          正在更新到最新版本，请稍候…
        </div>
      );
    }
    if (this.state.error) {
      return (
        <div className="min-h-screen flex items-center justify-center bg-white px-6">
          <div className="max-w-md w-full bg-neutral-50 border border-neutral-200 rounded-2xl p-8 text-center space-y-4">
            <div className="text-4xl">⚠️</div>
            <h1 className="text-lg font-bold text-neutral-900">页面出现异常</h1>
            <p className="text-sm text-neutral-500 leading-relaxed">
              我们已经记录了这次错误。刷新一下通常就能恢复——如果反复出现，请联系我们并提供下方发生时间。
            </p>
            {this.state.occurredAt && (
              <div className="text-[11px] text-neutral-500 font-mono">
                发生时间：{this.state.occurredAt}
              </div>
            )}
            <button
              onClick={() => window.location.reload()}
              className="px-5 py-2 bg-orange-600 hover:bg-orange-500 text-white rounded-lg text-sm font-bold transition-all shadow"
            >
              刷新页面
            </button>
          </div>
        </div>
      );
    }
    return this.props.children;
  }
}
