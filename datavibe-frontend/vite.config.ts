import path from 'path';
import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// `base` controls the public path prefix Vite bakes into every emitted
// `index.html` asset reference. We drive it from `VITE_PUBLIC_BASE` at
// build time so the same source ships to all topologies:
//
//   '/'     — root mount (dev default; topology B / C in docs/DEPLOY.md)
//   '/fe/'  — path-prefixed mount (topology A, recommended prod)
//
// With `base: '/fe/'`, `index.html` carries `<script src="/fe/assets/…">`
// and `<link href="/fe/favicon.svg">`. nginx only owns the `/fe/` and
// `/be/` prefixes — never collides with other apps on the same host.
//
// Trailing slash matters: Vite normalises `/fe` to `/fe/` internally
// but emitting an explicit trailing slash keeps log greps unambiguous.
const PUBLIC_BASE = process.env.VITE_PUBLIC_BASE || '/';

export default defineConfig({
  base: PUBLIC_BASE,
  server: {
    port: 3000,
    host: '0.0.0.0',
    // macOS fsevents occasionally drops events under rapid serial saves
    // (observed 2026-05-12: a tight Edit-tool sequence on .ts files
    // failed to trigger HMR until ``touch`` poked the file). Falling
    // back to polling adds a few ms of detection latency but never
    // misses a write. ~250 ms is fast enough for human-perceptible HMR
    // without burning CPU. Override via VITE_NO_WATCH_POLL=1 to restore
    // native fsevents when running with a known-good editor.
    watch: process.env.VITE_NO_WATCH_POLL
      ? undefined
      : {
          usePolling: true,
          interval: 250,
        },
    // Vite 6 added a default host-header allowlist that 403s unknown
    // hosts (DNS rebinding mitigation). The dev server sits behind an
    // nginx reverse-proxy that rewrites the public hostname (e.g.
    // ``datavibe.aquria-dev.cn`` → ``127.0.0.1:3000``); without the
    // explicit allowance, every proxied request lands on the block
    // page. Production is a built bundle served by nginx directly, so
    // this dev-only setting has no prod impact.
    allowedHosts: true,
    // When the dev server runs behind a reverse-proxy (e.g. local nginx
    // rewriting `http://datavibe.aquria-dev.cn/fe/` → `127.0.0.1:3000`),
    // the HMR WebSocket the client opens must point at the public host
    // and port — not the dev server's own. Set `VITE_HMR_HOST` to opt
    // in; default behaviour (direct `localhost:3000` access) unchanged.
    hmr: process.env.VITE_HMR_HOST
      ? {
          protocol: process.env.VITE_HMR_PROTOCOL || 'ws',
          host: process.env.VITE_HMR_HOST,
          clientPort: Number(process.env.VITE_HMR_CLIENT_PORT || '80'),
        }
      : undefined,
  },
  plugins: [react()],
  build: {
    // `'hidden'` emits .map files alongside the bundle but does NOT
    // append the `//# sourceMappingURL=...` comment. So a public
    // visitor's DevTools can't auto-fetch them — they exist only for
    // off-band symbolication (via `client_logs.py` errors that we
    // map server-side, or for an operator running symbolication
    // tools manually).
    //
    // The release workflow (.github/workflows/release.yml) packages
    // `*.map` files into a *separate* tarball and uploads it as a
    // distinct release asset; `deploy.sh` only pulls the main tarball
    // so source maps never land on the public web root.
    sourcemap: 'hidden',
  },
  resolve: {
    alias: {
      // `@/foo` resolves to `src/foo` — keep this in sync with the
      // `paths` mapping in `tsconfig.json` so editor & runtime agree.
      '@': path.resolve(__dirname, 'src'),
    },
  },
});
