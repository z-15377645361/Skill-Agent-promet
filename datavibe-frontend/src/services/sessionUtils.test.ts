/**
 * Tests for the pure helpers in `sessionUtils.ts`.
 *
 * Each export tested:
 *   - buildSessionTitle
 *   - loadStoredSessions / loadStoredActiveSessionId (with mocked localStorage)
 *   - mapBackendToChatSession (boot-time projection)
 *   - resolveActiveBadges / resolveMessageBadges (state vs envelope fallback)
 *   - resolveUIMode (drives Gate UI buttons)
 *   - extractHeadings (TOC builder)
 *
 * Bug-hunt focus: regex correctness, fallback ordering, preservation of
 * local-only fields across boot reconciliation, edge cases at empty/null.
 */

import test from "node:test";
import assert from "node:assert/strict";

import {
  ACTIVE_SESSION_STORAGE_KEY,
  SESSIONS_STORAGE_KEY,
  buildSessionTitle,
  clearStoredSessions,
  extractHeadings,
  isStalledMidFlow,
  loadStoredActiveSessionId,
  loadStoredOwnerId,
  loadStoredSessions,
  mapBackendToChatSession,
  persistSessions,
  resolveActiveBadges,
  resolveMessageBadges,
  resolveUIMode,
  sortResourcesForDisplay,
} from "./sessionUtils.ts";
import type { SessionStatusResponse } from "./datavibeApi.ts";
import type { ChatSession } from "../types.ts";

// ---------------------------------------------------------------------------
// localStorage mock (Node has no DOM)
// ---------------------------------------------------------------------------

class MockStorage {
  private store = new Map<string, string>();
  private throwOnAccess = false;
  setItem(k: string, v: string) {
    this.store.set(k, v);
  }
  getItem(k: string): string | null {
    if (this.throwOnAccess) throw new Error("storage unavailable");
    return this.store.get(k) ?? null;
  }
  removeItem(k: string) {
    this.store.delete(k);
  }
  reset() {
    this.store.clear();
    this.throwOnAccess = false;
  }
  fail() {
    this.throwOnAccess = true;
  }
}

const storage = new MockStorage();
(globalThis as { window?: unknown }).window = { localStorage: storage };

// ---------------------------------------------------------------------------
// buildSessionTitle
// ---------------------------------------------------------------------------

test("buildSessionTitle: short text passes through unchanged", () => {
  assert.equal(buildSessionTitle("hello"), "hello");
});

test("buildSessionTitle: trims leading/trailing whitespace before length check", () => {
  assert.equal(buildSessionTitle("  hello  "), "hello");
});

test("buildSessionTitle: exactly 30 chars → no ellipsis", () => {
  const text = "x".repeat(30);
  assert.equal(buildSessionTitle(text), text);
  assert.equal(buildSessionTitle(text).length, 30);
});

test("buildSessionTitle: 31 chars → truncate + ellipsis", () => {
  const text = "x".repeat(31);
  const got = buildSessionTitle(text);
  assert.equal(got.length, 33);
  assert.ok(got.endsWith("..."));
});

test("buildSessionTitle: empty string returns empty (no ellipsis)", () => {
  assert.equal(buildSessionTitle(""), "");
  assert.equal(buildSessionTitle("   "), "");
});

// ---------------------------------------------------------------------------
// loadStoredSessions / loadStoredActiveSessionId
// ---------------------------------------------------------------------------

test("loadStoredSessions: missing key returns []", () => {
  storage.reset();
  assert.deepEqual(loadStoredSessions(), []);
});

test("loadStoredSessions: persisted metadata rehydrates with empty heavy fields", () => {
  // localStorage persists only the lightweight metadata fields wrapped
  // in a ``{ ownerId, sessions }`` envelope; the hydrated ChatSession
  // fills messages/resources/previews with empties and lets the
  // lazy-fetch effect populate them on activate.
  storage.reset();
  storage.setItem(
    SESSIONS_STORAGE_KEY,
    JSON.stringify({
      ownerId: 42,
      sessions: [{ id: "s1", title: "Topic", createdAt: 100, done: false, sessionState: null }],
    }),
  );
  const result = loadStoredSessions();
  assert.equal(result.length, 1);
  assert.equal(result[0].id, "s1");
  assert.equal(result[0].title, "Topic");
  assert.equal(result[0].done, false);
  assert.deepEqual(result[0].messages, []);
  assert.deepEqual(result[0].resources, []);
  assert.deepEqual(result[0].resourcePreviews, {});
  assert.equal(result[0].currentTurnStartedAt, null);
});

test("loadStoredSessions: legacy bare-array shape still rehydrates", () => {
  // Pre-launch caches (before ownerId tagging) used a bare array. We
  // tolerate them so an existing user's cache doesn't ghost-disappear
  // on first load after the upgrade — the boot reconcile will then
  // tag the rewrite with the current ownerId. The test mirrors the
  // shape the code wrote before this iteration.
  storage.reset();
  storage.setItem(
    SESSIONS_STORAGE_KEY,
    JSON.stringify([
      { id: "s-legacy", title: "Legacy", createdAt: 50, done: true, sessionState: null },
    ]),
  );
  const result = loadStoredSessions();
  assert.equal(result.length, 1);
  assert.equal(result[0].id, "s-legacy");
});

test("loadStoredSessions: object without ownerId/sessions returns []", () => {
  // Non-envelope object that isn't an array either — corrupt cache.
  storage.reset();
  storage.setItem(SESSIONS_STORAGE_KEY, JSON.stringify({ corrupt: true }));
  assert.deepEqual(loadStoredSessions(), []);
});

test("loadStoredSessions: invalid JSON returns []", () => {
  storage.reset();
  storage.setItem(SESSIONS_STORAGE_KEY, "{not json");
  assert.deepEqual(loadStoredSessions(), []);
});

test("loadStoredSessions: localStorage throw returns []", () => {
  storage.reset();
  storage.fail();
  assert.deepEqual(loadStoredSessions(), []);
});

test("loadStoredActiveSessionId: missing returns null", () => {
  storage.reset();
  assert.equal(loadStoredActiveSessionId(), null);
});

test("loadStoredActiveSessionId: present returns string", () => {
  storage.reset();
  storage.setItem(ACTIVE_SESSION_STORAGE_KEY, "sess-42");
  assert.equal(loadStoredActiveSessionId(), "sess-42");
});

// ---------------------------------------------------------------------------
// loadStoredOwnerId / persistSessions / clearStoredSessions
// ---------------------------------------------------------------------------

test("loadStoredOwnerId: returns the ownerId from a tagged envelope", () => {
  storage.reset();
  storage.setItem(SESSIONS_STORAGE_KEY, JSON.stringify({ ownerId: 7, sessions: [] }));
  assert.equal(loadStoredOwnerId(), 7);
});

test("loadStoredOwnerId: returns null for legacy bare-array shape", () => {
  // Legacy carries no owner — boot reconcile treats it as untrusted
  // and clears it on first user-id resolution.
  storage.reset();
  storage.setItem(SESSIONS_STORAGE_KEY, JSON.stringify([]));
  assert.equal(loadStoredOwnerId(), null);
});

test("loadStoredOwnerId: returns null when key is absent", () => {
  storage.reset();
  assert.equal(loadStoredOwnerId(), null);
});

test("persistSessions: writes a tagged envelope with metadata-only fields", () => {
  storage.reset();
  const heavy: ChatSession = {
    id: "p1",
    title: "persisted",
    messages: [{ role: "user", content: "never persist me", timestamp: 1 }],
    createdAt: 100,
    done: false,
    error: null,
    sessionState: null,
    resources: [{ resource_id: "r1", role: "artifact", filename: "x", media_type: "text/plain" }],
    resourcePreviews: { r1: { resourceId: "r1", mediaType: "text/plain", content: "big" } },
    currentTurnStartedAt: null,
    lastDoneAt: null,
    replyMissingAt: null,
  };
  persistSessions(99, [heavy]);

  const raw = storage.getItem(SESSIONS_STORAGE_KEY);
  assert.ok(raw, "persistSessions must write the envelope");
  const parsed = JSON.parse(raw);
  assert.equal(parsed.ownerId, 99);
  assert.equal(parsed.sessions.length, 1);
  // Heavy fields stripped — none of these belong in localStorage.
  assert.equal(parsed.sessions[0].messages, undefined);
  assert.equal(parsed.sessions[0].resources, undefined);
  assert.equal(parsed.sessions[0].resourcePreviews, undefined);
  // Lightweight fields preserved.
  assert.equal(parsed.sessions[0].id, "p1");
  assert.equal(parsed.sessions[0].title, "persisted");
});

test("clearStoredSessions: drops both the sessions key and the active-session pointer", () => {
  // Cross-user wipe contract: clearing must not leave a dangling
  // active-session id pointing at a session whose data we just nuked.
  storage.reset();
  storage.setItem(SESSIONS_STORAGE_KEY, JSON.stringify({ ownerId: 1, sessions: [] }));
  storage.setItem(ACTIVE_SESSION_STORAGE_KEY, "whatever");

  clearStoredSessions();

  assert.equal(storage.getItem(SESSIONS_STORAGE_KEY), null);
  assert.equal(storage.getItem(ACTIVE_SESSION_STORAGE_KEY), null);
});

test("loadStoredActiveSessionId: localStorage throw returns null", () => {
  storage.reset();
  storage.fail();
  assert.equal(loadStoredActiveSessionId(), null);
});

// ---------------------------------------------------------------------------
// mapBackendToChatSession — projection + local-only field preservation
// ---------------------------------------------------------------------------

const minimalBackend = (overrides: Partial<SessionStatusResponse> = {}): SessionStatusResponse => ({
  session_id: "sess-1",
  title: "My Session",
  topic: "topic",
  created_at: "2026-05-10T08:00:00Z",
  updated_at: "2026-05-10T08:30:00Z",
  done: false,
  session_state: null,
  messages: [],
  resources: [],
  ...overrides,
});

test("mapBackendToChatSession: without prev → defaults local-only fields", () => {
  const got = mapBackendToChatSession(minimalBackend(), undefined);
  assert.equal(got.id, "sess-1");
  assert.equal(got.title, "My Session");
  assert.equal(got.done, false);
  assert.equal(got.error, null);
  assert.equal(got.isArchived, undefined);
  assert.deepEqual(got.resources, []);
  assert.deepEqual(got.resourcePreviews, {});
  assert.equal(got.currentTurnStartedAt, null);
});

test("mapBackendToChatSession: parses ISO timestamps", () => {
  const got = mapBackendToChatSession(
    minimalBackend({ created_at: "2026-05-10T00:00:00Z" }),
    undefined,
  );
  assert.equal(got.createdAt, Date.parse("2026-05-10T00:00:00Z"));
});

test("mapBackendToChatSession: malformed created_at falls back to prev or Date.now()", () => {
  const before = Date.now();
  const got = mapBackendToChatSession(minimalBackend({ created_at: "not-a-date" }), undefined);
  const after = Date.now();
  assert.ok(got.createdAt >= before && got.createdAt <= after);
});

test("mapBackendToChatSession: malformed created_at uses prev.createdAt when available", () => {
  const prev = {
    id: "sess-1",
    title: "old",
    messages: [],
    createdAt: 12345,
    done: false,
    error: null,
    sessionState: null,
    resources: [],
    currentTurnStartedAt: null,
    lastDoneAt: null,
    replyMissingAt: null,
  } as ChatSession;
  const got = mapBackendToChatSession(minimalBackend({ created_at: "bad" }), prev);
  assert.equal(got.createdAt, 12345);
});

test("mapBackendToChatSession: preserves prev local-only fields (resourcePreviews, currentTurnStartedAt, error, isArchived)", () => {
  const prev = {
    id: "sess-1",
    title: "old",
    messages: [],
    createdAt: 1,
    done: false,
    error: "previous error",
    isArchived: true,
    sessionState: null,
    resources: [],
    resourcePreviews: { r1: { resourceId: "r1", mediaType: "text/plain", content: "cached" } },
    currentTurnStartedAt: 9999,
    lastDoneAt: null,
    replyMissingAt: null,
  } as ChatSession;
  const got = mapBackendToChatSession(minimalBackend(), prev);
  assert.equal(got.error, "previous error");
  assert.equal(got.isArchived, true);
  assert.deepEqual(got.resourcePreviews, prev.resourcePreviews);
  assert.equal(got.currentTurnStartedAt, 9999);
});

test("mapBackendToChatSession: backend resources override prev when non-empty", () => {
  const prev = {
    id: "sess-1",
    title: "old",
    messages: [],
    createdAt: 1,
    done: false,
    error: null,
    sessionState: null,
    resources: [
      {
        resource_id: "old",
        role: "artifact",
        filename: "old.html",
        media_type: "text/html",
        download_url: "/x",
      },
    ],
  } as unknown as ChatSession;
  const got = mapBackendToChatSession(
    minimalBackend({
      resources: [
        {
          resource_id: "new",
          role: "artifact",
          filename: "new.html",
          media_type: "text/html",
          download_url: "/y",
        },
      ],
    }),
    prev,
  );
  assert.equal(got.resources.length, 1);
  assert.equal(got.resources[0].resource_id, "new");
});

test("mapBackendToChatSession: empty backend resources fall back to prev (boot list does not inline resources)", () => {
  const prev = {
    id: "sess-1",
    title: "old",
    messages: [],
    createdAt: 1,
    done: false,
    error: null,
    sessionState: null,
    resources: [
      {
        resource_id: "cached",
        role: "artifact",
        filename: "c.md",
        media_type: "text/markdown",
        download_url: "/c",
      },
    ],
  } as unknown as ChatSession;
  const got = mapBackendToChatSession(minimalBackend({ resources: [] }), prev);
  assert.equal(got.resources.length, 1);
  assert.equal(got.resources[0].resource_id, "cached");
});

test("mapBackendToChatSession: backend messages override prev", () => {
  const prev = {
    id: "sess-1",
    title: "old",
    messages: [{ role: "user" as const, content: "old", timestamp: 1 }],
    createdAt: 1,
    done: false,
    error: null,
    sessionState: null,
    resources: [],
    currentTurnStartedAt: null,
    lastDoneAt: null,
    replyMissingAt: null,
  } as ChatSession;
  const got = mapBackendToChatSession(
    minimalBackend({
      messages: [
        { role: "user", content: "fresh", timestamp: "2026-05-10T08:00:00Z" },
        { role: "assistant", content: "reply", timestamp: "2026-05-10T08:01:00Z" },
      ],
    }),
    prev,
  );
  assert.equal(got.messages.length, 2);
  assert.equal(got.messages[0].content, "fresh");
  assert.equal(got.messages[0].timestamp, Date.parse("2026-05-10T08:00:00Z"));
});

test("mapBackendToChatSession: malformed message timestamp falls back to Date.now()", () => {
  const before = Date.now();
  const got = mapBackendToChatSession(
    minimalBackend({ messages: [{ role: "user", content: "x", timestamp: "garbage" }] }),
    undefined,
  );
  const after = Date.now();
  assert.ok(got.messages[0].timestamp >= before && got.messages[0].timestamp <= after);
});

// ---------------------------------------------------------------------------
// resolveActiveBadges / resolveMessageBadges — fallback ordering
// ---------------------------------------------------------------------------

test("resolveActiveBadges: null session returns null", () => {
  assert.equal(resolveActiveBadges(null), null);
});

test("resolveActiveBadges: prefers sessionState when present", () => {
  const session = {
    id: "s",
    title: "",
    messages: [{ role: "assistant" as const, content: "[DATAVIBE_STAGE] 7", timestamp: 1 }],
    createdAt: 1,
    done: false,
    error: null,
    sessionState: { stage_id: "stage_2", stage_label: "Stage 2", status: "in_progress" },
    resources: [],
    currentTurnStartedAt: null,
    lastDoneAt: null,
    replyMissingAt: null,
  } as ChatSession;
  const got = resolveActiveBadges(session);
  assert.notEqual(got, null);
  // sessionState wins over the marker in the assistant message body
  assert.equal(got!.stageLabel, "Stage 2");
});

test("resolveActiveBadges: falls back to envelope from latest assistant message when sessionState is empty", () => {
  const session = {
    id: "s",
    title: "",
    messages: [
      { role: "user" as const, content: "q", timestamp: 1 },
      { role: "assistant" as const, content: "see [DATAVIBE_STAGE] 4", timestamp: 2 },
    ],
    createdAt: 1,
    done: false,
    error: null,
    sessionState: null,
    resources: [],
    currentTurnStartedAt: null,
    lastDoneAt: null,
    replyMissingAt: null,
  } as ChatSession;
  const got = resolveActiveBadges(session);
  assert.notEqual(got, null);
  assert.equal(got!.stageLabel, "Stage 4");
});

test("resolveMessageBadges: prefers per-message sessionState snapshot over body parsing", () => {
  // Snapshot rationale (App.tsx comment): without it parseDatavibeEnvelope
  // would scan prose for "Stage N" and mis-label e.g. a Stage 1 reply that
  // happens to mention later stages. We guarantee that snapshot wins.
  const got = resolveMessageBadges({
    role: "assistant",
    content: "we will tackle Stage 5 next",
    timestamp: 1,
    sessionState: { stage_id: "stage_1", stage_label: "Stage 1" },
  });
  assert.equal(got.stageLabel, "Stage 1");
});

test("resolveMessageBadges: parses envelope from body when no sessionState snapshot", () => {
  const got = resolveMessageBadges({
    role: "assistant",
    content: "[DATAVIBE_STAGE] 3",
    timestamp: 1,
  });
  assert.equal(got.stageLabel, "Stage 3");
});

// ---------------------------------------------------------------------------
// resolveUIMode — drives which Gate UI buttons render
// ---------------------------------------------------------------------------

test("resolveUIMode: blockingReason wins over user_action_required → 'retry'", () => {
  assert.equal(resolveUIMode("confirm", "upstream timeout"), "retry");
});

test("resolveUIMode: 'confirm' / 'choose' / 'provide_info' / 'revise' map", () => {
  assert.equal(resolveUIMode("confirm", null), "confirm");
  // 'choose' was dropped as a UIMode 2026-05-20 (auto-parsed option
  // buttons removed); backend's choose signal degrades to the same
  // 'input' hint the user gets for any free-form pick.
  assert.equal(resolveUIMode("choose", null), "input");
  assert.equal(resolveUIMode("provide_info", null), "input");
  assert.equal(resolveUIMode("revise", null), "revise");
});

test("resolveUIMode: 'none' / null / unknown → 'none'", () => {
  assert.equal(resolveUIMode("none", null), "none");
  assert.equal(resolveUIMode(null, null), "none");
  assert.equal(resolveUIMode("something_new", null), "none");
});

// ---------------------------------------------------------------------------
// isStalledMidFlow — Stage 4+ chunked-output nudge predicate
// ---------------------------------------------------------------------------
//
// Pinned 2026-05-10 after a real e2e where the platform ended a turn with
// user_action_required='none' mid-Stage 4 — UI froze with no buttons or
// hint and the user thought the system was broken. The fix routes that
// state to a 'continue_nudge' UIMode that renders a one-click 继续 button.

test("isStalledMidFlow: classic Stage 4 mid-flow stall → true", () => {
  assert.equal(
    isStalledMidFlow({
      done: false,
      isLoading: false,
      messageCount: 8,
      userActionRequired: "none",
      isFinal: false,
      baseUiMode: "none",
    }),
    true,
  );
});

test("isStalledMidFlow: workflow done → false (no nudge after final_report)", () => {
  assert.equal(
    isStalledMidFlow({
      done: true,
      isLoading: false,
      messageCount: 16,
      userActionRequired: "none",
      isFinal: true,
      baseUiMode: "none",
    }),
    false,
  );
});

test("isStalledMidFlow: in-flight stream → false (don't nudge mid-turn)", () => {
  assert.equal(
    isStalledMidFlow({
      done: false,
      isLoading: true,
      messageCount: 4,
      userActionRequired: "none",
      isFinal: false,
      baseUiMode: "none",
    }),
    false,
  );
});

test("isStalledMidFlow: empty session (landing) → false", () => {
  assert.equal(
    isStalledMidFlow({
      done: false,
      isLoading: false,
      messageCount: 0,
      userActionRequired: "none",
      isFinal: false,
      baseUiMode: "none",
    }),
    false,
  );
});

test("isStalledMidFlow: real gate present (confirm) → false (don't override)", () => {
  // baseUiMode==='confirm' means resolveUIMode found a real gate;
  // 'none' override would clobber the real action affordance.
  assert.equal(
    isStalledMidFlow({
      done: false,
      isLoading: false,
      messageCount: 6,
      userActionRequired: "confirm",
      isFinal: false,
      baseUiMode: "confirm",
    }),
    false,
  );
});

test("isStalledMidFlow: is_final true (workflow synthesizing final) → false", () => {
  // Some platform turns mark is_final=true before done flips — at that
  // point the user shouldn't nudge; the platform is closing out.
  assert.equal(
    isStalledMidFlow({
      done: false,
      isLoading: false,
      messageCount: 12,
      userActionRequired: "none",
      isFinal: true,
      baseUiMode: "none",
    }),
    false,
  );
});

test("isStalledMidFlow: undefined user_action_required (missing field) → true", () => {
  // Defensive: if backend doesn't include the field at all (null
  // session_state path), default to 'none' — the same stall condition.
  assert.equal(
    isStalledMidFlow({
      done: false,
      isLoading: false,
      messageCount: 5,
      userActionRequired: undefined,
      isFinal: undefined,
      baseUiMode: "none",
    }),
    true,
  );
});

// ---------------------------------------------------------------------------
// extractHeadings — markdown TOC builder
// ---------------------------------------------------------------------------

test("extractHeadings: levels 1-3 captured, level 4+ ignored", () => {
  const got = extractHeadings("# Title\n## Section\n### Sub\n#### Skipped");
  assert.equal(got.length, 3);
  assert.deepEqual(
    got.map((h) => h.level),
    [1, 2, 3],
  );
});

test("extractHeadings: id is slugified from text", () => {
  const got = extractHeadings("# Hello World");
  assert.equal(got[0].id, "hello-world");
});

test("extractHeadings: chinese text preserved in id", () => {
  const got = extractHeadings("# 中文 标题");
  assert.equal(got[0].text, "中文 标题");
  assert.match(got[0].id, /中文/);
});

test("extractHeadings: ignores text inside code blocks would be a known limitation (raw line scan)", () => {
  // Documents the regex-based scanner's limitation: "# heading" inside a
  // ```fenced``` block is still picked up. If a future TOC bug surfaces,
  // this test pins the existing behaviour so the fix is intentional.
  const got = extractHeadings("```\n# inside code\n```");
  assert.equal(got.length, 1);
});

test("extractHeadings: rejects leading whitespace before #", () => {
  // The regex anchors at ``^(#{1,3})`` with no allowance for indent.
  assert.deepEqual(extractHeadings("  # not a heading"), []);
});

test("extractHeadings: non-CJK non-Latin chars collapse to empty id (latent issue)", () => {
  // ``[^\w一-龥]+`` only protects ASCII word chars + CJK. Cyrillic /
  // Korean / Arabic etc. all collapse to dashes which then get stripped.
  // If the TOC ever needs broader Unicode, widen the keep-set in
  // ``extractHeadings``.
  const got = extractHeadings("# Привет мир");
  assert.equal(got.length, 1);
  assert.equal(got[0].text, "Привет мир");
  assert.equal(got[0].id, "");
});

// ---------------------------------------------------------------------------
// sortResourcesForDisplay — final pinned first, stable within group
// ---------------------------------------------------------------------------

test("sortResourcesForDisplay: pins final ahead of intermediate", () => {
  const got = sortResourcesForDisplay([
    { role: "intermediate", filename: "a.html" },
    { role: "final", filename: "report.html" },
  ]);
  assert.deepEqual(
    got.map((r) => r.filename),
    ["report.html", "a.html"],
  );
});

test("sortResourcesForDisplay: stable within each group (preserves capture order)", () => {
  const got = sortResourcesForDisplay([
    { role: "final", filename: "final_report.md" },
    { role: "intermediate", filename: "product.html" },
    { role: "final", filename: "report.html" },
    { role: "intermediate", filename: "concept.html" },
  ]);
  // finals keep their relative order, then intermediates keep theirs
  assert.deepEqual(
    got.map((r) => r.filename),
    ["final_report.md", "report.html", "product.html", "concept.html"],
  );
});

test("sortResourcesForDisplay: does not mutate the input array", () => {
  const input = [
    { role: "intermediate", filename: "a.html" },
    { role: "final", filename: "b.html" },
  ];
  sortResourcesForDisplay(input);
  assert.equal(input[0].filename, "a.html"); // original order intact
});

test("sortResourcesForDisplay: legacy roles (artifact/attachment) sort after final", () => {
  const got = sortResourcesForDisplay([
    { role: "artifact", filename: "legacy.md" },
    { role: "final", filename: "report.html" },
  ]);
  assert.deepEqual(
    got.map((r) => r.filename),
    ["report.html", "legacy.md"],
  );
});
