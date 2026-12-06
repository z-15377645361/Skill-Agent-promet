/**
 * Critical-flow E2E with a fully mocked backend (Playwright page.route).
 *
 * Unlike smoke.spec.ts (which drives the live stack + a real LLM turn and is
 * the authoritative test for live SSE streaming), these tests stub every
 * ``/be/**`` call, so they're deterministic and need no backend, SSO, or
 * model. They pin the flows the live smoke can't reliably exercise:
 *
 *   1. Authenticated boot renders the landing screen.
 *   2. A 401 from /sso/auth/me redirects the user to the SSO login page.
 *   3. An unreachable backend renders the friendly retry screen
 *      (<BackendUnreachable>) instead of a misleadingly-empty SPA shell.
 *   4. Opening a session renders its assistant transcript.
 *
 * Note on SSE: the SPA's stream is long-lived, but Playwright's route.fulfill
 * delivers a closed body, which races the EventSource reconnect/teardown
 * lifecycle — unreliable to assert against. Live streaming is therefore left
 * to smoke.spec.ts (real backend); here we assert transcript rendering, which
 * is the deterministic half of "a reply shows up in the chat".
 *
 * The dev server is started by playwright.config.ts with
 * VITE_DATAVIBE_API_BASE_URL=/be, so the SPA issues same-origin /be/* calls
 * that page.route intercepts without CORS friction.
 */

import { test, expect, type Route } from '@playwright/test';

const USER = {
  user_id: 1,
  scopes: ['datavibe'],
  expires_in: 3600,
  nickname: 'E2E Tester',
  avatar: null,
  has_access: true,
  credit_used_percentage: 12,
};

const json = (route: Route, body: unknown, status = 200) =>
  route.fulfill({
    status,
    contentType: 'application/json',
    body: JSON.stringify(body),
  });

test.describe('critical flows / mocked backend', () => {
  test('authenticated boot renders the landing screen', async ({ page }) => {
    await page.route('**/be/sso/auth/me', (route) => json(route, USER));
    await page.route('**/be/api/sessions**', (route) =>
      json(route, { sessions: [], next_cursor: null }),
    );

    await page.goto('/', { waitUntil: 'domcontentloaded' });

    await expect(page.getByRole('textbox', { name: '研究主题输入框' })).toBeVisible();
    await expect(page.getByRole('button', { name: '启动研究' })).toBeDisabled();
  });

  test('401 from /sso/auth/me redirects to the SSO login page', async ({ page }) => {
    await page.route('**/be/sso/auth/me', (route) =>
      json(route, { detail: '缺少 access token' }, 401),
    );
    // Refresh also fails → the client falls through to the login redirect.
    await page.route('**/be/sso/auth/refresh', (route) =>
      json(route, { detail: 'refresh_token 无效' }, 401),
    );
    // Stub the SSO login target so the redirect navigation resolves.
    await page.route('**/be/sso/auth/login**', (route) =>
      route.fulfill({ status: 200, contentType: 'text/html', body: '<h1>SSO LOGIN STUB</h1>' }),
    );

    await page.goto('/', { waitUntil: 'domcontentloaded' });

    await page.waitForURL('**/be/sso/auth/login**');
    await expect(page.getByText('SSO LOGIN STUB')).toBeVisible();
  });

  test('unreachable backend shows the friendly retry screen', async ({ page }) => {
    // Network-level failure → BackendUnreachableError → <BackendUnreachable>.
    await page.route('**/be/sso/auth/me', (route) => route.abort('failed'));

    await page.goto('/', { waitUntil: 'domcontentloaded' });

    await expect(page.getByText('服务暂时无法访问')).toBeVisible();
    await expect(page.getByRole('button', { name: '立即重试' })).toBeVisible();
  });

  test('opening a session renders its assistant transcript', async ({ page }) => {
    const SESSION_ID = 's-e2e-1';
    const REPLY = 'MOCKED ASSISTANT REPLY';
    const session = {
      session_id: SESSION_ID,
      title: 'Completed session',
      topic: 'mock topic',
      created_at: '2026-06-07T00:00:00Z',
      updated_at: '2026-06-07T00:00:01Z',
      done: true,
      user_confirmed_done: true,
      session_state: null,
      messages: [
        { role: 'user', content: 'hi', timestamp: '2026-06-07T00:00:00Z' },
        { role: 'assistant', content: REPLY, timestamp: '2026-06-07T00:00:01Z' },
      ],
      resources: [],
    };
    // List omits messages/resources (matches the backend's N+1 fix); the
    // single-session GET below is what populates the transcript.
    const listRow = { ...session, messages: [], resources: [] };

    await page.route('**/be/sso/auth/me', (route) => json(route, USER));
    await page.route('**/be/api/sessions', (route) =>
      json(route, { sessions: [listRow], next_cursor: null }),
    );
    await page.route('**/be/api/sessions?*', (route) =>
      json(route, { sessions: [listRow], next_cursor: null }),
    );
    await page.route(`**/be/api/sessions/${SESSION_ID}`, (route) => json(route, session));
    await page.route(`**/be/api/sessions/${SESSION_ID}/resources`, (route) =>
      json(route, { resources: [] }),
    );

    await page.goto('/', { waitUntil: 'domcontentloaded' });

    // Open the session from the sidebar; its transcript (incl. the assistant
    // reply) must render. done + user_confirmed_done means no live SSE attach.
    await page.getByText('Completed session').first().click();
    await expect(page.getByText(REPLY).first()).toBeVisible({ timeout: 10_000 });
  });
});
