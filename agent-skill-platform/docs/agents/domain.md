# Domain Docs

Multi-context repo. Skills read from `CONTEXT-MAP.md` at repo root to locate the appropriate context file.

## Context Map

- [Platform](../context/platform.md) — core behavior, security hooks, skill execution
- [Protocol](../context/protocol.md) — CSIP spec, runtime API, resource model
- [Operations](../context/operations.md) — deploy, logging, debugging

## Consumer Rules

- `diagnose`, `tdd`, `improve-codebase-architecture` read the relevant context file before making recommendations
- Protocol skills read `protocol.md` for CSIP stage/gate semantics and API behavior
- Operations skills read `operations.md` for deploy and debug procedures
- No single global `CONTEXT.md` — context is partitioned by concern

## Architectural Decisions

Design rationale: `docs/91.design-rationale.md`