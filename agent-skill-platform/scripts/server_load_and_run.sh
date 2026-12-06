#!/usr/bin/env bash
# Server-side counterpart to scripts/local_build_upload.sh (LOCAL-build path).
#
# Loads the locally-built image tar, replaces the running container, verifies
# /health + egress policy. Reads env from .env in REMOTE_DIR (operator must
# populate it first — see .env.example). All the shared orchestration (squid +
# litellm + app run + verify) lives in scripts/_deploy_common.sh, sourced below,
# so this path and the GHCR-pull path (server_deploy.sh) stay in lockstep.
#
# Required env vars (in .env): ANTHROPIC_API_KEY|ANTHROPIC_AUTH_TOKEN,
#   DASHSCOPE_API_KEY, YSINSIGHT_KNOWLEDGE_QA_TOKEN, YSINSIGHT_KNOWLEDGE_QA_URL,
#   CORS_ALLOWED_ORIGINS (not "*"), API_AUTH_TOKEN.
# Volumes results/ + logs/ + claude-projects/ persist across restarts.

set -euo pipefail

# Image acquisition specifics for THIS path.
IMAGE_TAG="${IMAGE_TAG:-agent-skill-platform:latest}"
TAR_FILE="${TAR_FILE:-agent-skill-platform.tar.gz}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/_deploy_common.sh
source "$SCRIPT_DIR/_deploy_common.sh"

cd "$REMOTE_DIR"

dc_litellm_preflight
dc_start_squid
dc_start_litellm

echo "=== Load image from ${TAR_FILE} ==="
podman load < "$TAR_FILE"

dc_write_version "localhost/$IMAGE_TAG"
dc_stop_and_replace
dc_run_app "localhost/$IMAGE_TAG"
dc_verify

exit 0
