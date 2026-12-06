# Platform Context

Core platform behavior, security model, and skill execution guarantees.

## Security Model

Platform uses defense-in-depth with two tiers:

**Blocking** (`_safe_blocking`): fail-closed deny on violation
- `permission_mode=dontAsk` + `allowed_tools` — whitelist-only tool access
- `make_hook_bash_policy(workspace)` — bashlex argv[0] allowlist, path containment, command length cap
- `make_hook_protect_writes(workspace)` — realpath workspace containment
- `make_hook_protect_sensitive_files(workspace)` — block `.env`, `SKILL.md`, `~/.ssh/`, `/etc/`
- `hook_block_ssrf` — universal matcher for http(s) URLs with IP/hostname checks
- `max_turns` — prevent infinite loops (default 150, env override)
- `BodySizeLimitMiddleware` — 1 MiB default
- `GlobalConcurrencyMiddleware` — 32 concurrent default, `/health` exempt
- `_verify_production_config` — enforce auth token + CORS on `STRICT_PRODUCTION_CHECK=1`
- `_verify_hook_registry` — every `_build_options()` validates all expected hooks registered

**Observation** (`_safe_observation`): fail-soft audit on violation
- `hook_scan_tool_response` — inject `[boundary] additionalContext` on every external tool call
- `hook_detect_injection` — dual-layer scan: audit-only `LOG` + reject-on-hit `REJECT`
- `sanitize_text()` — path redaction + mcp tool name redaction
- `scan_output_patterns()` — 11-category output scan

## Skill Execution

Skills run via CSIP protocol. Key files:
- `src/api/csip.py` — stage/gate state machine, manifest building
- `src/api/runner/` (`batch.py` / `stream.py` / `pool.py` / `workspace.py` / `__init__.py`) — skill lifecycle, resource registry, client pool
- `src/config.py` — tool allowlist, MCP server mounts, model resolution

## Workspace Isolation

Each session has isolated `results/<session_id>/workspace`. Bash policy and write protection are per-session factories. Module-level hooks cannot access workspace path — they rely on the session factory binding `cwd_override`.

## Session Lifecycle

Session row evicted from DB after TTL but workspace directory survives until `results/` cleanup. Resource paths are relative to workspace (`output/<name>`). Absolute paths are forbidden in skill outputs.

## Key Invariants

- Tool calls always write to `logs/agent_audit.log`
- Injection audit entries record only pattern name + length, never raw text
- `sid=`/`req=` never written manually — `_ContextAdapter` injects automatically
- Duration field always named `duration_ms`, measured with `time.monotonic()`