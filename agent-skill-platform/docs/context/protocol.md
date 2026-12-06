# Protocol Context

CSIP protocol specification and runtime API behavior.

## CSIP Stages and Gates

Skills declare stages (ordered steps) and gates (completion criteria). The manifest is assembled from:
- `_STAGE_MANIFEST_TEMPLATE` — entry skeleton
- `_MARKER_REFERENCE_HEADER` — `[STATE:]` syntax + state table
- `_GATE_REFERENCE_HEADER` — gate list (if any)
- `_COMPLETION_REFERENCE` — termination rules (if gates exist)
- `_OUTPUTS_BLOCK_HEADER` — `output/<name>` path constraint (if outputs declared)

State markers use the prose-primary format
`[STATE: stage=<stage_id> status=<status> user_action=<action>]`, with
`gate=<gate_id>` appended only for `waiting_for_*` gate states. Skill emits
`completed` only after the final gate is satisfied.

## Runtime API

Endpoints (`docs/06.api-integration-guide.md`):
- `POST /chat` — start skill session
- `POST /chat/continue` — resume interrupted session
- `GET /resources/<path>` — serve registered resources
- `GET /health` — health check (bypasses concurrency limit)

Session in-flight registry in `src/api/inflight.py`. Concurrent `/chat` + `/continue` on same session → 409 conflict.

## Resource Model

Resources registered via `resource.register(path, media_type)`. Path resolution strips mount prefix. Registry persisted to `$RESULTS_DIR/.resource_registry.json`. Session row eviction does not delete resource files.

## SDK Client Pool

Clients pooled with TTL-based eviction. Pool lives in `runner.py`. On session cleanup, pool hold-open until TTL expires — not immediately closed.

## Tool Dispatch

SDK auto-concurrent independent tool calls in same assistant message. For skills requiring ≥3 min or context isolation, use `Agent` subagent. Dispatch policy defined in `config_prompt.py:_TOOL_DISPATCH_POLICY`.

## Request Boundary Logging

`request_timing_scope` wraps run_skill / chat / SSE producer entries. Produces `[request-summary]` with `total_ms`, stage breakdown, `done`, `status`. Followed by `[request-usage]` → `[session-usage]` in that order.
