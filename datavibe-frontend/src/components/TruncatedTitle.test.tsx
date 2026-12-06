import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, fireEvent, act } from "@testing-library/react";

import { TruncatedTitle } from "./TruncatedTitle.tsx";

// jsdom has no layout engine, so width is always 0. Fake the measurement
// that drives the "is the text clipped?" decision.
function mockWidths(el: HTMLElement, scrollWidth: number, clientWidth: number) {
  Object.defineProperty(el, "scrollWidth", { configurable: true, value: scrollWidth });
  Object.defineProperty(el, "clientWidth", { configurable: true, value: clientWidth });
}

describe("TruncatedTitle", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it("reveals the full title on hover when the text is clipped", () => {
    const title = "一个非常非常长以至于会被宽度截断的会话标题";
    render(<TruncatedTitle text={title} className="truncate" />);
    const span = screen.getByText(title);
    mockWidths(span, 400, 100); // scrollWidth > clientWidth → clipped

    act(() => {
      fireEvent.pointerEnter(span);
      vi.advanceTimersByTime(200);
    });

    expect(screen.getByRole("tooltip")).toHaveTextContent(title);
  });

  it("shows nothing when the title already fits", () => {
    const title = "短标题";
    render(<TruncatedTitle text={title} className="truncate" />);
    const span = screen.getByText(title);
    mockWidths(span, 80, 100); // fits → no tooltip

    act(() => {
      fireEvent.pointerEnter(span);
      vi.advanceTimersByTime(200);
    });

    expect(screen.queryByRole("tooltip")).not.toBeInTheDocument();
  });

  it("hides the tooltip on pointer leave", () => {
    const title = "需要悬停才能看全的长会话标题内容";
    render(<TruncatedTitle text={title} className="truncate" />);
    const span = screen.getByText(title);
    mockWidths(span, 400, 100);

    act(() => {
      fireEvent.pointerEnter(span);
      vi.advanceTimersByTime(200);
    });
    expect(screen.getByRole("tooltip")).toBeInTheDocument();

    act(() => {
      fireEvent.pointerLeave(span);
    });
    expect(screen.queryByRole("tooltip")).not.toBeInTheDocument();
  });
});
