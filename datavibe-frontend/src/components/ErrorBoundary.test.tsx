/**
 * ErrorBoundary component tests.
 *
 * Coverage:
 *   - Healthy children render through unchanged.
 *   - A child that throws during render flips to the recovery UI
 *     showing the error message + a reload button.
 *   - The boundary calls `logger.error` so the failure is captured.
 *
 * StrictMode double-invocation is intentionally NOT used here — it would
 * call the throwing renderer twice and trip the React-internal "uncaught
 * error" warning in the dev console, polluting test output.
 */

import { describe, it, expect, vi } from "vitest";
import { render, screen } from "@testing-library/react";

import { ErrorBoundary } from "./ErrorBoundary.tsx";
import { logger } from "../services/logger.ts";

// Avoid a real window.location.reload() in jsdom; control the recover path.
vi.mock("../services/chunkReload.ts", () => ({
  isChunkLoadError: (e: unknown) =>
    e instanceof Error && /dynamically imported module/i.test(e.message),
  tryReloadForChunkError: vi.fn(() => true),
}));

describe("ErrorBoundary", () => {
  it("renders children when no error", () => {
    render(
      <ErrorBoundary>
        <div>healthy content</div>
      </ErrorBoundary>,
    );
    expect(screen.getByText("healthy content")).toBeInTheDocument();
  });

  it("renders the recovery UI when a child throws", () => {
    const Boom: React.FC = () => {
      throw new Error("component blew up");
    };

    // React 19 still logs the caught error to console.error during
    // testing — silence it so the test output isn't visually polluted.
    const consoleErrorSpy = vi.spyOn(console, "error").mockImplementation(() => {});

    render(
      <ErrorBoundary>
        <Boom />
      </ErrorBoundary>,
    );

    expect(screen.getByText("页面出现异常")).toBeInTheDocument();
    // Raw error.message MUST NOT render to the DOM — it can carry internal
    // module URLs / source paths (e.g. on Vite dev chunk-load failures).
    // Full detail goes to logger.error only (covered by the next test).
    expect(screen.queryByText("component blew up")).not.toBeInTheDocument();
    // The recovery UI shows a timestamp instead so support can grep the
    // logger sink by it. We don't assert the exact value (locale-
    // dependent); only that the "发生时间：" label is present.
    expect(screen.getByText(/发生时间：/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "刷新页面" })).toBeInTheDocument();

    consoleErrorSpy.mockRestore();
  });

  it("reports the error to logger.error", () => {
    const Boom: React.FC = () => {
      throw new Error("logged failure");
    };

    const loggerSpy = vi.spyOn(logger, "error");
    const consoleErrorSpy = vi.spyOn(console, "error").mockImplementation(() => {});

    render(
      <ErrorBoundary>
        <Boom />
      </ErrorBoundary>,
    );

    expect(loggerSpy).toHaveBeenCalledWith(
      "ErrorBoundary",
      "render error caught",
      expect.objectContaining({ message: "logged failure" }),
    );

    loggerSpy.mockRestore();
    consoleErrorSpy.mockRestore();
  });

  it("auto-recovers (no scary card) on a stale-chunk error", () => {
    const Boom: React.FC = () => {
      throw new Error("Failed to fetch dynamically imported module: /fe/assets/X.js");
    };
    const consoleErrorSpy = vi.spyOn(console, "error").mockImplementation(() => {});

    render(
      <ErrorBoundary>
        <Boom />
      </ErrorBoundary>,
    );

    // Neutral "更新中" screen, not the error card.
    expect(screen.getByText(/正在更新到最新版本/)).toBeInTheDocument();
    expect(screen.queryByText("页面出现异常")).not.toBeInTheDocument();

    consoleErrorSpy.mockRestore();
  });
});
