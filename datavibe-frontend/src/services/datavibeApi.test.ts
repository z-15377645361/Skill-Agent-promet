/**
 * Tests for datavibeApi.connectSSE — focused on the streaming event types
 * added per STREAMING-CONTRACT.md (`phase`, `text_delta`, `tool_call`,
 * `tool_result`). Existing event names (`session_state`, `message`, `done`,
 * `waiting`, `resources`, `error`, `run_id`, `ping`) are smoke-tested too so
 * the dispatcher refactor doesn't drop them.
 *
 * `EventSource` is not present in the Node test runner, so we install a
 * minimal mock that exposes `addEventListener`/`onerror`/`close` plus a test
 * helper for emitting named events.
 */

import test from "node:test";
import assert from "node:assert/strict";

type Listener = (ev: { data: string }) => void;

class MockEventSource {
  static instances: MockEventSource[] = [];
  url: string;
  listeners: Map<string, Listener[]> = new Map();
  onopen: (() => void) | null = null;
  onerror: ((err: Event) => void) | null = null;
  closed = false;

  constructor(url: string) {
    this.url = url;
    MockEventSource.instances.push(this);
  }

  addEventListener(name: string, fn: Listener) {
    const arr = this.listeners.get(name) ?? [];
    arr.push(fn);
    this.listeners.set(name, arr);
  }

  emit(name: string, data: unknown) {
    const payload = typeof data === "string" ? data : JSON.stringify(data);
    for (const fn of this.listeners.get(name) ?? []) fn({ data: payload });
  }

  close() {
    this.closed = true;
  }
}

// Install the mock on globalThis BEFORE importing the module under test.
(globalThis as unknown as { EventSource: typeof MockEventSource }).EventSource = MockEventSource;

const { datavibeApi } = await import("./datavibeApi.ts");

const collectFromMain = () => {
  MockEventSource.instances.length = 0;
  const events: Array<{ event: string; data: unknown }> = [];
  const cleanup = datavibeApi.connectSSE("sess-1", (e) => events.push(e));
  const es = MockEventSource.instances.at(-1)!;
  return { events, es, cleanup };
};

test("connectSSE forwards phase events with normalized data", () => {
  const { events, es, cleanup } = collectFromMain();
  es.emit("phase", { phase: "thinking", label: "正在沉思" });
  es.emit("phase", { phase: "tool_use" });
  cleanup();

  assert.equal(events.length, 2);
  assert.deepEqual(events[0], { event: "phase", data: { phase: "thinking", label: "正在沉思" } });
  assert.deepEqual(events[1], { event: "phase", data: { phase: "tool_use" } });
});

test("connectSSE forwards text_delta events as typewriter chunks", () => {
  const { events, es, cleanup } = collectFromMain();
  es.emit("text_delta", { delta: "Hello" });
  es.emit("text_delta", { delta: " world" });
  cleanup();

  assert.equal(events.length, 2);
  assert.equal((events[0].data as { delta: string }).delta, "Hello");
  assert.equal((events[1].data as { delta: string }).delta, " world");
});

test("connectSSE forwards tool_call and tool_result events", () => {
  const { events, es, cleanup } = collectFromMain();
  es.emit("tool_call", { name: "WebSearch", input_preview: "q=foo" });
  es.emit("tool_result", { name: "WebSearch", len: 1234, is_error: false });
  cleanup();

  assert.equal(events.length, 2);
  assert.equal(events[0].event, "tool_call");
  assert.equal((events[0].data as { name: string }).name, "WebSearch");
  assert.equal(events[1].event, "tool_result");
  assert.equal((events[1].data as { len: number }).len, 1234);
  assert.equal((events[1].data as { is_error: boolean }).is_error, false);
});

test("connectSSE forwards heartbeat events with phase + label for placeholder rotation", () => {
  const { events, es, cleanup } = collectFromMain();
  es.emit("heartbeat", { elapsed_ms: 1000, phase: "thinking", label: "正在沉思" });
  es.emit("heartbeat", { elapsed_ms: 2000, phase: "tool_use", label: "调用工具" });
  cleanup();

  assert.equal(events.length, 2);
  assert.equal(events[0].event, "heartbeat");
  assert.deepEqual(events[0].data, { elapsed_ms: 1000, phase: "thinking", label: "正在沉思" });
  assert.equal((events[1].data as { label: string }).label, "调用工具");
});

test("connectSSE still forwards legacy events (session_state, message, done, resources)", () => {
  const { events, es, cleanup } = collectFromMain();
  es.emit("session_state", { stage_id: "stage_1", status: "in_progress" });
  es.emit("message", { role: "assistant", content: "final summary" });
  es.emit("resources", {
    resources: [
      { resource_id: "r1", role: "artifact", filename: "r.html", media_type: "text/html" },
    ],
  });
  es.emit("done", { done: true });
  cleanup();

  assert.deepEqual(
    events.map((e) => e.event),
    ["session_state", "message", "resources", "done"],
  );
});

test("connectSSE skips events with empty / null payloads instead of throwing", () => {
  const { events, es, cleanup } = collectFromMain();
  es.emit("text_delta", ""); // empty string
  es.emit("text_delta", "null"); // literal null
  es.emit("text_delta", "undefined"); // literal undefined string
  es.emit("text_delta", { delta: "x" });
  cleanup();

  // Only the well-formed event should be dispatched.
  assert.equal(events.length, 1);
  assert.equal((events[0].data as { delta: string }).delta, "x");
});

test("connectSSE skips non-object data (string/number/array)", () => {
  const { events, es, cleanup } = collectFromMain();
  es.emit("phase", '"plain string"'); // valid JSON, but not an object
  es.emit("phase", "42");
  es.emit("phase", "[1,2]");
  es.emit("phase", { phase: "text" });
  cleanup();

  assert.equal(events.length, 1);
  assert.deepEqual(events[0].data, { phase: "text" });
});

test("connectSSE cleanup closes the underlying EventSource", () => {
  const { es, cleanup } = collectFromMain();
  assert.equal(es.closed, false);
  cleanup();
  assert.equal(es.closed, true);
});

test("streamThinking opens the /thinking endpoint and forwards thinking_delta + done", () => {
  MockEventSource.instances.length = 0;
  const events: Array<{ event: string; data: unknown }> = [];
  const cleanup = datavibeApi.streamThinking("sess-9", (e) => events.push(e));
  const es = MockEventSource.instances.at(-1)!;

  // URL should hit the sidecar path.
  assert.match(es.url, /\/api\/sessions\/sess-9\/thinking$/);

  es.emit("thinking_delta", { delta: "Considering options…" });
  es.emit("thinking_delta", { delta: " more thought" });
  es.emit("done", {});
  cleanup();

  assert.equal(events.length, 3);
  assert.equal(events[0].event, "thinking_delta");
  assert.equal((events[0].data as { delta: string }).delta, "Considering options…");
  assert.equal(events[2].event, "done");
  assert.equal(es.closed, true);
});

test("streamThinking surfaces error events from the sidecar", () => {
  MockEventSource.instances.length = 0;
  const events: Array<{ event: string; data: unknown }> = [];
  const cleanup = datavibeApi.streamThinking("sess-err", (e) => events.push(e));
  const es = MockEventSource.instances.at(-1)!;

  es.emit("error", { error: "sidecar disabled", code: "SIDECAR_DISABLED" });
  cleanup();

  assert.equal(events.length, 1);
  assert.equal(events[0].event, "error");
  assert.equal((events[0].data as { error: string }).error, "sidecar disabled");
});

// ---------------------------------------------------------------------------
// HTTP error class dispatch — 429 / 503 produce typed errors so callers can
// route them to a toast instead of the generic in-page error chip.
// ---------------------------------------------------------------------------

const {
  RateLimitedError,
  ServiceUnavailableError,
  UnauthenticatedError,
  ConflictError,
  StaleMessagesError,
  SessionExpiredError,
  ResponseValidationError,
} = await import("./datavibeApi.ts");

const installFetchStub = (
  status: number,
  body: unknown,
  headers: Record<string, string> = {},
): void => {
  (globalThis as { fetch?: unknown }).fetch = async () => ({
    ok: status >= 200 && status < 300,
    status,
    headers: {
      get: (name: string) => headers[name.toLowerCase()] ?? headers[name] ?? null,
    },
    async json() {
      return body;
    },
    async text() {
      return JSON.stringify(body);
    },
  });
};

test("429 with Retry-After produces a RateLimitedError carrying the window", async () => {
  installFetchStub(
    429,
    { detail: "Rate limit exceeded — retry in 7s" },
    {
      "retry-after": "7",
    },
  );
  await assert.rejects(
    () => datavibeApi.listSessions(),
    (err: unknown) => {
      // narrow via instanceof so the property access type-checks under
      // tsc; pulling the class name out as a type alias would force a
      // duplicate import.
      if (!(err instanceof RateLimitedError)) {
        assert.fail(`expected RateLimitedError, got ${(err as Error)?.name}`);
      }
      assert.equal(err.retryAfterSeconds, 7);
      assert.match(err.message, /Rate limit exceeded/);
      return true;
    },
  );
});

test("429 without a parseable Retry-After header falls back to the 60s window", async () => {
  // Limiter window is 60s — falling back to that prevents the toast
  // from auto-dismissing prematurely.
  installFetchStub(429, { detail: "Rate limited" }, {});
  await assert.rejects(
    () => datavibeApi.listSessions(),
    (err: unknown) => {
      if (!(err instanceof RateLimitedError)) {
        assert.fail("expected RateLimitedError");
      }
      assert.equal(err.retryAfterSeconds, 60);
      return true;
    },
  );
});

test("503 produces a ServiceUnavailableError, not a 401-style redirect", async () => {
  // SSO transport-class outage — must NOT bounce the user to /sso/auth/login.
  installFetchStub(503, { detail: "SSO temporarily unavailable" });
  await assert.rejects(
    () => datavibeApi.listSessions(),
    (err: unknown) => {
      if (!(err instanceof ServiceUnavailableError)) {
        assert.fail("expected ServiceUnavailableError");
      }
      assert.ok(!(err instanceof UnauthenticatedError), "must not 401");
      assert.match(err.message, /SSO temporarily unavailable/);
      return true;
    },
  );
});

test("409 with structured stale_messages detail produces a StaleMessagesError", async () => {
  // The stale-view guard: the client sent against a transcript that had
  // advanced (a missed reply). Must route to refetch-and-restore, NOT the
  // in-flight "please wait" conflict.
  installFetchStub(409, {
    detail: { code: "stale_messages", message: "刚收到新回复，请确认后再发送。" },
  });
  await assert.rejects(
    () => datavibeApi.listSessions(),
    (err: unknown) => {
      if (!(err instanceof StaleMessagesError)) {
        assert.fail(`expected StaleMessagesError, got ${(err as Error)?.name}`);
      }
      assert.ok(!(err instanceof ConflictError), "must NOT be the in-flight conflict");
      assert.match(err.message, /刚收到新回复/);
      return true;
    },
  );
});

test("410 with structured platform_session_expired detail produces a SessionExpiredError", async () => {
  // The platform TTL-evicted the session; the conversation can't continue.
  // Must route to the "start a new conversation" path, not a generic error.
  installFetchStub(410, {
    detail: {
      code: "platform_session_expired",
      message: "此会话已过期（服务端闲置超时已被清理），无法继续。请新建会话重新开始。",
    },
  });
  await assert.rejects(
    () => datavibeApi.listSessions(),
    (err: unknown) => {
      if (!(err instanceof SessionExpiredError)) {
        assert.fail(`expected SessionExpiredError, got ${(err as Error)?.name}`);
      }
      assert.match(err.message, /过期/);
      return true;
    },
  );
});

test("410 with string detail (e.g. expired share link) is NOT a SessionExpiredError", async () => {
  // Other 410s carry a string detail and must fall through to generic handling
  // — keying on the code is what keeps share-link expiry out of this branch.
  installFetchStub(410, { detail: "Share link has expired" });
  await assert.rejects(
    () => datavibeApi.listSessions(),
    (err: unknown) => {
      assert.ok(!(err instanceof SessionExpiredError), "must NOT be session-expired");
      assert.match((err as Error).message, /Share link has expired/);
      return true;
    },
  );
});

test("409 with string detail produces the in-flight ConflictError (not stale)", async () => {
  installFetchStub(409, { detail: "上一条消息还在处理中，请等待完成后再发送。" });
  await assert.rejects(
    () => datavibeApi.listSessions(),
    (err: unknown) => {
      if (!(err instanceof ConflictError)) {
        assert.fail(`expected ConflictError, got ${(err as Error)?.name}`);
      }
      assert.ok(!(err instanceof StaleMessagesError), "must NOT be stale");
      return true;
    },
  );
});

// ---------------------------------------------------------------------------
// Runtime response validation — request() parses success bodies through a Zod
// schema so backend contract drift fails loud at the network boundary instead
// of crashing deep in the UI on an undefined access.
// ---------------------------------------------------------------------------

test("a schema-valid success body parses through and is returned", async () => {
  installFetchStub(200, {
    sessions: [],
    next_cursor: null,
  });
  const result = await datavibeApi.listSessions();
  assert.deepEqual(result.sessions, []);
  assert.equal(result.next_cursor, null);
});

test("a success body with a wrong field type throws ResponseValidationError", async () => {
  // Backend contract drift: next_cursor must be string|null, not a number.
  installFetchStub(200, {
    sessions: [],
    next_cursor: 42,
  });
  await assert.rejects(
    () => datavibeApi.listSessions(),
    (err: unknown) => {
      if (!(err instanceof ResponseValidationError)) {
        assert.fail(`expected ResponseValidationError, got ${(err as Error)?.name}`);
      }
      assert.ok(err.issues.length > 0, "carries the Zod issues for telemetry");
      return true;
    },
  );
});

test("non-JSON 4xx still throws a generic Error with a fallback message", async () => {
  // Edge case: backend or proxy returns HTML / empty body. We still
  // need to throw something the caller can render — fallback message
  // is human-readable instead of a raw "Request failed".
  (globalThis as { fetch?: unknown }).fetch = async () => ({
    ok: false,
    status: 500,
    headers: { get: () => null },
    async json() {
      throw new Error("not json");
    },
    async text() {
      return "<html>500</html>";
    },
  });
  await assert.rejects(
    () => datavibeApi.listSessions(),
    (err: unknown) => {
      assert.ok(err instanceof Error);
      assert.ok(!(err instanceof RateLimitedError));
      assert.ok(!(err instanceof ServiceUnavailableError));
      assert.match(err.message, /HTTP 500/);
      return true;
    },
  );
});
