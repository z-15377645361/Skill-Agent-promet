import { describe, it, expect, vi } from "vitest";
import { render, screen, fireEvent } from "@testing-library/react";

import { NoAccess } from "./NoAccess.tsx";

describe("NoAccess", () => {
  it("renders the no-access copy and surfaces the user_id for the admin", () => {
    render(<NoAccess userId={9999} nickname="阿四" onSwitchAccount={() => {}} />);
    expect(screen.getByRole("alert")).toBeInTheDocument();
    expect(screen.getByText("当前账号无访问权限")).toBeInTheDocument();
    // user_id must be visible so the user can tell an admin who to whitelist.
    expect(screen.getByText(/user_id=9999/)).toBeInTheDocument();
    expect(screen.getByText(/阿四/)).toBeInTheDocument();
  });

  it("invokes onSwitchAccount when the button is clicked", () => {
    const onSwitchAccount = vi.fn();
    render(<NoAccess userId={1} onSwitchAccount={onSwitchAccount} />);
    fireEvent.click(screen.getByRole("button", { name: "退出登录 / 换个账号" }));
    expect(onSwitchAccount).toHaveBeenCalledTimes(1);
  });
});
