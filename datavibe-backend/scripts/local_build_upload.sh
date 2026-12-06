#!/usr/bin/env bash
# Local-build-then-ship deploy path.
#
# Builds linux/amd64 image, ships tar + compose to ${REMOTE_HOST}, then
# run scripts/server_load_and_run.sh on the server. For tagged-release
# deploys via GHCR pull, prefer scripts/server_deploy.sh.
#
# REMOTE_HOST is the SSH login (root-capable); REMOTE_USER is the runtime
# service account that should own the uploaded files afterwards.

set -euo pipefail

REMOTE_HOST="${REMOTE_HOST:-datavibe}"
REMOTE_USER="${REMOTE_USER:-datavibe}"
REMOTE_DIR="${REMOTE_DIR:-/home/datavibe/svr/datavibe-backend}"
IMAGE_TAG="${IMAGE_TAG:-datavibe-backend:latest}"
# Local artifacts live under dist/ (gitignored); the server still receives
# the bare filename — scp strips the directory, server_load_and_run.sh is
# unaffected.
TAR_FILE="dist/datavibe-backend.tar.gz"
TAR_NAME="$(basename "$TAR_FILE")"
# docker-container driver is required: --mount=type=ssh in Dockerfile.local
# needs SSH forwarding, which the default ``docker`` driver ignores.
BUILDX_BUILDER="${BUILDX_BUILDER:-datavibe-builder}"

echo "=== Build image (linux/amd64) ==="
docker buildx inspect "$BUILDX_BUILDER" >/dev/null 2>&1 \
    || docker buildx create --name "$BUILDX_BUILDER" --driver docker-container --bootstrap

# Baked into /app/VERSION (Dockerfile.local ARG) — `podman exec
# datavibe-backend cat /app/VERSION` on the server tells you exactly what's
# running. A dirty working tree shows up as `-dirty`; treat that as a red
# flag when debugging.
APP_VERSION="$(git describe --tags --always --dirty 2>/dev/null || echo unknown)"
# Base image parsed from the FROM line so the rate-limit fallback below
# can't drift from Dockerfile.local.
BASE_IMAGE="$(awk '/^FROM /{print $2; exit}' Dockerfile.local)"
DOCKERHUB_MIRROR="${DOCKERHUB_MIRROR:-docker.m.daocloud.io}"
PYPI_MIRROR="${PYPI_MIRROR:-https://mirrors.aliyun.com/pypi/simple/}"

build_image() {
    docker buildx build \
        --builder "$BUILDX_BUILDER" \
        --platform linux/amd64 \
        --ssh default \
        --load \
        --build-arg APP_VERSION="$APP_VERSION" \
        -t "$IMAGE_TAG" \
        -f Dockerfile.local "$@" .
}

if ! build_image; then
    # Two known network failure modes, retried together (network trouble is
    # rarely selective):
    # - Docker Hub anonymous-pull rate limit (429) at the FROM metadata
    #   resolve → --build-context redirects the base image to a mirror
    #   without touching the Dockerfile (geo-backend first hit 2026-06-11).
    # - pypi.org timing out INSIDE the build (uv sync / install_private.sh)
    #   → --build-arg PYPI_INDEX switches uv+pip to a mirror (first hit
    #   2026-06-11, container-side pypi fetch stuck at 130s timeouts).
    echo "=== Build failed — retrying via mirrors (Docker Hub: ${DOCKERHUB_MIRROR}, PyPI: ${PYPI_MIRROR}) ==="
    build_image \
        --build-context "${BASE_IMAGE}=docker-image://${DOCKERHUB_MIRROR}/library/${BASE_IMAGE}" \
        --build-arg PYPI_INDEX="${PYPI_MIRROR}"
fi

echo "=== Save and compress image ==="
mkdir -p "$(dirname "$TAR_FILE")"
docker save "$IMAGE_TAG" | gzip > "$TAR_FILE"

echo "=== Upload to ${REMOTE_HOST}:${REMOTE_DIR}/ ==="
# scp does not auto-create parent dirs — mkdir scripts/ first so the run
# script lands at a known path. Ship server_load_and_run.sh every deploy so
# the server copy can't drift from this repo (a stale run script breaks the
# image it's supposed to launch).
ssh "$REMOTE_HOST" "mkdir -p '${REMOTE_DIR}/scripts'"
scp "$TAR_FILE" "$REMOTE_HOST:$REMOTE_DIR/"
scp scripts/server_load_and_run.sh "$REMOTE_HOST:$REMOTE_DIR/scripts/"

echo "=== Chown uploaded files to ${REMOTE_USER}:${REMOTE_USER} ==="
# Only chown what we just uploaded — don't sweep the whole dir.
CHOWN_TARGETS="'${TAR_NAME}' scripts scripts/server_load_and_run.sh"
ssh "$REMOTE_HOST" "
  cd '${REMOTE_DIR}' && \
  ( sudo -n chown ${REMOTE_USER}:${REMOTE_USER} ${CHOWN_TARGETS} 2>/dev/null \
    || chown ${REMOTE_USER}:${REMOTE_USER} ${CHOWN_TARGETS} ) && \
  chmod +x scripts/server_load_and_run.sh
"

echo "=== Done ==="
echo "Now run on server (as the ${REMOTE_USER} runtime account — the live"
echo "container runs under ${REMOTE_USER}'s rootless podman; the bare"
echo "'ssh ${REMOTE_HOST}' login is root and would deploy into empty root storage):"
echo "  ssh ${REMOTE_HOST} 'sudo -iu ${REMOTE_USER} bash -lc \"cd ${REMOTE_DIR} && bash scripts/server_load_and_run.sh\"'"
