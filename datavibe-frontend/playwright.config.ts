/**
 * Playwright config — drives the smoke E2E in `e2e/`.
 *
 * Local dev assumption: backend (`:8001`) and vite dev server (`:3000`)
 * are already running. We don't auto-start them because:
 *   - vite reuses port :3000 across the team's dev sessions
 *   - backend has its own boot ritual (uv, .env, ROOT_PATH=/be)
 *   - the e2e here is meant to be run during a "before merge / before
 *     release" check, not on every save
 *
 * If those services aren't up, the test fails fast at "browser navigated
 * to about:blank" — fix by starting them per `docs/DEPLOY.md`.
 */

import { defineConfig, devices } from '@playwright/test';

export default defineConfig({
  testDir: './e2e',
  // Smoke runs in seconds; the LLM-driven turn waits for the first
  // stage to come back. The orchestrator's Stage 1 / clarification
  // turn has been observed to take 30-80s depending on cache state +
  // upstream load (74s observed 2026-05-23 against a cold cache).
  // Bump global timeout to 180s so slow turns don't masquerade as a
  // render bug.
  timeout: 180_000,
  fullyParallel: false, // serial — backend has one in-flight turn per session
  retries: 0,
  use: {
    baseURL: process.env.PLAYWRIGHT_BASE_URL || 'http://127.0.0.1:8080/fe/',
    trace: 'retain-on-failure',
    // Most of the bugs found 2026-05-10 surfaced in console (React 19
    // boolean-attribute warning, SSE reconnect noise). Capture console
    // logs by default so failure debugging doesn't need a re-run.
    actionTimeout: 10_000,
  },
  projects: [
    // Live smoke — full stack (backend + LLM + nginx) must be up. Slow,
    // non-deterministic, run before merge/release. See header.
    {
      name: 'smoke',
      testMatch: /smoke\.spec\.ts/,
      use: {
        ...devices['Desktop Chrome'],
        baseURL: process.env.PLAYWRIGHT_BASE_URL || 'http://127.0.0.1:8080/fe/',
      },
    },
    // Critical-flow specs — fully mocked backend (page.route), no live
    // services or LLM. Deterministic + CI-friendly; driven by the auto-started
    // vite dev server below.
    {
      name: 'mocked',
      testMatch: /critical-flows\.spec\.ts/,
      use: {
        ...devices['Desktop Chrome'],
        baseURL: 'http://127.0.0.1:3100/',
      },
    },
  ],
  // Boot a throwaway vite server for the mocked project. API base is the
  // same-origin ``/be`` prefix so page.route('**/be/**') intercepts every
  // backend call without cross-origin/CORS complications. The smoke project
  // ignores this server (it targets nginx on :8080).
  webServer: {
    command: 'VITE_DATAVIBE_API_BASE_URL=/be vite --port 3100 --strictPort',
    url: 'http://127.0.0.1:3100',
    reuseExistingServer: !process.env.CI,
    timeout: 60_000,
  },
});
