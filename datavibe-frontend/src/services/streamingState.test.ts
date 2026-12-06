/**
 * Sanity tests for the in-flight stream state factory and the static
 * label / rotation pools. Most logic here is data — tests pin the contract
 * so a typo in the rotation pool doesn't slip in unnoticed.
 */

import test from "node:test";
import assert from "node:assert/strict";

import { PHASE_LABELS, THINKING_ROTATION, createStreamState } from "./streamingState.ts";

test("createStreamState: defaults — pane open, sidecar idle, empty buffers", () => {
  const s = createStreamState("sess-1");
  assert.equal(s.sessionId, "sess-1");
  assert.equal(s.phase, null);
  assert.equal(s.heartbeatLabel, null);
  assert.equal(s.deltaText, "");
  assert.equal(s.thinking.expanded, true, "pane defaults to open per UX");
  assert.equal(s.thinking.status, "idle");
  assert.equal(s.thinking.text, "");
});

test("createStreamState: returns a fresh object each call (no shared state across turns)", () => {
  const a = createStreamState("s1");
  const b = createStreamState("s1");
  assert.notEqual(a, b);
  assert.notEqual(a.thinking, b.thinking);
});

test("PHASE_LABELS: every PhaseName has a non-empty Chinese label", () => {
  for (const phase of ["thinking", "tool_use", "text", "finalizing"] as const) {
    const label = PHASE_LABELS[phase];
    assert.equal(typeof label, "string");
    assert.ok(label.length > 0, `PHASE_LABELS.${phase} is empty`);
  }
});

test("THINKING_ROTATION: every PhaseName has a non-empty rotation pool", () => {
  for (const phase of ["thinking", "tool_use", "text", "finalizing"] as const) {
    const pool = THINKING_ROTATION[phase];
    assert.ok(Array.isArray(pool));
    assert.ok(pool.length >= 3, `THINKING_ROTATION.${phase} has too few entries (${pool.length})`);
    for (const entry of pool) {
      assert.equal(typeof entry, "string");
      assert.ok(entry.length > 0);
    }
  }
});
