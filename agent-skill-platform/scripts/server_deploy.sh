#!/usr/bin/env bash
# GHCR-pull deploy path (the production happy path).
#
# Pulls a tagged image from ghcr.io published by
# .github/workflows/docker-release.yml on a ``v*.*.*`` tag push, replaces the
# running container, verifies /health + egress policy. All the shared
# orchestration (squid + litellm + app run + verify) lives in
# scripts/_deploy_common.sh, sourced below — same logic as the local-build path
# (server_load_and_run.sh), so the two can't drift.
#
# Usage:
#   VERSION=v1.2.3 bash server_deploy.sh    # specific tag
#   VERSION=latest bash server_deploy.sh    # latest (set by docker-release.yml)
#   bash server_deploy.sh                   # default: latest
#
# One-time prep: ``podman login ghcr.io`` (GHCR-read PAT); .env populated in
# REMOTE_DIR; deploy/squid.conf under REMOTE_DIR/deploy/ (+ deploy/litellm.* if
# the litellm gateway is used); scripts/_deploy_common.sh present next to this
# file. SKIP_EGRESS_PROXY=1 bypasses squid for emergency rollbacks.

set -euo pipefail

# Image acquisition specifics for THIS path.
VERSION="${VERSION:-latest}"
GHCR_REPO="${GHCR_REPO:-ghcr.io/ys-insight/agent-skill-platform}"   # matches docker-release.yml (github.repository, lowercased)
IMAGE="${IMAGE:-${GHCR_REPO}:${VERSION}}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/_deploy_common.sh
source "$SCRIPT_DIR/_deploy_common.sh"

cd "$REMOTE_DIR"

dc_litellm_preflight
dc_start_squid
dc_start_litellm

echo "=== Pull image: ${IMAGE} ==="
podman pull "$IMAGE"

dc_write_version "$IMAGE"
dc_stop_and_replace
dc_run_app "$IMAGE"
dc_verify

exit 0
