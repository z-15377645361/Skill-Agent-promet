/**
 * Recover from stale dynamic-import chunks after a deploy.
 *
 * SPA bundles are content-hashed and old releases get pruned: a tab opened
 * before a deploy holds an old `index.html` referencing chunk hashes the new
 * release no longer serves. The first lazy import in that stale tab then 404s
 * ("Failed to fetch dynamically imported module") and surfaces as an
 * ErrorBoundary crash. The fix is simply to reload — the fresh index pulls the
 * current chunk graph.
 *
 * We reload at most once per cooldown window (sessionStorage timestamp) so a
 * genuinely persistent failure (offline, a truly missing chunk) can't loop the
 * page; after the cooldown the real error is allowed to surface.
 */

const RELOAD_TS_KEY = "datavibe:chunk-reload-ts";
const COOLDOWN_MS = 15_000;

const CHUNK_ERROR_RE =
  /failed to fetch dynamically imported module|error loading dynamically imported module|importing a module script failed|dynamically imported module/i;

/** True when an error looks like a failed dynamic-import / chunk load. */
export function isChunkLoadError(err: unknown): boolean {
  // Chunk-load errors always arrive as an Error or a string; anything else
  // can't carry a useful message, so it coerces to "" (never matches).
  const msg = err instanceof Error ? err.message : typeof err === "string" ? err : "";
  return CHUNK_ERROR_RE.test(msg);
}

/**
 * Reload once to pick up the current chunk graph. Returns `true` if a reload
 * was triggered; `false` if we already reloaded within the cooldown window
 * (the caller should then surface the real error instead of looping).
 */
export function tryReloadForChunkError(): boolean {
  let last = 0;
  try {
    last = Number(window.sessionStorage.getItem(RELOAD_TS_KEY) ?? 0);
  } catch {
    // sessionStorage unavailable (private mode / disabled) — no guard.
  }
  if (last && Date.now() - last < COOLDOWN_MS) return false;
  try {
    window.sessionStorage.setItem(RELOAD_TS_KEY, String(Date.now()));
  } catch {
    // ignore — proceed with the reload anyway.
  }
  window.location.reload();
  return true;
}

/**
 * Listen for Vite's `vite:preloadError` event (fired when a modulepreload /
 * dynamic import fails before React sees it) and reload. Belt-and-suspenders
 * with the ErrorBoundary path. Call once at startup.
 */
export function installChunkErrorReload(): void {
  window.addEventListener("vite:preloadError", (event) => {
    event.preventDefault();
    tryReloadForChunkError();
  });
}
