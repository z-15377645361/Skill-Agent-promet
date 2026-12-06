/**
 * Silent token-refresh tests for ``datavibeApi``.
 *
 * Covers the four behaviours users care about:
 *   1. fetch wrapper: 401 → ``POST /sso/auth/refresh`` → retry succeeds → caller
 *      gets the original response unaware. No page reload, no SSE drop.
 *   2. fetch wrapper: 401 → refresh fails (refresh_token also expired) →
 *      fall back to the existing hard-navigate-to-login flow.
 *   3. Concurrent 401s share a single refresh call (in-flight singleton).
 *      Without this, N parallel requests after cookie expiry fan out into
 *      N refresh calls; an SSO with one-time-use refresh tokens would
 *      revoke all but the first.
 *   4. SSE: first ``onerror`` of a connection lifecycle triggers refresh
 *      before scheduling reconnect. A long-running stream survives the
 *      ~1h access-token expiry without manifesting as "connection lost".
 *
 * No real DOM here — test runner is Node + ``--experimental-strip-types``.
 * We install minimal globals (fetch, window.location, EventSource) before
 * importing the module under test.
 */

import test from "node:test";
import assert from "node:assert/strict";

// ---------------------------------------------------------------------------
// fetch mock
// ---------------------------------------------------------------------------

type FetchCall = { url: string; init: RequestInit | undefined };
type ResponseFactory = (call: FetchCall) => Response;

let fetchCalls: FetchCall[] = [];
let fetchHandler: ResponseFactory = () => new Response(null, { status: 500 });

(globalThis as { fetch: typeof fetch }).fetch = (input: RequestInfo | URL, init?: RequestInit) => {
  const url = typeof input === "string" ? input : input.toString();
  const call = { url, init };
  fetchCalls.push(call);
  return Promise.resolve(fetchHandler(call));
};

// window.location.href is the redirect target the API sets when refresh
// also fails. The tests need to observe that setter without actually
// navigating. Capturing into a string lets us assert "did or didn't redirect".
let lastRedirect: string | null = null;
(globalThis as { window: { location: { href: string } } }).window = {
  location: {
    get href() {
      return "";
    },
    set href(value: string) {
      lastRedirect = value;
    },
  },
};

// ---------------------------------------------------------------------------
// EventSource mock (reused for SSE test)
// ---------------------------------------------------------------------------

class MockEventSource {
  static instances: MockEventSource[] = [];
  url: string;
  readyState = 0;
  onopen: (() => void) | null = null;
  onerror: ((err: Event) => void) | null = null;
  closed = false;
  listeners: Map<string, ((ev: { data: string }) => void)[]> = new Map();

  constructor(url: string) {
    this.url = url;
    MockEventSource.instances.push(this);
  }

  addEventListener(name: string, fn: (ev: { data: string }) => void) {
    const arr = this.listeners.get(name) ?? [];
    arr.push(fn);
    this.listeners.set(name, arr);
  }

  close() {
    this.closed = true;
    this.readyState = 2;
  }

  // Test helpers
  triggerOpen() {
    this.readyState = 1;
    this.onopen?.();
  }

  triggerError() {
    this.readyState = 2;
    this.onerror?.(new Event("error"));
  }
}

(globalThis as unknown as { EventSource: typeof MockEventSource }).EventSource = MockEventSource;
// EventSource.OPEN is checked by the stall watchdog
(MockEventSource as unknown as { OPEN: number }).OPEN = 1;

// ---------------------------------------------------------------------------
// Module under test
// ---------------------------------------------------------------------------

const { datavibeApi, UnauthenticatedError, DEFAULT_BASE_URL } = await import("./datavibeApi.ts");

const BASE = DEFAULT_BASE_URL;

// Reset all module-level state between tests. We cannot reset the
// ``_redirecting`` / ``_refreshInFlight`` singletons directly (they're
// closure-private), but ``lastRedirect = null`` + clearing fetch state
// is enough for tests not to interfere — ``_refreshInFlight`` resolves
// inside each test before the next one starts.
function resetMocks() {
  fetchCalls = [];
  lastRedirect = null;
  MockEventSource.instances.length = 0;
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

// ---------------------------------------------------------------------------
// 1. 401 → refresh → retry → success
// ---------------------------------------------------------------------------

test("request: 401 triggers silent refresh and retries; caller sees original success", async () => {
  resetMocks();
  let firstAttempt = true;

  fetchHandler = (call) => {
    if (call.url === `${BASE}/sso/auth/refresh`) {
      assert.equal(call.init?.method, "POST");
      return new Response(null, { status: 204 });
    }
    if (call.url === `${BASE}/sso/auth/me`) {
      if (firstAttempt) {
        firstAttempt = false;
        return jsonResponse({ detail: "缺少 access token" }, 401);
      }
      // Full /sso/auth/me shape — must satisfy CurrentUserSchema now that
      // request() validates responses at runtime.
      return jsonResponse({
        user_id: 1001,
        scopes: [],
        expires_in: 3600,
        nickname: "tester",
        avatar: null,
      });
    }
    return new Response(null, { status: 500 });
  };

  const user = await datavibeApi.getCurrentUser();
  assert.equal((user as { user_id: number }).user_id, 1001);
  // Exactly: 1× failed /sso/auth/me, 1× /sso/auth/refresh, 1× retried /sso/auth/me
  assert.equal(fetchCalls.length, 3);
  assert.equal(fetchCalls[0].url, `${BASE}/sso/auth/me`);
  assert.equal(fetchCalls[1].url, `${BASE}/sso/auth/refresh`);
  assert.equal(fetchCalls[2].url, `${BASE}/sso/auth/me`);
  // No redirect — user never knew
  assert.equal(lastRedirect, null);
});

// ---------------------------------------------------------------------------
// 2. Concurrent 401s share a single refresh call
// ---------------------------------------------------------------------------
//
// NOTE on test ordering: the redirect-failure case (case 4 below) sets
// the module-level ``_redirecting`` flag to true and there's no closure
// reset for it (production never needs one — the page is about to
// unload). Cases 2-3 must run BEFORE case 4 so they see a clean slate.

test("request: parallel 401s coalesce to ONE /sso/auth/refresh call", async () => {
  resetMocks();
  const attempts: Record<string, number> = {};

  fetchHandler = (call) => {
    if (call.url === `${BASE}/sso/auth/refresh`) {
      attempts.refresh = (attempts.refresh ?? 0) + 1;
      return new Response(null, { status: 204 });
    }
    // /api/sessions returns 401 on first attempt, 200 on second
    attempts[call.url] = (attempts[call.url] ?? 0) + 1;
    if (attempts[call.url] === 1) {
      return jsonResponse({ detail: "缺少 access token" }, 401);
    }
    return jsonResponse({ sessions: [], next_cursor: null });
  };

  // Fire 4 parallel requests, all of which will 401
  const results = await Promise.all([
    datavibeApi.listSessions(),
    datavibeApi.listSessions(),
    datavibeApi.listSessions(),
    datavibeApi.listSessions(),
  ]);

  // Each got a successful retry
  for (const r of results) {
    assert.deepEqual(r.sessions, []);
  }
  // Critical: only ONE refresh call across 4 concurrent 401s.
  // Without the singleton, this would be 4× refresh — which an SSO with
  // one-time-use refresh tokens would punish by revoking the user's
  // entire session.
  assert.equal(attempts.refresh, 1);
  assert.equal(lastRedirect, null);
});

// ---------------------------------------------------------------------------
// 3. SSE first failure triggers silent refresh + immediate reconnect
// ---------------------------------------------------------------------------

test("SSE: first transport_error triggers silent refresh and reconnects without backoff", async () => {
  resetMocks();
  fetchHandler = (call) => {
    if (call.url === `${BASE}/sso/auth/refresh`) {
      return new Response(null, { status: 204 });
    }
    return new Response(null, { status: 500 });
  };

  const cleanup = datavibeApi.connectSSE("sess-X", () => {
    /* drop */
  });
  // First ES instance opens, then errors out (simulates cookie expiry)
  assert.equal(MockEventSource.instances.length, 1);
  const first = MockEventSource.instances[0];
  first.triggerOpen();
  first.triggerError();

  // Wait two microtask cycles for the async refresh + setTimeout(0) chain
  await new Promise((r) => setTimeout(r, 10));

  // Exactly one /sso/auth/refresh call happened
  const refreshCalls = fetchCalls.filter((c) => c.url === `${BASE}/sso/auth/refresh`);
  assert.equal(refreshCalls.length, 1);

  // A second EventSource has been opened (reconnect after refresh)
  assert.equal(MockEventSource.instances.length, 2);
  assert.equal(first.closed, true);

  cleanup();
});

// ---------------------------------------------------------------------------
// 4. 401 → refresh fails → redirect to login (RUN LAST — sets _redirecting)
// ---------------------------------------------------------------------------

test("request: refresh failure falls through to redirectToLogin + UnauthenticatedError", async () => {
  resetMocks();

  fetchHandler = (call) => {
    if (call.url === `${BASE}/sso/auth/refresh`) {
      // SSO says the refresh_token has also expired (>30d inactive)
      return jsonResponse({ detail: "refresh_token 无效或已过期" }, 401);
    }
    if (call.url === `${BASE}/sso/auth/me`) {
      return jsonResponse({ detail: "缺少 access token" }, 401);
    }
    return new Response(null, { status: 500 });
  };

  await assert.rejects(
    () => datavibeApi.getCurrentUser(),
    (err: Error) => err instanceof UnauthenticatedError,
  );
  // 1× /sso/auth/me (401), 1× /sso/auth/refresh (401), then redirect (no second /sso/auth/me)
  assert.equal(fetchCalls.length, 2);
  assert.equal(fetchCalls[0].url, `${BASE}/sso/auth/me`);
  assert.equal(fetchCalls[1].url, `${BASE}/sso/auth/refresh`);
  // Redirect URL captures the original page in ?next so SSO bounces back
  assert.ok(lastRedirect && lastRedirect.startsWith(`${BASE}/sso/auth/login?next=`));
});
