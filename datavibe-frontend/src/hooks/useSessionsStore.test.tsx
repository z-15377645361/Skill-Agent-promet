/**
 * useSessionsStore — boot reconciliation race-guard test.
 *
 * Pinned 2026-05-11. Two invariants:
 *
 * 1. **Empty initial paint.** ``sessions`` mounts as ``[]`` regardless of
 *    what's in localStorage; only the post-listSessions reconcile fills
 *    the sidebar. This is the fix for the surprise that prior versions
 *    flashed stale cached titles after a server-side DB wipe.
 *
 * 2. **Race guard.** If the user calls ``setSessions(prev => [new,
 *    ...prev])`` BETWEEN the boot fetch kickoff and its response (i.e.
 *    optimistic 启动研究 click during boot), the new row must survive
 *    reconcile when it's young (``createdAt`` within the grace window).
 *    Without this, the optimistic insert disappears the moment the
 *    backend response lands without yet knowing about it.
 */

import React, { useEffect } from "react";
import { describe, it, expect, beforeEach, vi } from "vitest";
import { render } from "@testing-library/react";

import { datavibeApi } from "../services/datavibeApi.ts";
import type { ChatSession } from "../types.ts";
import { useSessionsStore } from "./useSessionsStore.ts";

const NOW = 1_700_000_000_000;

const buildLocalSession = (
  overrides: Partial<ChatSession> & Pick<ChatSession, "id" | "createdAt">,
): ChatSession => ({
  title: "Local session",
  messages: [],
  done: false,
  error: null,
  sessionState: null,
  resources: [],
  resourcePreviews: {},
  currentTurnStartedAt: null,
  lastDoneAt: null,
  replyMissingAt: null,
  ...overrides,
});

const seedLocalStorage = (sessions: ChatSession[], ownerId = 42) => {
  window.localStorage.setItem(
    "datavibe:sessions",
    JSON.stringify({
      ownerId,
      sessions: sessions.map((s) => ({
        id: s.id,
        title: s.title,
        createdAt: s.createdAt,
        done: s.done,
        sessionState: s.sessionState,
        isArchived: s.isArchived ?? false,
      })),
    }),
  );
};

interface HarnessHandle {
  setSessions: React.Dispatch<React.SetStateAction<ChatSession[]>>;
  setActiveSessionId: React.Dispatch<React.SetStateAction<string | null>>;
  hydratedSessionIds: Set<string>;
}

const Harness: React.FC<{
  onUpdate: (snapshot: ChatSession[]) => void;
  handleRef: React.RefObject<HarnessHandle | null>;
  onHydrationChange?: (ids: Set<string>) => void;
}> = ({ onUpdate, handleRef, onHydrationChange }) => {
  const store = useSessionsStore(42);
  useEffect(() => {
    handleRef.current = {
      setSessions: store.setSessions,
      setActiveSessionId: store.setActiveSessionId,
      hydratedSessionIds: store.hydratedSessionIds,
    };
  });
  useEffect(() => {
    onUpdate(store.sessions);
  }, [store.sessions, onUpdate]);
  useEffect(() => {
    onHydrationChange?.(store.hydratedSessionIds);
  }, [store.hydratedSessionIds, onHydrationChange]);
  return null;
};

describe("useSessionsStore — boot reconciliation", () => {
  beforeEach(() => {
    window.localStorage.clear();
    vi.useFakeTimers();
    vi.setSystemTime(NOW);
  });

  it("mounts with empty sessions even when localStorage has stale rows", () => {
    // The whole point of option A: no flash of cached titles before
    // backend confirms.
    seedLocalStorage([
      buildLocalSession({ id: "old-1", title: "from-yesterday", createdAt: NOW - 86_400_000 }),
    ]);
    // listSessions never resolves in this test — assert the *initial*
    // state alone, which has to be empty.
    vi.spyOn(datavibeApi, "listSessions").mockReturnValue(new Promise(() => {}));

    const snapshots: ChatSession[][] = [];
    const handleRef: React.RefObject<HarnessHandle | null> = { current: null };
    render(<Harness onUpdate={(s) => snapshots.push(s)} handleRef={handleRef} />);

    // First mount snapshot — must be empty.
    expect(snapshots[0]).toEqual([]);
  });

  it("drops stale local rows after listSessions returns empty (server wipe)", async () => {
    seedLocalStorage([
      buildLocalSession({ id: "old-1", title: "from-yesterday", createdAt: NOW - 86_400_000 }),
    ]);
    vi.spyOn(datavibeApi, "listSessions").mockResolvedValue({
      sessions: [],
      next_cursor: null,
    });

    const snapshots: ChatSession[][] = [];
    const handleRef: React.RefObject<HarnessHandle | null> = { current: null };
    render(<Harness onUpdate={(s) => snapshots.push(s)} handleRef={handleRef} />);

    await vi.waitFor(() => {
      // listSessions has resolved AND the reconcile setSessions ran.
      // The final snapshot must be empty.
      expect(snapshots[snapshots.length - 1]).toEqual([]);
    });
  });

  it("race guard: optimistic setSessions during boot fetch survives reconcile", async () => {
    // Block listSessions until we say so — simulates the network in
    // flight while the user clicks 启动研究.
    let resolveList: (value: { sessions: never[]; next_cursor: null }) => void = () => {};
    const listPromise = new Promise<{ sessions: never[]; next_cursor: null }>((res) => {
      resolveList = res;
    });
    vi.spyOn(datavibeApi, "listSessions").mockReturnValue(listPromise);

    const snapshots: ChatSession[][] = [];
    const handleRef: React.RefObject<HarnessHandle | null> = { current: null };
    render(<Harness onUpdate={(s) => snapshots.push(s)} handleRef={handleRef} />);

    // Wait until the harness exposes setSessions (initial effect ran).
    await vi.waitFor(() => {
      expect(handleRef.current).not.toBeNull();
    });

    // Simulate user-side optimistic insert (e.g. createSession just
    // committed) while listSessions is still pending.
    handleRef.current!.setSessions((prev) => [
      buildLocalSession({ id: "fresh", title: "just-clicked", createdAt: NOW - 1000 }),
      ...prev,
    ]);

    // Now let listSessions resolve with empty.
    resolveList({ sessions: [], next_cursor: null });

    // After reconcile, the fresh row should still be there.
    await vi.waitFor(() => {
      const last = snapshots[snapshots.length - 1];
      expect(last.map((s) => s.id)).toEqual(["fresh"]);
    });
  });

  it("race guard: optimistic row dropped if too old (createdAt outside grace window)", async () => {
    // Defensive: even an "optimistic" insert with a stale createdAt
    // would NOT be kept — the grace window is the only signal we have
    // for "this is a real in-flight create", so an obviously old row
    // is treated as cache cruft and reconciled away.
    let resolveList: (value: { sessions: never[]; next_cursor: null }) => void = () => {};
    const listPromise = new Promise<{ sessions: never[]; next_cursor: null }>((res) => {
      resolveList = res;
    });
    vi.spyOn(datavibeApi, "listSessions").mockReturnValue(listPromise);

    const snapshots: ChatSession[][] = [];
    const handleRef: React.RefObject<HarnessHandle | null> = { current: null };
    render(<Harness onUpdate={(s) => snapshots.push(s)} handleRef={handleRef} />);

    await vi.waitFor(() => {
      expect(handleRef.current).not.toBeNull();
    });

    handleRef.current!.setSessions((prev) => [
      buildLocalSession({
        id: "stale",
        title: "old-row",
        createdAt: NOW - 60 * 60 * 1000, // 1 hour ago
      }),
      ...prev,
    ]);

    resolveList({ sessions: [], next_cursor: null });

    await vi.waitFor(() => {
      expect(snapshots[snapshots.length - 1]).toEqual([]);
    });
  });
});

describe("useSessionsStore — hydration tracking (auto-attach SSE gate)", () => {
  beforeEach(() => {
    window.localStorage.clear();
    // Clear spy call history (the suite shares ``datavibeApi`` between
    // tests and call counts otherwise leak across tests).
    vi.restoreAllMocks();
    // Real timers here — these tests assert on the resolution of real
    // promise chains (listSessions → setSessions → effect re-fires →
    // getSession → finally markHydrated). Fake timers block the
    // post-listSessions persist's setTimeout in a way that holds up the
    // microtask flush and vi.waitFor never sees the hydration flip.
    vi.useRealTimers();
  });

  it("marks active session hydrated after lazy-fetch success", async () => {
    // Seed an envelope tagged for user 42 so the boot reconcile doesn't
    // treat the cache as a cross-user leak (which would wipe
    // activeSessionId before the lazy-fetch could fire).
    seedLocalStorage([buildLocalSession({ id: "sess-1", createdAt: NOW - 1000 })]);
    window.localStorage.setItem("datavibe:active-session-id", "sess-1");
    vi.spyOn(datavibeApi, "listSessions").mockResolvedValue({
      sessions: [
        {
          session_id: "sess-1",
          title: "prior session",
          topic: "topic",
          created_at: new Date(NOW).toISOString(),
          updated_at: new Date(NOW).toISOString(),
          done: false,
          messages: [],
          resources: [],
          session_state: null,
        },
      ],
      next_cursor: null,
    });
    vi.spyOn(datavibeApi, "getSession").mockResolvedValue({
      session_id: "sess-1",
      title: "prior session",
      topic: "topic",
      created_at: new Date(NOW).toISOString(),
      updated_at: new Date(NOW).toISOString(),
      done: false,
      messages: [
        { role: "user", content: "hi", timestamp: new Date(NOW).toISOString() },
        { role: "assistant", content: "hello", timestamp: new Date(NOW).toISOString() },
      ],
      resources: [],
      session_state: null,
    });

    const snapshots: ChatSession[][] = [];
    const hydrationSnapshots: Set<string>[] = [];
    const handleRef: React.RefObject<HarnessHandle | null> = { current: null };
    render(
      <Harness
        onUpdate={(s) => snapshots.push(s)}
        onHydrationChange={(ids) => hydrationSnapshots.push(ids)}
        handleRef={handleRef}
      />,
    );

    await vi.waitFor(() => {
      const last = hydrationSnapshots[hydrationSnapshots.length - 1];
      expect(last?.has("sess-1")).toBe(true);
    });
    // And the messages got populated.
    const lastSessions = snapshots[snapshots.length - 1];
    expect(lastSessions.find((s) => s.id === "sess-1")?.messages.length).toBe(2);
  });

  it("marks hydrated even on lazy-fetch failure so SSE gate does not hang", async () => {
    seedLocalStorage([buildLocalSession({ id: "sess-fail", createdAt: NOW - 1000 })]);
    window.localStorage.setItem("datavibe:active-session-id", "sess-fail");
    vi.spyOn(datavibeApi, "listSessions").mockResolvedValue({
      sessions: [
        {
          session_id: "sess-fail",
          title: "broken",
          topic: "topic",
          created_at: new Date(NOW).toISOString(),
          updated_at: new Date(NOW).toISOString(),
          done: false,
          messages: [],
          resources: [],
          session_state: null,
        },
      ],
      next_cursor: null,
    });
    vi.spyOn(datavibeApi, "getSession").mockRejectedValue(new Error("500 server fail"));

    const hydrationSnapshots: Set<string>[] = [];
    const handleRef: React.RefObject<HarnessHandle | null> = { current: null };
    render(
      <Harness
        onUpdate={() => {}}
        onHydrationChange={(ids) => hydrationSnapshots.push(ids)}
        handleRef={handleRef}
      />,
    );

    // The user must not be stuck behind a "loading" gate forever just
    // because the server returned 500 — hydratedSessionIds must flip so
    // the SSE auto-attach can come up anyway.
    await vi.waitFor(() => {
      const last = hydrationSnapshots[hydrationSnapshots.length - 1];
      expect(last?.has("sess-fail")).toBe(true);
    });
  });

  it("marks session hydrated immediately when messages are already populated (no HTTP fetch)", async () => {
    // sendMessage path: user types → setSessions adds a new session
    // with the just-sent user message inline → setActiveSessionId to it.
    // Lazy-fetch should short-circuit without an HTTP call (messages
    // already present) but STILL mark hydrated so the auto-attach SSE
    // gate in App.tsx releases.
    const getSessionSpy = vi.spyOn(datavibeApi, "getSession");
    // No active id at boot; listSessions returns empty. The user then
    // simulates the sendMessage flow by injecting a populated session
    // and activating it.
    vi.spyOn(datavibeApi, "listSessions").mockResolvedValue({
      sessions: [],
      next_cursor: null,
    });

    const hydrationSnapshots: Set<string>[] = [];
    const handleRef: React.RefObject<HarnessHandle | null> = { current: null };
    render(
      <Harness
        onUpdate={() => {}}
        onHydrationChange={(ids) => hydrationSnapshots.push(ids)}
        handleRef={handleRef}
      />,
    );

    // Wait for boot to finish so the handle is wired.
    await vi.waitFor(() => {
      expect(handleRef.current).not.toBeNull();
    });

    // Simulate sendMessage's optimistic insert: new session with the
    // user's message AND immediately activate it.
    handleRef.current!.setSessions((prev) => [
      buildLocalSession({
        id: "sess-warm",
        createdAt: NOW - 1000,
        messages: [{ role: "user", content: "just sent", timestamp: NOW }],
      }),
      ...prev,
    ]);
    handleRef.current!.setActiveSessionId("sess-warm");

    await vi.waitFor(() => {
      const last = hydrationSnapshots[hydrationSnapshots.length - 1];
      expect(last?.has("sess-warm")).toBe(true);
    });
    // And no HTTP fetch should have been issued — the early return path
    // is the one that fired.
    expect(getSessionSpy).not.toHaveBeenCalled();
  });
});
