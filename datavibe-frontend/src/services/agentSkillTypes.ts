/**
 * Types shared with the agent-skill-platform schema.
 *
 * Mirror types of fields that ride through datavibe-backend SSE frames
 * and JSON responses. The frontend NEVER talks to platform directly;
 * datavibe-backend is the single gateway. This file exists only because
 * several frontend modules need the same shapes for type-checking.
 *
 * Pruned in G4: removed dead constants and unused response shapes
 * (Skill*Response, ArtifactInfo, DEFAULT_PROJECT_NAME / SKILL_NAME) —
 * the backend hides project/skill mapping behind ``business``, so the
 * frontend never sees those names.
 */

export interface SessionState {
  stage_id?: string | null;
  stage_label?: string | null;
  gate_id?: string | null;
  gate_label?: string | null;
  status?: string | null;
  user_action_required?: string | null;
  blocking_reason?: string | null;
  summary?: string | null;
  is_final?: boolean;
}

export interface ResourceInfo {
  resource_id: string;
  /**
   * `final` = declared in the skill's csip.outputs (the canonical
   * deliverable; pinned first in the result panel). `intermediate` =
   * an undeclared file the skill wrote into `output/` (e.g. a workshop's
   * standalone HTML). `artifact` / `attachment` are legacy values still
   * emitted by non-manifest registration paths.
   */
  role: "final" | "intermediate" | "artifact" | "attachment";
  filename: string;
  media_type: string;
  /**
   * Backend-served download URL — points to datavibe-backend's
   * `/api/sessions/{id}/resources/{rid}` reverse-proxy endpoint, which
   * checks user ownership before forwarding to the platform. Always
   * fetched with `credentials: 'include'` so the SSO cookie rides along.
   */
  download_url?: string;
}
