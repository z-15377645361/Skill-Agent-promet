/**
 * Vitest config — only for component / DOM tests.
 *
 * `npm test` (services / pure-logic suites) still uses `node:test` with
 * `--experimental-strip-types`. Vitest is added on top, with its own
 * script (`npm run test:components`), so the existing harness keeps
 * working unchanged.
 *
 * Why two test runners: services tests are dependency-free pure logic;
 * the node:test path runs in ~150 ms with no install overhead. Vitest
 * brings ~50 MB of devDeps (jsdom + react testing libs) and a slower
 * startup, so we only pay that cost where the DOM is genuinely needed.
 */

import { defineConfig } from 'vitest/config';
import react from '@vitejs/plugin-react';

export default defineConfig({
  plugins: [react()],
  test: {
    environment: 'jsdom',
    environmentOptions: {
      jsdom: {
        url: 'http://localhost/',
      },
    },
    globals: false,
    // Pull in jest-dom matchers (`toBeInTheDocument`, `toHaveTextContent`,
    // …) before each test file.
    setupFiles: ['./src/vitest/setup.ts'],
    // Component tests live next to the components they cover.
    include: ['src/**/*.test.tsx'],
    // Keep services tests on the node:test path; Vitest would rerun
    // them but with different globals which breaks the existing
    // imports (`import { test } from 'node:test'`).
    exclude: ['node_modules/**', 'dist/**', 'src/**/*.test.ts'],
    // Coverage thresholds (component tests only; services tests run via
    // node:test and are not included). Measured component coverage is ~40%,
    // so we set 30% to leave headroom and prevent regressions.
    coverage: {
      provider: 'istanbul',
      reportsDirectory: './coverage',
      reporter: ['text', 'cobertura'],
      thresholds: { lines: 30, statements: 30, functions: 30, branches: 20 },
      exclude: [
        'src/**/*.test.{ts,tsx}',
        'src/vitest/**',
        'src/main.tsx',
        '**/*.d.ts',
        '*.config.{ts,js}',
      ],
    },
  },
});
