import type { SessionState } from "./agentSkillTypes.ts";

interface EnvelopeResult {
  stageLabel: string | null;
  gateLabel: string | null;
  status: string | null;
  isBlocked: boolean;
  userActionRequired: string | null;
  blockingReason: string | null;
}

interface MessageLike {
  role?: string;
  content?: string;
}

const EXPLICIT_MARKERS = {
  stage: /\[DATAVIBE_STAGE\]\s*(.+)/i,
  gate: /\[DATAVIBE_GATE\]\s*(.+)/i,
  status: /\[DATAVIBE_STATUS\]\s*(.+)/i,
};

const STRIP_MARKERS = {
  stage: /\[DATAVIBE_STAGE\]\s*.+/gi,
  gate: /\[DATAVIBE_GATE\]\s*.+/gi,
  status: /\[DATAVIBE_STATUS\]\s*.+/gi,
};

const FALLBACK_STAGE_PATTERNS = [/Stage\s+(3\.5)/i, /Stage\s+([1-7])/i];

const FALLBACK_GATE_PATTERNS = [/Gate\s+(3\.5)/i, /Gate\s+([1-4])/i, /【\s*Stage\s+(3\.5)\s*中断/i];

function normalizeLabel(prefix: string, value: string | null): string | null {
  const trimmed = String(value ?? "").trim();
  if (!trimmed) return null;
  if (trimmed.toLowerCase().startsWith(prefix.toLowerCase())) return trimmed;
  return `${prefix} ${trimmed}`;
}

const BLOCKED_STATUSES = new Set([
  "waiting_for_confirmation",
  "waiting_for_choice",
  "waiting_for_input",
  "blocked",
]);

function pickLabel(
  label: string | null | undefined,
  id: string | null | undefined,
  idPrefix?: string,
): string | null {
  const trimmedLabel = label ? String(label).trim() : "";
  const trimmedId = id ? String(id).trim() : "";
  // Pick the most human-readable available form. Backend's
  // ``parse_skill_stages`` falls back ``label = id`` when SKILL.md
  // declares only the gate id (string-shorthand form
  // ``gate: gate_summary``), so a non-empty ``label`` can still be a
  // raw snake_case identifier. We can't reliably tell the two cases
  // apart from frontend; the strip-prefix defense runs against
  // whichever value we end up using.
  let chosen = trimmedLabel || trimmedId;
  if (!chosen) return null;
  // Strip ``gate_`` / ``stage_`` ONLY when the chosen value is
  // shaped like a snake_case identifier (lowercase alnum + underscores
  // throughout). Human labels — ``Stage 2``, ``需求摘要``, ``Final
  // Report`` — contain uppercase / whitespace / non-ASCII and are left
  // alone. This keeps the cleanup tight: skills that declared real
  // labels pass through unchanged; skills that didn't (datavibe today)
  // stop leaking ``gate_outline`` verbatim as the user-facing heading.
  if (idPrefix) {
    const idShape = new RegExp(`^${idPrefix}_[a-z0-9_]+$`);
    if (idShape.test(chosen)) {
      chosen = chosen.replace(new RegExp(`^${idPrefix}_`), "");
    }
  }
  return chosen;
}

export function deriveBadgesFromSessionState(state: unknown): EnvelopeResult {
  if (!state || typeof state !== "object") {
    return {
      stageLabel: null,
      gateLabel: null,
      status: null,
      isBlocked: false,
      userActionRequired: null,
      blockingReason: null,
    };
  }

  const typed = state as SessionState;
  const status = typed.status ? String(typed.status).trim().toLowerCase() : null;

  return {
    stageLabel: pickLabel(typed.stage_label, typed.stage_id, "stage"),
    gateLabel: pickLabel(typed.gate_label, typed.gate_id, "gate"),
    status,
    isBlocked: status ? BLOCKED_STATUSES.has(status) : false,
    userActionRequired: typed.user_action_required
      ? String(typed.user_action_required).trim().toLowerCase()
      : null,
    blockingReason: typed.blocking_reason ? String(typed.blocking_reason).trim() : null,
  };
}

export function parseDatavibeEnvelope(text: string | null | undefined): EnvelopeResult {
  const content = String(text ?? "");
  const explicitStage = content.match(EXPLICIT_MARKERS.stage)?.[1] ?? null;
  const explicitGate = content.match(EXPLICIT_MARKERS.gate)?.[1] ?? null;
  const explicitStatus = content.match(EXPLICIT_MARKERS.status)?.[1] ?? null;

  const fallbackStageMatch = FALLBACK_STAGE_PATTERNS.find((pattern) => pattern.test(content));
  const fallbackGateMatch = FALLBACK_GATE_PATTERNS.find((pattern) => pattern.test(content));

  const stageValue = explicitStage ?? fallbackStageMatch?.exec(content)?.[1] ?? null;
  const gateValue = explicitGate ?? fallbackGateMatch?.exec(content)?.[1] ?? null;
  const statusValue = explicitStatus ?? (gateValue ? "waiting_for_confirmation" : null);

  // When the backend's ``session_state`` event is missing (some platform
  // turns ship markdown-only without an envelope), we fall back to text
  // parsing. If we detected a gate but no explicit user_action, infer
  // "confirm" — the gate UI panel needs this to render the
  // 确认/修订意见 buttons.
  const inferredAction = gateValue ? "confirm" : null;
  return {
    stageLabel: normalizeLabel("Stage", stageValue),
    gateLabel: normalizeLabel("Gate", gateValue),
    status: statusValue ? String(statusValue).trim().toLowerCase() : null,
    isBlocked: statusValue
      ? String(statusValue).trim().toLowerCase() === "waiting_for_confirmation"
      : Boolean(gateValue),
    userActionRequired: inferredAction,
    blockingReason: null,
  };
}

// Lines that look like ``**section title**`` on their own — LLM uses this
// pattern instead of ``## section title``. react-markdown renders them as
// ``<p><strong>...</strong></p>`` which is visually indistinguishable from
// inline emphasis. Promote to ``#### section title`` before parsing so the
// h4 component override picks them up and renders proper hierarchy.
//
// We require the bold to be the entire trimmed line (no stray punctuation
// after the closing ``**``) so we don't accidentally clobber sentences that
// happen to start with bold like "**注意**：xxx".
const BOLD_ONLY_LINE = /^\s*\*\*([^*\n]{1,80})\*\*\s*$/gm;

export function stripDatavibeMarkers(text: string | null | undefined): string {
  return String(text ?? "")
    .replace(STRIP_MARKERS.stage, "")
    .replace(STRIP_MARKERS.gate, "")
    .replace(STRIP_MARKERS.status, "")
    .replace(BOLD_ONLY_LINE, "#### $1")
    .trim();
}

export function getLatestDatavibeEnvelope(messages: MessageLike[]): EnvelopeResult {
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const message = messages[index];
    if (message?.role !== "assistant") continue;
    const parsed = parseDatavibeEnvelope(message.content);
    if (parsed.stageLabel || parsed.gateLabel || parsed.status) {
      return parsed;
    }
  }

  return {
    stageLabel: null,
    gateLabel: null,
    status: null,
    isBlocked: false,
    userActionRequired: null,
    blockingReason: null,
  };
}
