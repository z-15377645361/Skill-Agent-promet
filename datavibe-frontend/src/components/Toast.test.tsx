/**
 * Toast system tests.
 *
 * Uses `fireEvent.click` (not `userEvent`) to avoid the well-known
 * `userEvent` ↔ `vi.useFakeTimers()` interaction issue — `userEvent`
 * uses internal timers to simulate human-paced clicks, which deadlock
 * when wrapped in fake timers without careful `advanceTimers` wiring.
 *
 * Coverage:
 *   - `useToast()` outside provider throws (catches misuse early).
 *   - `show()` renders a toast with the given message.
 *   - The dismiss button removes the toast.
 *   - Auto-dismiss timer fires after `durationMs`.
 *   - `durationMs: 0` disables auto-dismiss.
 */

import React from "react";
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, fireEvent, act } from "@testing-library/react";

import { ToastProvider, useToast } from "./Toast.tsx";

const ToastTrigger: React.FC<{
  variant?: "info" | "success" | "warn" | "error";
  durationMs?: number;
  message?: string;
}> = ({ variant = "info", durationMs, message = "hello world" }) => {
  const toast = useToast();
  return <button onClick={() => toast.show(message, { variant, durationMs })}>fire</button>;
};

describe("useToast", () => {
  it("throws outside the provider", () => {
    const Bad: React.FC = () => {
      useToast();
      return null;
    };
    // Render error suppressed via console spy; otherwise React would
    // print the boundary diagnostic during the assertion.
    const spy = vi.spyOn(console, "error").mockImplementation(() => {});
    expect(() => render(<Bad />)).toThrow(/inside <ToastProvider>/);
    spy.mockRestore();
  });
});

describe("ToastProvider", () => {
  it("renders a toast on show()", () => {
    render(
      <ToastProvider>
        <ToastTrigger message="connection lost" />
      </ToastProvider>,
    );
    fireEvent.click(screen.getByText("fire"));
    expect(screen.getByText("connection lost")).toBeInTheDocument();
  });

  it("dismisses the toast on close-button click", () => {
    render(
      <ToastProvider>
        <ToastTrigger message="dismiss me" />
      </ToastProvider>,
    );
    fireEvent.click(screen.getByText("fire"));
    expect(screen.getByText("dismiss me")).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText("关闭通知"));
    expect(screen.queryByText("dismiss me")).not.toBeInTheDocument();
  });

  describe("with fake timers", () => {
    beforeEach(() => vi.useFakeTimers());
    afterEach(() => vi.useRealTimers());

    it("auto-dismisses after the configured duration", () => {
      render(
        <ToastProvider>
          <ToastTrigger message="ephemeral" durationMs={2000} />
        </ToastProvider>,
      );
      fireEvent.click(screen.getByText("fire"));
      expect(screen.getByText("ephemeral")).toBeInTheDocument();

      act(() => {
        vi.advanceTimersByTime(2001);
      });

      expect(screen.queryByText("ephemeral")).not.toBeInTheDocument();
    });

    it("keeps the toast forever when durationMs=0", () => {
      render(
        <ToastProvider>
          <ToastTrigger message="sticky" durationMs={0} />
        </ToastProvider>,
      );
      fireEvent.click(screen.getByText("fire"));

      act(() => {
        vi.advanceTimersByTime(60_000);
      });

      expect(screen.getByText("sticky")).toBeInTheDocument();
    });
  });
});
