/**
 * datavibeSchemas.ts — runtime validation for datavibe-backend JSON responses.
 *
 * Why this exists: every HTTP response in ``datavibeApi.ts`` used to be
 * trusted blindly via ``response.json() as Promise<T>`` — a pure compile-time
 * cast that TypeScript can't enforce at runtime. If the backend renames a
 * field, flips a type, or a proxy injects an error page, the SPA carries the
 * bad shape deep into the UI before failing somewhere far from the source.
 *
 * These Zod schemas are parsed in ``DatavibeApiService.request`` so contract
 * drift fails loud at the network boundary (see ``ResponseValidationError``)
 * instead of as an undefined-access crash three components later.
 *
 * Each schema carries a ``satisfies z.ZodType<...>`` guard against the
 * hand-written wire interfaces, so tsc fails if a schema drifts from the type
 * the rest of the codebase consumes — the interfaces stay the single source of
 * documented truth; the schemas are their runtime mirror. Schemas are
 * intentionally lenient where the interfaces are (optional / nullable) and
 * Zod strips unknown keys by default, so additive backend changes don't break
 * the client.
 */

import { z } from "zod";

import type {
  CurrentUser,
  ProbeMessage,
  SessionListResponse,
  SessionState,
  SessionStatusResponse,
} from "./datavibeApi.ts";
import type { ResourceInfo } from "./agentSkillTypes.ts";

// ``field?: string | null`` on the interface → nullable + optional here, which
// Zod infers as ``string | null | undefined`` to match.
const nullableString = z.string().nullable().optional();

export const SessionStateSchema = z.object({
  stage_id: nullableString,
  stage_label: nullableString,
  gate_id: nullableString,
  gate_label: nullableString,
  status: nullableString,
  user_action_required: nullableString,
  blocking_reason: nullableString,
  summary: nullableString,
  is_final: z.boolean().optional(),
}) satisfies z.ZodType<SessionState>;

export const ProbeMessageSchema = z.object({
  id: z.string().optional(),
  role: z.enum(["user", "assistant"]),
  content: z.string(),
  timestamp: z.string(),
}) satisfies z.ZodType<ProbeMessage>;

export const ResourceInfoSchema = z.object({
  resource_id: z.string(),
  role: z.enum(["final", "intermediate", "artifact", "attachment"]),
  filename: z.string(),
  media_type: z.string(),
  download_url: z.string().optional(),
}) satisfies z.ZodType<ResourceInfo>;

export const SessionStatusResponseSchema = z.object({
  session_id: z.string(),
  title: z.string(),
  topic: z.string(),
  created_at: z.string(),
  updated_at: z.string(),
  done: z.boolean(),
  user_confirmed_done: z.boolean().optional(),
  is_archived: z.boolean().optional(),
  session_state: SessionStateSchema.nullable(),
  messages: z.array(ProbeMessageSchema),
  resources: z.array(ResourceInfoSchema),
}) satisfies z.ZodType<SessionStatusResponse>;

export const SessionListResponseSchema = z.object({
  sessions: z.array(SessionStatusResponseSchema),
  next_cursor: z.string().nullable(),
}) satisfies z.ZodType<SessionListResponse>;

export const SessionResourcesSchema = z.object({
  resources: z.array(ResourceInfoSchema),
});

export const CurrentUserSchema = z.object({
  user_id: z.number(),
  tenant_id: z.number().optional(),
  scopes: z.array(z.string()),
  expires_in: z.number(),
  credit_used_percentage: z.number().optional(),
  nickname: z.string(),
  avatar: z.string().nullable(),
  has_access: z.boolean().optional(),
}) satisfies z.ZodType<CurrentUser>;

export const CreateSessionResponseSchema = z.object({
  session_id: z.string(),
  title: z.string(),
});

export const SendMessageResponseSchema = z.object({
  session_id: z.string(),
  status: z.string(),
  message_id: z.string().optional(),
});

export const ShareLinkResponseSchema = z.object({
  hash: z.string(),
  short_url: z.string(),
  original_uri: z.string(),
  expires_at: z.string(),
});
