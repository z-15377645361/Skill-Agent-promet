# Operations Context

Deploy, logging, and debugging procedures.

## Deploy Topology

Podman-based. Egress proxy (squid) for outbound traffic. Nginx as reverse proxy for Vite assets. Key files:
- `docs/DEPLOY.md` — deploy operations and whitelist maintenance
- `docs/DEPLOY-env.md` — new machine / migration setup
- `docs/DEPLOY-topology.md` — architecture diagram and data flow

L3 egress firewall is mandatory. `hook_block_ssrf` only blocks direct IP/hostname targets — DNS rebinding bypass requires network-level enforcement.

## Logging Conventions

All loggers via `from _logging import get_logger`. Never `logging.getLogger`.

Event names: `[kebab-name]`, all lowercase, hyphenated. Same module uses same prefix (e.g., `[turn-text]` / `[turn-tool-use]`).

Request boundary: `request_timing_scope` decorator produces `[request-summary]`. Three-stage sequence: `[request-usage]` → `[request-summary]` → `[session-usage]`.

External input (user prompt, tool return, SDK ResultMessage) must pass through `sanitize_text` before logging.

Full spec: `docs/93.logging.md`

## Debugging

Test prompt handbook: `docs/95.test-prompts.md` (7 sections covering leak discovery, frontend UX, chaos recovery, console/network, API protocol, audit log compliance, long-run stress).

Debug patterns: `docs/94.debug.md`

## Development

Local dev docs: `DEVELOP.md`. Path-prefixed topology (Vite at `/fe/`, backend at `/be/`). Vite requires `VITE_PUBLIC_BASE=/fe/` environment variable.