#!/usr/bin/env bash
# Server-side counterpart to scripts/local_build_upload.sh.
#
# Loads the locally-built image tar, replaces any running container, and
# verifies /health responds 200. Reads env from .env in the same dir
# (the operator must populate this before first run — see .env.example).
#
# Required env vars (set in .env on the server):
#   AGENT_datavibe_URL / AGENT_datavibe_API_KEY
#   CORS_ALLOWED_ORIGINS  (must NOT be "*"; list specific origins)
#   SSO_BASE_URL / SSO_CLIENT_ID / SSO_CLIENT_SECRET
#   SSO_* params
#
# Volumes: data/ + logs/ persist across restarts. data/ holds datavibe.db
# plus its WAL sidecars (.db-wal / .db-shm) and the results/ subdir where
# platform-produced session reports are mirrored (DATAVIBE_RESULTS_DIR).
# DB pointers + report bytes must share one lifecycle, hence one volume.
# 挂目录而非单文件——bind-mount 单文件遇到宿主路径不存在时 podman 会
# 把它当目录创建，SQLite 接到目录 fd 立刻 "unable to open database file"。

set -euo pipefail

REMOTE_DIR="${REMOTE_DIR:-/home/datavibe/svr/datavibe-backend}"
CONTAINER_NAME="${CONTAINER_NAME:-datavibe-backend}"
IMAGE_TAG="${IMAGE_TAG:-datavibe-backend:latest}"
TAR_FILE="${TAR_FILE:-datavibe-backend.tar.gz}"
PORT="${PORT:-8001}"

cd "$REMOTE_DIR" || { echo "ERROR: cd to $REMOTE_DIR failed"; exit 1; }

# ---------- pre-flight checks ----------
echo "=== Pre-flight checks ==="
echo "  REMOTE_DIR=$REMOTE_DIR"
echo "  CONTAINER_NAME=$CONTAINER_NAME"
echo "  IMAGE_TAG=$IMAGE_TAG"
echo "  PORT=$PORT"

if [ ! -f "$TAR_FILE" ]; then
  echo "ERROR: tar file not found: $TAR_FILE"
  exit 1
fi

# ---------- load image ----------
echo ""
echo "=== Load image from ${TAR_FILE} ==="
podman load < "$TAR_FILE" || { echo "ERROR: podman load failed"; exit 1; }

# ---------- stop container ----------
echo ""
echo "=== Stop container (ignore-not-found) ==="
# Check if container exists first
if podman ps -a --format "{{.Names}}" | grep -q "^${CONTAINER_NAME}$"; then
  echo "  Container exists, stopping..."
  podman stop "$CONTAINER_NAME" 2>&1 || echo "  (stop exited, continuing)"
  echo "  Removing container..."
  podman rm "$CONTAINER_NAME" 2>&1 || echo "  (rm exited, continuing)"
else
  echo "  Container '$CONTAINER_NAME' not found — skip stop/rm"
fi

# ---------- ensure volumes ----------
mkdir -p "$REMOTE_DIR/data" "$REMOTE_DIR/logs"
echo ""
echo "=== Data dirs ==="
ls -la "$REMOTE_DIR/data/" || echo "  (empty or missing)"
ls -la "$REMOTE_DIR/logs/" || echo "  (empty or missing)"

# -e DATAVIBE_DB 在 --env-file 之后，podman 会用 -e 的值覆盖 .env 里的，
# 这样无论运维 .env 写没写、写啥相对路径，容器里都用 /app/data/datavibe.db。
echo ""
echo "=== Starting container ==="
podman run -d \
  --name "$CONTAINER_NAME" \
  --add-host host.containers.internal:10.88.0.1 \
  -p "$PORT:8001" \
  -v "$REMOTE_DIR/data:/app/data" \
  -v "$REMOTE_DIR/logs:/app/logs" \
  --env-file "$REMOTE_DIR/.env" \
  -e DATAVIBE_DB=/app/data/datavibe.db \
  -e DATAVIBE_RESULTS_DIR=/app/data/results \
  --restart unless-stopped \
  "localhost/$IMAGE_TAG" || { echo "ERROR: podman run failed"; exit 1; }

echo ""
echo "=== Verification ==="

STARTUP_SLEEP="${STARTUP_SLEEP:-5}"
HEALTH_TIMEOUT_SECS="${HEALTH_TIMEOUT_SECS:-30}"

echo "  Waiting ${STARTUP_SLEEP}s for container to initialize..."
sleep "$STARTUP_SLEEP"

STATUS=$(podman inspect --format='{{.State.Status}}' "$CONTAINER_NAME" 2>/dev/null || echo 'missing')
echo "  Container status: $STATUS"
if [ "$STATUS" != 'running' ]; then
  echo "FAIL: container status is '${STATUS}' (expected running)"
  echo "=== Container logs ==="
  podman logs --tail 50 "$CONTAINER_NAME" 2>/dev/null || true
  echo "=== Mounts ==="
  podman inspect --format='{{.Mounts}}' "$CONTAINER_NAME" 2>/dev/null || true
  exit 1
fi

for i in $(seq 1 "$HEALTH_TIMEOUT_SECS"); do
  HTTP=$(curl -s -o /dev/null -w '%{http_code}' "http://localhost:${PORT}/health" || true)
  if [ "$HTTP" = '200' ]; then
    echo "  Health check: PASS (HTTP 200) after ${i}s"
    echo ""
    echo "=== Done ==="
    exit 0
  fi
  if [ $((i % 5)) -eq 0 ]; then
    echo "  ...still booting (${i}/${HEALTH_TIMEOUT_SECS}s, last HTTP=${HTTP:-none})"
  fi
  if [ "$i" -eq "$HEALTH_TIMEOUT_SECS" ]; then
    echo "FAIL: Health check timed out after ${HEALTH_TIMEOUT_SECS}s (last HTTP: ${HTTP})"
    echo "=== Container logs ==="
    podman logs --tail 80 "$CONTAINER_NAME" 2>/dev/null || true
    exit 1
  fi
  sleep 1
done