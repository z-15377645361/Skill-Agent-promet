#!/usr/bin/env bash
# Local-build-then-ship deploy path.
#
# Builds a linux/amd64 image on this host, saves it to a gzipped tar, and
# scps the tar to the deployment server. Then run
# scripts/server_load_and_run.sh on the server to load and start it.
#
# Account split:
# - SCP / SSH login uses ``REMOTE_HOST`` (default ``datavibe``), which is
#   a root-capable account with write access to /home/platform/.
# - The uploaded files are chowned to ``REMOTE_USER``:``REMOTE_USER``
#   (default ``platform``) so the runtime service account owns them
#   afterwards. This keeps the deploy login and the runtime owner
#   separate without having to log in as ``platform`` directly.
#
# Use this when:
# - you don't have GHCR access from the server, or
# - you want to ship a local-only build (uncommitted change, debug branch).
#
# For tagged-release deploys, prefer scripts/server_deploy.sh which pulls
# the image from GHCR (built by .github/workflows/docker-release.yml).

set -euo pipefail

REMOTE_HOST="${REMOTE_HOST:-datavibe}"
REMOTE_USER="${REMOTE_USER:-platform}"
REMOTE_DIR="${REMOTE_DIR:-/home/platform/svr/agent-skill-platform}"
IMAGE_TAG="${IMAGE_TAG:-agent-skill-platform:latest}"
# Local build artifact lives under dist/ (gitignored; keeps the repo root
# clean). scp uploads the basename — server-side path stays
# ${REMOTE_DIR}/agent-skill-platform.tar.gz, so server_load_and_run.sh's
# default TAR_FILE is unaffected.
TAR_FILE="dist/agent-skill-platform.tar.gz"
TAR_BASENAME="$(basename "$TAR_FILE")"
mkdir -p "$(dirname "$TAR_FILE")"

# Version stamp: ``git describe`` picks the nearest tag (preferred for
# release deploys), falls back to a short SHA on tag-less branches.
# ``--dirty`` suffix flags uncommitted local changes so an operator on the
# server can tell a "real release" image from an ad-hoc local build.
# Baked into the image two ways: an OCI LABEL (canonical) and /app/VERSION
# (human shortcut — server_load_and_run.sh extracts it next to the project
# dir so ``cat ${REMOTE_DIR}/VERSION`` answers "what's deployed?").
VERSION="$(git describe --tags --always --dirty 2>/dev/null || echo dev)"
REVISION="$(git rev-parse HEAD 2>/dev/null || echo unknown)"
CREATED="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
echo "=== Build image (linux/amd64) version=${VERSION} revision=${REVISION:0:8} ==="
# --load: export the result into the local docker image store so the
# ``docker save`` below picks up THIS build. Required for docker-container
# driver builders (e.g. a buildkitd-mirror builder used to dodge slow
# docker.io base-image pulls) — those leave the result in the build cache
# only, so without --load ``docker save`` would silently ship a stale image
# left over in the store. Harmless/implicit for the default docker driver.
docker buildx build --platform linux/amd64 --load \
  --build-arg "VERSION=${VERSION}" \
  --build-arg "REVISION=${REVISION}" \
  --build-arg "CREATED=${CREATED}" \
  -t "$IMAGE_TAG" .

echo "=== Save and compress image ==="
docker save "$IMAGE_TAG" | gzip > "$TAR_FILE"

echo "=== Upload to ${REMOTE_HOST}:${REMOTE_DIR}/ ==="
# scp does not auto-create parent dirs — mkdir deploy/ + scripts/ first so
# the squid.conf and server_load_and_run.sh uploads below land at known
# paths. ``scripts/`` mirrors the local repo layout so the help text's
# ``${REMOTE_DIR}/scripts/server_load_and_run.sh`` path stays accurate.
ssh "$REMOTE_HOST" "mkdir -p '${REMOTE_DIR}/deploy' '${REMOTE_DIR}/scripts'"
scp "$TAR_FILE" "$REMOTE_HOST:$REMOTE_DIR/"
scp deploy/squid.conf "$REMOTE_HOST:$REMOTE_DIR/deploy/"
# litellm.config.yaml ships every deploy (no secrets); it's only read when
# USE_LITELLM=1, otherwise it just sits unused. The secret deploy/litellm.env
# is NOT shipped — it's server-managed like the app .env.
scp deploy/litellm.config.yaml "$REMOTE_HOST:$REMOTE_DIR/deploy/"
# cache_logger.py is the litellm cache-audit callback referenced by
# litellm.config.yaml (callbacks: cache_logger.handler); no secrets, ships
# alongside the config and is mounted at /app/cache_logger.py.
scp deploy/cache_logger.py "$REMOTE_HOST:$REMOTE_DIR/deploy/"
# server_load_and_run.sh sources _deploy_common.sh (shared squid/litellm/app-run/
# verify logic) — ship both or the server-side run fails at ``source``.
scp scripts/server_load_and_run.sh scripts/_deploy_common.sh "$REMOTE_HOST:$REMOTE_DIR/scripts/"

echo "=== Chown uploaded files to ${REMOTE_USER}:${REMOTE_USER} ==="
# Only chown what we just uploaded — don't sweep the whole dir (could
# clobber pre-existing .env / logs/ ownership). Try ``sudo -n`` first so
# the script also works when ``datavibe`` is a non-root sudoer; fall back
# to plain chown when datavibe IS root (no sudo needed).
# Non-recursive chown on ``deploy`` / ``scripts`` covers the dirs themselves
# (created by ``mkdir -p`` as the login user) without touching any other
# files that may already live inside them.
CHOWN_TARGETS="'${TAR_BASENAME}' deploy deploy/squid.conf deploy/litellm.config.yaml deploy/cache_logger.py scripts scripts/server_load_and_run.sh scripts/_deploy_common.sh"
ssh "$REMOTE_HOST" "
  cd '${REMOTE_DIR}' && \
  ( sudo -n chown ${REMOTE_USER}:${REMOTE_USER} ${CHOWN_TARGETS} 2>/dev/null \
    || chown ${REMOTE_USER}:${REMOTE_USER} ${CHOWN_TARGETS} ) && \
  chmod +x scripts/server_load_and_run.sh
"

echo "=== Done ==="
echo "Now run on server (as the ${REMOTE_USER} runtime account — the login"
echo "account lacks the registry mirror, so squid image pulls time out):"
echo "  ssh ${REMOTE_HOST} 'sudo -iu ${REMOTE_USER} bash -lc \"cd ${REMOTE_DIR} && bash scripts/server_load_and_run.sh\"'"
