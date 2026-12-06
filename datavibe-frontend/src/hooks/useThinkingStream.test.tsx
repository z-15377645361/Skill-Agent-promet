/**
 * useThinkingStream — integration tests for the sidecar lifecycle.
 *
 * The bug pinned here (2026-05-10): when the parent component sets
 * ``streamState`` and ``activeSessionId`` in the same React batch
 * (which is what ``createSession``-then-send does), the auto-mount
 * effect inside this hook opens the sidecar EventSource — and the
 * separate "active-session-changed" effect immediately tore it back
 * down, because both effects fired in the same commit and the latter
 * didn't check whether the open sidecar belonged to the *new* active
 * session. The fix introduced ``sidecarSessionRef`` so the close path
 * only fires when switching AWAY from the session we have a sidecar
 * for. These tests fail without the fix and pass with it.
 *
 * Pure unit tests of the state machine wouldn't catch the bug — it
 * lived in the *order* of two effects firing in the same React batch.
 * That's an integration concern; we render the hook for real and
 * watch ``mountedSessions`` / ``closedSessions`` on the mock SSE
 * factory to count what actually happened.
 */

import React, { useState } from "react";
import { describe, it, expect, beforeEach, vi } from "vitest";
import { render, act } from "@testing-library/react";

import { datavibeApi } from "../services/datavibeApi.ts";
import type { StreamState } from "../services/streamingState.ts";
import { useThinkingStream } from "./useThinkingStream.ts";

// Track every call to ``streamThinking`` and its returned cleanup invocation
// so each test can assert "opened N times, closed M times".
let mountedSessions: string[] = [];
let closedSessions: string[] = [];
let capturedOnError: ((error: Event) => void) | undefined;

const installStreamThinkingMock = () => {
  vi.spyOn(datavibeApi, "streamThinking").mockImplementation((sessionId, _onEvent, onError) => {
    mountedSessions.push(sessionId);
    capturedOnError = onError;
    return () => {
      closedSessions.push(sessionId);
    };
  });
};

const buildStreamState = (sessionId: string): StreamState => ({
  sessionId,
  deltaText: "",
  thinking: { text: "", status: "open", expanded: true },
  phase: null,
  heartbeatLabel: null,
  toolProgress: [],
});

interface HarnessProps {
  // Parent decides when to flip both pieces of state, mirroring how App.tsx
  // batches them inside `sendMessage`.
  initialActiveId: string | null;
  initialStreamState: StreamState | null;
  // Test reads back the latest hook state via these refs so it can assert
  // without poking React internals.
  hookSpy: { current: ReturnType<typeof useThinkingStream> | null };
  setterSpy: {
    current: ((args: { activeId: string; stream: StreamState }) => void) | null;
  };
}

const Harness: React.FC<HarnessProps> = ({
  initialActiveId,
  initialStreamState,
  hookSpy,
  setterSpy,
}) => {
  const [activeId, setActiveId] = useState<string | null>(initialActiveId);
  const [streamState, setStreamState] = useState<StreamState | null>(initialStreamState);
  const result = useThinkingStream(streamState, setStreamState, activeId);
  hookSpy.current = result;
  setterSpy.current = ({ activeId: nextId, stream }) => {
    // React 18+ batches these into a single commit, mirroring App.tsx.
    setActiveId(nextId);
    setStreamState(stream);
  };
  return null;
};

describe("useThinkingStream — sidecar lifecycle", () => {
  beforeEach(() => {
    mountedSessions = [];
    closedSessions = [];
    capturedOnError = undefined;
    installStreamThinkingMock();
  });

  it("does NOT close the sidecar that was just opened for the new active session (createSession race)", () => {
    // Initial: no active session, no stream.
    const hookSpy: HarnessProps["hookSpy"] = { current: null };
    const setterSpy: HarnessProps["setterSpy"] = { current: null };
    render(
      <Harness
        initialActiveId={null}
        initialStreamState={null}
        hookSpy={hookSpy}
        setterSpy={setterSpy}
      />,
    );
    expect(mountedSessions).toEqual([]);
    expect(closedSessions).toEqual([]);

    // Now mimic createSession's batched state transition: activate the
    // new session AND set its initial streamState in the same commit.
    // This is the trigger that previously caused the close-on-open race.
    act(() => {
      setterSpy.current!({
        activeId: "sess-new",
        stream: buildStreamState("sess-new"),
      });
    });

    // Auto-mount opened the sidecar for the new session, and the
    // active-session-change effect did NOT immediately tear it down.
    expect(mountedSessions).toEqual(["sess-new"]);
    expect(closedSessions).toEqual([]);
  });

  it("DOES close the sidecar when switching to a different session (no in-flight on the new one)", () => {
    // Realistic switch: App.tsx clears streamState when activeSessionId
    // changes to a session that doesn't match the current stream
    // (App.tsx ~line 161). Mirror that here — switch to B with a null
    // streamState — and verify A's sidecar is torn down.
    const hookSpy: HarnessProps["hookSpy"] = { current: null };
    const setterSpy: HarnessProps["setterSpy"] = { current: null };
    render(
      <Harness
        initialActiveId="sess-A"
        initialStreamState={buildStreamState("sess-A")}
        hookSpy={hookSpy}
        setterSpy={setterSpy}
      />,
    );
    expect(mountedSessions).toEqual(["sess-A"]);
    expect(closedSessions).toEqual([]);

    // Switch to B with no active stream — like clicking a different
    // session in the sidebar.
    act(() => {
      setterSpy.current!({
        activeId: "sess-B",
        // Cast: Harness state shape is StreamState | null.
        stream: null as unknown as StreamState,
      });
    });

    expect(closedSessions).toEqual(["sess-A"]);
    expect(mountedSessions).toEqual(["sess-A"]); // no new mount for B
  });

  it("logs transport-close events with non-JSON MessageEvent data without throwing", () => {
    const hookSpy: HarnessProps["hookSpy"] = { current: null };
    const setterSpy: HarnessProps["setterSpy"] = { current: null };
    render(
      <Harness
        initialActiveId="sess-A"
        initialStreamState={buildStreamState("sess-A")}
        hookSpy={hookSpy}
        setterSpy={setterSpy}
      />,
    );

    expect(capturedOnError).toBeDefined();
    expect(() => {
      capturedOnError!(new MessageEvent("error", { data: "not-json" }));
    }).not.toThrow();
  });
});
