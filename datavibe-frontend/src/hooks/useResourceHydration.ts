/**
 * `useResourceHydration` — owns the lazy backfill of session resources +
 * preview-text fetching for the active resource.
 *
 * Two cooperating effects:
 *
 *   1. **Resource list.** Backend `GET /api/sessions/{id}` no longer inlines
 *      resources (avoids an N+1 hit on the platform). We fire `getSessionResources`
 *      after the session body has rendered so the sidebar feels snappy and
 *      the resource panel populates a beat later. Runs for any session that
 *      doesn't already have resources cached locally (in-flight included) —
 *      the platform registers deliverables mid-workflow, so a reload mid-flow
 *      must still load them; the live path gets them via the SSE `resources`
 *      event instead.
 *
 *   2. **Preview content.** When the active resource is a previewable text
 *      type (markdown / plain text) without cached content, fetch via the
 *      backend reverse proxy. HTML resources don't go through this path —
 *      they're rendered via "open in new tab".
 *
 * Both effects guard with a cancelled flag so unmount / fast session
 * switching doesn't write into stale state.
 */

import { useEffect } from "react";

import { datavibeApi } from "../services/datavibeApi.ts";
import { logger } from "../services/logger.ts";
import { PREVIEWABLE_TEXT_MEDIA_TYPES } from "../services/sessionUtils.ts";
import type { ChatSession } from "../types.ts";
import type { ResourceInfo } from "../services/agentSkillTypes.ts";

export function useResourceHydration(
  activeSession: ChatSession | null,
  activeResource: ResourceInfo | null,
  setSessions: React.Dispatch<React.SetStateAction<ChatSession[]>>,
): void {
  // --- Lazy resource list --------------------------------------------------
  useEffect(() => {
    if (!activeSession?.id) return;
    // Fetch for in-flight sessions too, not just done ones. The platform now
    // registers deliverables mid-workflow (e.g. a report written at the
    // report-confirm gate while the workflow is still active), so a page
    // reload / reconnect mid-flow must still load + show them rather than
    // waiting for the whole workflow to finish. The live path (active SSE)
    // already populates resources via the `resources` event; this covers the
    // reload case where there's no live stream to replay it. Skips once
    // resources are cached, so it fires at most once per session-open.
    if (activeSession.resources.length > 0) return;

    let cancelled = false;
    void (async () => {
      try {
        const { resources } = await datavibeApi.getSessionResources(activeSession.id);
        if (cancelled || resources.length === 0) return;
        setSessions((prev) =>
          prev.map((item) => (item.id === activeSession.id ? { ...item, resources } : item)),
        );
      } catch (error) {
        logger.warn("App", "lazy fetch resources failed", {
          sessionId: activeSession.id,
          error: error instanceof Error ? error.message : "unknown",
        });
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [activeSession?.id, activeSession?.resources.length, setSessions]);

  // --- Preview content for active resource --------------------------------
  useEffect(() => {
    if (!activeSession || !activeResource) return;
    if (activeResource.media_type === "text/html") return;
    if (!PREVIEWABLE_TEXT_MEDIA_TYPES.has(activeResource.media_type)) return;
    if (activeSession.resourcePreviews?.[activeResource.resource_id]?.content !== undefined) return;
    const url = activeResource.download_url;
    if (!url) return;

    let cancelled = false;
    void (async () => {
      try {
        const text = await datavibeApi.fetchResourcePreview(url);
        if (cancelled) return;
        setSessions((prev) =>
          prev.map((s) => {
            if (s.id !== activeSession.id) return s;
            return {
              ...s,
              resourcePreviews: {
                ...s.resourcePreviews,
                [activeResource.resource_id]: {
                  resourceId: activeResource.resource_id,
                  mediaType: activeResource.media_type,
                  content: text,
                },
              },
            };
          }),
        );
      } catch (err) {
        logger.warn("App", "fetch preview failed", {
          resource: activeResource.resource_id,
          err: err instanceof Error ? err.message : String(err),
        });
      }
    })();

    return () => {
      cancelled = true;
    };
    // deps 故意只跟 activeSession/activeResource 用到的具体字段（id / resource_id /
    // download_url / media_type），不依赖整个对象，避免无关字段变化时重抓预览。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    activeSession?.id,
    activeResource?.resource_id,
    activeResource?.download_url,
    activeResource?.media_type,
    setSessions,
  ]);
}
