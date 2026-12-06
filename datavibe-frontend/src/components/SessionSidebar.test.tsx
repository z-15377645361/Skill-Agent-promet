import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";

import { SessionSidebar } from "./SessionSidebar.tsx";
import type { ChatSession } from "../types.ts";

vi.mock("../hooks/useAuth.tsx", () => ({
  useAuth: () => ({ user: null }),
}));

const buildSession = (overrides: Partial<ChatSession>): ChatSession => ({
  id: "sess-1",
  title: "默认会话",
  messages: [],
  createdAt: Date.parse("2026-05-10T08:00:00Z"),
  done: false,
  error: null,
  sessionState: null,
  resources: [],
  currentTurnStartedAt: null,
  lastDoneAt: null,
  replyMissingAt: null,
  ...overrides,
});

const renderSidebar = () => {
  const onSelectSession = vi.fn();
  const onDeleteSession = vi.fn((_id, event: React.MouseEvent) => event.stopPropagation());
  const result = render(
    <SessionSidebar
      collapsed={false}
      activeSessionId="active"
      activeSessions={[buildSession({ id: "active", title: "当前研究" })]}
      archivedSessions={[buildSession({ id: "archived", title: "归档研究", done: true })]}
      onSelectSession={onSelectSession}
      onClearActiveSession={vi.fn()}
      onNewSession={vi.fn()}
      onDeleteSession={onDeleteSession}
    />,
  );
  return { ...result, onSelectSession, onDeleteSession };
};

describe("SessionSidebar", () => {
  it("does not nest interactive delete controls inside session row buttons", () => {
    const { container } = renderSidebar();

    expect(container.querySelectorAll('button button, button [role="button"]')).toHaveLength(0);
  });

  it("deletes a session without selecting the row", () => {
    const { onDeleteSession, onSelectSession } = renderSidebar();

    fireEvent.click(screen.getByLabelText("删除会话：当前研究"));

    expect(onDeleteSession).toHaveBeenCalledWith("active", expect.any(Object));
    expect(onSelectSession).not.toHaveBeenCalled();
  });
});
