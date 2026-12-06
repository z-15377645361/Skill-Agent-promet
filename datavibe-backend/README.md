# datavibe-backend

[![Project Health](https://github.com/YS-Insight/datavibe-backend/actions/workflows/project-health.yml/badge.svg)](https://github.com/YS-Insight/datavibe-backend/actions/workflows/project-health.yml)
[![Build and Push Docker Image](https://github.com/YS-Insight/datavibe-backend/actions/workflows/docker-release.yml/badge.svg)](https://github.com/YS-Insight/datavibe-backend/actions/workflows/docker-release.yml)
[![Coverage](badges/coverage.svg)](https://github.com/YS-Insight/datavibe-backend/actions/workflows/project-health.yml)
[![CodeQL](https://github.com/YS-Insight/datavibe-backend/actions/workflows/github-code-scanning/codeql/badge.svg)](https://github.com/YS-Insight/datavibe-backend/actions/workflows/github-code-scanning/codeql)
[![Dependency Graph](https://github.com/YS-Insight/datavibe-backend/actions/workflows/dependabot/update-graph/badge.svg)](https://github.com/YS-Insight/datavibe-backend/actions/workflows/dependabot/update-graph)

SSE-driven backend for the Datavibe workflow system. Handles browser SSO auth, session management, message routing to `agent-skill-platform`, and real-time SSE streaming back to the frontend.

## Stack

- Python 3.12+ / FastAPI / uvicorn
- [colab-sso-sdk](https://github.com/YS-Insight/colab-sso-sdk) — cookie-based SSO (private repo)
- SQLite (WAL mode) with async `aiosqlite`
- SSE via `sse-starlette`

## Quick Start

```bash
# Clone
git clone <repo-url>
cd datavibe-backend

# Install private deps (SSH key required)
bash scripts/install_private.sh

# Sync remaining deps
uv sync

# Run
uv run uvicorn src.main:app --reload --port 8001
```

See [docs/DEVELOP.md](docs/DEVELOP.md) for full local setup details.

## Architecture

```
browser  ←SSE+HTTP→  datavibe-backend  ←HTTP/SSE→  agent-skill-platform
```

- **Auth**: `colab-sso-sdk` cookie-based OAuth2; bypass via `SSO_DEV_FAKE_USER_ID` in dev
- **Sessions**: SQLite persists `sessions` + `messages` tables; migrations in `src/migrations.py`
- **Streaming**: in-process pubsub (`src/pubsub.py`) fans platform SSE events to browser clients
- **Rate limiting**: per-user sliding window on `POST /api/sessions/{id}/messages`

## Key Files

| File | Role |
|---|---|
| `src/main.py` | FastAPI app factory, lifespan, middleware |
| `src/config.py` | Env settings + startup validation |
| `src/sessions.py` | SQLite session/message persistence |
| `src/pubsub.py` | SSE subscriber/producer registry (single-worker) |
| `src/streaming.py` | SSE frame translator + platform client |
| `src/agent.py` | HTTP client to agent-skill-platform |
| `src/auth.py` | SSO router + current_user dependency |
| `docs/DEVELOP.md` | Local dev setup |
| `docs/DEPLOY.md` | Production deployment guide |

## Env Variables

Reference `.env.example`. Key vars:

| Var | Required | Notes |
|---|---|---|
| `DATAVIBE_PORT` | yes | Listen port (e.g. `8001`) |
| `AGENT_PLATFORM_URL` | yes | agent-skill-platform base URL |
| `DATAVIBE_DB` | yes | SQLite path (persistent volume) |
| `CORS_ALLOWED_ORIGINS` | yes | Frontend origin(s) |
| `SSO_*` | yes in prod | via `colab-sso-sdk` config |
| `SSO_DEV_FAKE_USER_ID` | dev only | Bypass auth (never ship non-zero) |

Startup fails-fast with all config errors listed if any required var is missing/wrong.

## Dev Notes

- **Single worker only** — `src/pubsub.py` uses in-process dicts; multi-worker breaks SSE
- Private deps (`colab-sso-sdk`) live in `private-packages.txt`, installed via `scripts/install_private.sh` — not in `pyproject.toml`
- `uv sync` after `install_private.sh` — SDK may already be in uv cache and sync skips it

## Testing

```bash
uv run pytest
```

## Deployment

See [docs/DEPLOY.md](docs/DEPLOY.md) — covers env validation, nginx SSE config, k8s probes, single-worker mandate, and SSO admin checklist.
