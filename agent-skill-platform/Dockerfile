# syntax=docker/dockerfile:1
FROM python:3.12-slim-bookworm AS builder

WORKDIR /app

# Install uv
RUN pip install --no-cache-dir uv

COPY pyproject.toml uv.lock ./
# The validators live in an in-repo uv workspace member (packages/*); its source
# must be present before ``uv sync`` so the member can be built+installed into
# the venv. Without this, sync fails / the venv lacks ``skill_report_validators``
# and the app ModuleNotFound's at boot (mcp_servers.{html_check,pptx} import it).
COPY packages/ ./packages/
RUN uv sync --frozen --no-install-project --no-dev

# Node dependency stage — install pptxgenjs + echarts with the official node
# toolchain. Isolated here so the final image never needs npm or the Debian
# nodejs apt tree (~370 micro-packages, slow + mirror-flaky). Both are pure JS.
# echarts powers the figures.validate_figures MCP tool's headless SSR render.
FROM node:22-bookworm-slim AS nodedeps
RUN npm install -g --prefix /opt/node pptxgenjs echarts@5.5.0

FROM python:3.12-slim-bookworm

# OCI image metadata — passed from CI (.github/workflows/docker-release.yml).
# Read with: podman inspect <img> --format '{{index .Labels "org.opencontainers.image.version"}}'
ARG VERSION=dev
ARG REVISION=unknown
ARG CREATED=
LABEL org.opencontainers.image.title="agent-skill-platform" \
      org.opencontainers.image.source="https://github.com/YS-Insight/agent-skill-platform" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}" \
      org.opencontainers.image.created="${CREATED}"

WORKDIR /app

# Copy virtual environment from builder
COPY --from=builder /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH"

# Node.js for the pptx-generator skill (``node compile.js``; pptxgenjs is pure
# JS). Copy the node binary + pptxgenjs from the official node image instead of
# apt-installing nodejs/npm — no Debian node package tree, no npm in the runtime
# image. The base python:slim already ships libstdc++6/libgcc-s1, node's only
# extra runtime libs. NODE_PATH lets ``require('pptxgenjs')`` resolve from any
# workspace cwd.
COPY --from=node:22-bookworm-slim /usr/local/bin/node /usr/local/bin/node
COPY --from=nodedeps /opt/node/lib/node_modules /usr/local/lib/node_modules
ENV NODE_PATH=/usr/local/lib/node_modules

# Copy source code + skill assets
COPY src/ ./src/
# The validators workspace member is installed *editable* in the venv (its
# .pth points at /app/packages/skill-report-validators/src), so its source must
# exist in the final image too — otherwise the editable import resolves to
# nothing. Pure Python, tiny; same single source the platform runtime imports.
COPY packages/ ./packages/
# Only runtime-needed project assets: project config + CLAUDE template +
# the runnable workflow skills. ``skills/_upstream`` (vendored snapshots)
# and ``skills/_shared`` (canonical sync source) are dev/build-time only —
# workflow skills carry their own copies of _shared assets (CI-validated by
# test_skill_shared_assets.py), and nothing reads _upstream/_shared at
# runtime. Excluding them keeps non-runnable skill material out of the
# image so a misbehaving agent can't even read it off /app.
COPY project_sources/metadata.toml ./project_sources/metadata.toml
COPY project_sources/claude/ ./project_sources/claude/
COPY project_sources/skills/workflow/ ./project_sources/skills/workflow/

# uvicorn imports ``api.main`` but the package lives under /app/src — without
# PYTHONPATH the import fails before app.py's own sys.path bootstrap can run.
ENV PYTHONPATH=/app/src
ENV TZ=Asia/Shanghai
ENV PYTHONUNBUFFERED=1
ENV UVICORN_RELOAD=false

# Lifespan's ``regenerate_all`` writes per-project workspaces here on every
# boot (diff-sync from project_sources/); ``logs/`` and ``results/`` are
# the persistent volumes (mounted at deploy time).
#
# Folded into the same RUN: bake a self-describing /app/VERSION (three
# columns — ``version: <git describe>`` / ``commit:  <SHA>`` / ``built:
# <UTC ISO-8601>``) so an in-container ``cat /app/VERSION`` answers
# "what's deployed?" without parsing OCI labels. Same data is in the
# LABELs at the top of the file (canonical); this is the operator
# shortcut. ``version=dev`` / ``revision=unknown`` when invoked without
# ``--build-arg`` (e.g. local ``docker build .``) — that's the marker
# for "non-CI image".
RUN mkdir -p /app/projects /app/logs /app/results && \
    printf 'version: %s\ncommit:  %s\nbuilt:   %s\n' \
        "${VERSION}" "${REVISION}" "${CREATED}" > /app/VERSION

EXPOSE 8000

# start-period covers DB init + regenerate_all + frontmatter validation
# in lifespan. 10s is the bare minimum; our datavibe-shaped workloads
# typically finish boot in 5-10s but can spike on first run.
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
  CMD python3 -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')" || exit 1

# Single-process uvicorn — sufficient for async LLM-bound workloads.
# --proxy-headers + --forwarded-allow-ips honors X-Forwarded-For from trusted
# reverse proxies so rate limiting / audit logs see the real client IP. The
# env var FORWARDED_ALLOW_IPS lets ops widen the trust list without rebuilding
# the image; default 127.0.0.1 fits same-host nginx→uvicorn.
#
# ``exec`` so uvicorn REPLACES the shell as PID 1 instead of running as its
# child — otherwise ``podman stop``'s SIGTERM goes to ``sh`` and may not reach
# uvicorn, defeating graceful shutdown (the shell needs ``${VAR}`` expansion,
# so we can't drop to exec-form ``CMD [...]`` directly). With ``exec``, uvicorn
# gets SIGTERM → runs ASGI lifespan shutdown within ``--stop-timeout``.
CMD ["sh", "-c", "exec uvicorn api.main:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips=${FORWARDED_ALLOW_IPS:-127.0.0.1}"]
