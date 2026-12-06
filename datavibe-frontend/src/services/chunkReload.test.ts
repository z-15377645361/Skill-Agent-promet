/**
 * Tests for chunkReload — stale dynamic-import recovery after a deploy.
 *
 * Runs on the node:test path (services suite). chunkReload only touches
 * `window` inside its functions, so we stub a minimal window (a Map-backed
 * sessionStorage + a reload counter) on globalThis before invoking. The
 * cooldown is exercised by seeding a stale timestamp rather than faking the
 * clock.
 */

import { strict as assert } from "node:assert";
import { beforeEach, describe, it } from "node:test";

import { isChunkLoadError, tryReloadForChunkError } from "./chunkReload.ts";

describe("isChunkLoadError", () => {
  it("matches failed dynamic-import / chunk messages", () => {
    assert.equal(
      isChunkLoadError(new Error("Failed to fetch dynamically imported module: /fe/x.js")),
      true,
    );
    assert.equal(isChunkLoadError(new Error("error loading dynamically imported module")), true);
    assert.equal(isChunkLoadError("Importing a module script failed."), true);
  });

  it("ignores unrelated errors", () => {
    assert.equal(isChunkLoadError(new Error("Cannot read properties of undefined")), false);
    assert.equal(isChunkLoadError(null), false);
  });
});

describe("tryReloadForChunkError", () => {
  const RELOAD_TS_KEY = "datavibe:chunk-reload-ts";
  let reloads = 0;
  let store: Map<string, string>;

  beforeEach(() => {
    reloads = 0;
    store = new Map();
    (globalThis as { window?: unknown }).window = {
      sessionStorage: {
        getItem: (k: string) => store.get(k) ?? null,
        setItem: (k: string, v: string) => {
          store.set(k, v);
        },
      },
      location: {
        reload: () => {
          reloads += 1;
        },
      },
    };
  });

  it("reloads once, then suppresses a second reload within the cooldown", () => {
    assert.equal(tryReloadForChunkError(), true);
    assert.equal(reloads, 1);

    // Back-to-back call is inside the 15s cooldown → no reload loop.
    assert.equal(tryReloadForChunkError(), false);
    assert.equal(reloads, 1);
  });

  it("reloads again once the cooldown has elapsed", () => {
    // Seed a timestamp older than the cooldown window.
    store.set(RELOAD_TS_KEY, String(Date.now() - 16_000));
    assert.equal(tryReloadForChunkError(), true);
    assert.equal(reloads, 1);
  });
});
