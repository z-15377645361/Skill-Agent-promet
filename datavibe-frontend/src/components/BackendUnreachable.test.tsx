import { describe, it, expect, vi } from "vitest";
import { render, screen, fireEvent } from "@testing-library/react";

import { BackendUnreachable } from "./BackendUnreachable.tsx";

describe("BackendUnreachable", () => {
  it("renders the friendly copy and a manual retry button", () => {
    render(<BackendUnreachable onRetry={() => {}} />);
    expect(screen.getByRole("alert")).toBeInTheDocument();
    expect(screen.getByText("服务暂时无法访问")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "立即重试" })).toBeInTheDocument();
  });

  it("invokes onRetry when the button is clicked", () => {
    const onRetry = vi.fn();
    render(<BackendUnreachable onRetry={onRetry} />);
    fireEvent.click(screen.getByRole("button", { name: "立即重试" }));
    expect(onRetry).toHaveBeenCalledTimes(1);
  });
});
