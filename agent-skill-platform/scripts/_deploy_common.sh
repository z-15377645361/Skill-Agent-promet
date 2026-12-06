#!/usr/bin/env bash
# Shared server-side deploy logic, sourced by BOTH deploy entry points:
#   - scripts/server_load_and_run.sh : local-build path (``podman load < tar``)
#   - scripts/server_deploy.sh        : GHCR-pull path  (``podman pull``)
#
# Each entry script sets its image-acquisition specifics, sources this file,
# acquires the image its own way, then calls the dc_* functions below with the
# resulting image reference. Squid + litellm orchestration, the app
# ``podman run`` (mounts / NO_PROXY / tokens), the VERSION-file write, and the
# health + egress self-checks live HERE so the two paths can't drift — they did
# before (litellm block, VERSION write and NO_PROXY+litellm existed only on the
# local path; the GHCR path would have shipped without the gateway).
#
# Source-only: this file defines vars + functions and runs nothing at source
# time. Callers run under ``set -euo pipefail``; functions keep their temporary
# vars global on purpose (the original was one sequential script — same scope,
# same behavior). Image reference is passed as $1 to dc_write_version/dc_run_app.

# --- Shared config (env-overridable; same defaults both paths) --------------
REMOTE_DIR="${REMOTE_DIR:-/home/platform/svr/agent-skill-platform}"
CONTAINER_NAME="${CONTAINER_NAME:-agent-skill-platform}"
PORT="${PORT:-8000}"
# Graceful-shutdown budget (s): ``podman stop -t`` lets uvicorn run its ASGI
# lifespan shutdown (shutdown_pool disconnects claude CLI children cleanly) then
# SIGKILL; also baked into --stop-timeout. docs/91 §16.5 / docs/99.
APP_STOP_TIMEOUT="${APP_STOP_TIMEOUT:-30}"

# --- Egress proxy (squid) ---------------------------------------------------
# App container has only an --internal network (no default route); squid is
# dual-homed and gates all outbound against deploy/squid.conf. SKIP_EGRESS_PROXY=1
# reverts to direct egress (emergency rollback escape hatch).
EGRESS_NETWORK="${EGRESS_NETWORK:-skill-app-net}"
SQUID_NAME="${SQUID_NAME:-skill-squid}"
# Pinned by manifest-list digest (anti-tamper). Upgrade: ``docker pull
# ubuntu/squid:latest`` → copy the Digest: line → replace below → redeploy.
SQUID_IMAGE="${SQUID_IMAGE:-docker.io/ubuntu/squid@sha256:6a097f68bae708cedbabd6188d68c7e2e7a38cedd05a176e1cc0ba29e3bbe029}"
SKIP_EGRESS_PROXY="${SKIP_EGRESS_PROXY:-0}"

# --- LiteLLM protocol gateway (auto-detected) -------------------------------
# When enabled, a litellm sidecar translates the app's Anthropic /v1/messages
# into OpenAI /chat/completions for an OpenAI-compatible upstream. The app points
# ANTHROPIC_BASE_URL at http://${LITELLM_NAME}:${LITELLM_PORT}; litellm egresses
# THROUGH squid. Requires the egress proxy. Auto-on when deploy/litellm.env
# exists; USE_LITELLM=1/0 forces on/off. :4000 is NOT host-published.
USE_LITELLM="${USE_LITELLM:-auto}"
LITELLM_NAME="${LITELLM_NAME:-skill-litellm}"
LITELLM_PORT="${LITELLM_PORT:-4000}"
LITELLM_IMAGE="${LITELLM_IMAGE:-ghcr.io/berriai/litellm:v1.86.1}"


# Resolve LITELLM_ENABLED + reject the litellm/SKIP_EGRESS_PROXY combo.
dc_litellm_preflight() {
  case "$USE_LITELLM" in
    1) LITELLM_ENABLED=yes ;;
    0) LITELLM_ENABLED=no ;;
    *) if [ -f "$REMOTE_DIR/deploy/litellm.env" ]; then LITELLM_ENABLED=yes; else LITELLM_ENABLED=no; fi ;;
  esac
  echo "LiteLLM gateway:     ${LITELLM_ENABLED} (USE_LITELLM=${USE_LITELLM}; deploy/litellm.env $([ -f "$REMOTE_DIR/deploy/litellm.env" ] && echo present || echo absent))"
  if [ "$LITELLM_ENABLED" = 'yes' ] && [ "$SKIP_EGRESS_PROXY" = '1' ]; then
    echo 'FAIL: litellm gateway requires the egress proxy (incompatible with SKIP_EGRESS_PROXY=1).'
    echo '      The litellm sidecar reaches its upstream only through squid.'
    exit 1
  fi
}


# Start/reuse the squid egress proxy. Restart only when squid.conf changed
# (content-hash label) so in-flight LLM streams survive an app-only redeploy.
dc_start_squid() {
  [ "$SKIP_EGRESS_PROXY" = '1' ] && return 0
  SQUID_CONF="$REMOTE_DIR/deploy/squid.conf"
  if [ ! -f "$SQUID_CONF" ]; then
    echo "FAIL: ${SQUID_CONF} missing"
    echo "      local path: uploaded by local_build_upload.sh; GHCR path: scp"
    echo "      deploy/squid.conf to \$REMOTE_DIR/deploy/ — or SKIP_EGRESS_PROXY=1 (not prod)."
    exit 1
  fi
  podman network exists "$EGRESS_NETWORK" \
    || podman network create --internal "$EGRESS_NETWORK"
  CONF_HASH=$(sha256sum "$SQUID_CONF" | awk '{print $1}')
  RUNNING_HASH=$(podman inspect "$SQUID_NAME" \
    --format '{{ index .Config.Labels "conf_hash" }}' 2>/dev/null || true)
  if [ "$CONF_HASH" != "$RUNNING_HASH" ]; then
    echo "=== (Re)start squid (conf hash changed) ==="
    podman rm -f -t 0 "$SQUID_NAME" 2>/dev/null || true
    # Hardening: --user proxy (UID 13, no setuid) / --read-only + tmpfs for the
    # dirs squid writes / --cap-drop=ALL (3128>1024, pinger off) /
    # no-new-privileges. tmpfs mode=1777 because rootless 4.6 --tmpfs can't set
    # uid; /run is squid 6.x's pid dir in ubuntu/squid. No --add-host: netavark
    # auto-injects host.containers.internal (squid.conf matches by hostname).
    SQUID_TMPFS_DIRS=(/run /var/run /var/spool/squid /var/log/squid /tmp)
    SQUID_TMPFS_ARGS=()
    for d in "${SQUID_TMPFS_DIRS[@]}"; do
      SQUID_TMPFS_ARGS+=(--tmpfs "${d}:mode=1777")
    done
    podman run -d --name "$SQUID_NAME" \
      --network "$EGRESS_NETWORK" \
      --network podman \
      --user proxy \
      --read-only \
      "${SQUID_TMPFS_ARGS[@]}" \
      --cap-drop=ALL \
      --security-opt no-new-privileges \
      --label "conf_hash=$CONF_HASH" \
      --restart unless-stopped \
      -v "$SQUID_CONF:/etc/squid/squid.conf:ro,Z" \
      "$SQUID_IMAGE"
    # squid takes ~1s to bind 3128 — short head-start before the app points at it.
    sleep 2
  else
    echo "=== Squid: conf unchanged, reusing running container ==="
  fi
}


# Start/reuse the litellm gateway (when enabled). Same conf-hash dance + a real
# /health/liveliness poll so a bad config crashes the DEPLOY, not the first turn.
dc_start_litellm() {
  [ "$LITELLM_ENABLED" = 'yes' ] || return 0
  LITELLM_CONF="$REMOTE_DIR/deploy/litellm.config.yaml"
  LITELLM_ENV="$REMOTE_DIR/deploy/litellm.env"
  LITELLM_LOGGER="$REMOTE_DIR/deploy/cache_logger.py"
  for f in "$LITELLM_CONF" "$LITELLM_ENV" "$LITELLM_LOGGER"; do
    if [ ! -f "$f" ]; then
      echo "FAIL: ${f} missing (config from repo; env from deploy/litellm.env.example)"
      exit 1
    fi
  done
  # Hash the 4 restart-mandating inputs (3 files + image tag — a key rotation in
  # litellm.env MUST restart to load). One-hash-per-file then a second sha256sum.
  LITELLM_CONF_HASH=$( ( sha256sum "$LITELLM_CONF" "$LITELLM_ENV" "$LITELLM_LOGGER" \
    && printf 'image %s\n' "$LITELLM_IMAGE" ) | sha256sum | awk '{print $1}')
  RUNNING_HASH=$(podman inspect "$LITELLM_NAME" \
    --format '{{ index .Config.Labels "conf_hash" }}' 2>/dev/null || true)
  RUNNING_STATUS=$(podman inspect "$LITELLM_NAME" \
    --format '{{.State.Status}}' 2>/dev/null || echo missing)
  if [ "$LITELLM_CONF_HASH" = "$RUNNING_HASH" ] && [ "$RUNNING_STATUS" = 'running' ]; then
    echo "=== LiteLLM gateway: conf+image unchanged, reusing running container ==="
  else
    echo "=== (Re)start LiteLLM gateway (${LITELLM_NAME}) ==="
    if podman container exists "$LITELLM_NAME"; then
      podman rm -f -t 0 "$LITELLM_NAME"
    fi
    podman run -d --name "$LITELLM_NAME" \
      --network "$EGRESS_NETWORK" \
      -e "HTTP_PROXY=http://${SQUID_NAME}:3128" \
      -e "HTTPS_PROXY=http://${SQUID_NAME}:3128" \
      -e "NO_PROXY=localhost,127.0.0.1,${SQUID_NAME},${LITELLM_NAME}" \
      --env-file "$LITELLM_ENV" \
      --read-only \
      --tmpfs /tmp \
      --cap-drop=ALL \
      --security-opt no-new-privileges \
      --restart unless-stopped \
      --label "conf_hash=$LITELLM_CONF_HASH" \
      -v "$LITELLM_CONF:/app/config.yaml:ro,Z" \
      -v "$LITELLM_LOGGER:/app/cache_logger.py:ro,Z" \
      "$LITELLM_IMAGE" \
      --config /app/config.yaml --port "$LITELLM_PORT" --host 0.0.0.0
  fi
  # Verify litellm is up (status + /health/liveliness from inside — :4000 isn't
  # host-published) before the app gets pointed at it. Fail loud with logs.
  LITELLM_HEALTH_TIMEOUT_SECS="${LITELLM_HEALTH_TIMEOUT_SECS:-30}"
  litellm_up=0
  for _ in $(seq 1 "$LITELLM_HEALTH_TIMEOUT_SECS"); do
    st=$(podman inspect --format '{{.State.Status}}' "$LITELLM_NAME" 2>/dev/null || echo missing)
    if [ "$st" != 'running' ]; then
      echo "FAIL: litellm container status='${st}' (crashed on startup — check config.yaml / deploy/litellm.env keys)"
      podman logs --tail 40 "$LITELLM_NAME" 2>/dev/null || true
      exit 1
    fi
    if podman exec "$LITELLM_NAME" python3 -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://localhost:${LITELLM_PORT}/health/liveliness',timeout=3).status==200 else 1)" 2>/dev/null; then
      echo "LiteLLM gateway:     PASS (healthy) after polling"
      litellm_up=1
      break
    fi
    sleep 1
  done
  if [ "$litellm_up" != '1' ]; then
    echo "FAIL: litellm did not become healthy within ${LITELLM_HEALTH_TIMEOUT_SECS}s"
    podman logs --tail 40 "$LITELLM_NAME" 2>/dev/null || true
    exit 1
  fi
}


# Write ${REMOTE_DIR}/VERSION from the image's OCI labels. $1 = image reference
# (``localhost/<tag>`` on the local path, the GHCR ref on the pull path).
dc_write_version() {
  local image_ref="$1"
  VERSION_OUT="${REMOTE_DIR}/VERSION"
  _v=$(podman inspect --format '{{ index .Config.Labels "org.opencontainers.image.version" }}' "$image_ref" 2>/dev/null || echo unknown)
  _r=$(podman inspect --format '{{ index .Config.Labels "org.opencontainers.image.revision" }}' "$image_ref" 2>/dev/null || echo unknown)
  _c=$(podman inspect --format '{{ index .Config.Labels "org.opencontainers.image.created" }}' "$image_ref" 2>/dev/null || echo unknown)
  printf 'version: %s\ncommit:  %s\nbuilt:   %s\n' "$_v" "$_r" "$_c" > "$VERSION_OUT"
  echo "=== Image version: ${_v} ==="
}


# Graceful-stop + remove the running app container, then wait for the host port
# to free (rootlessport teardown lags ``rm``), then ensure the persistent dirs.
dc_stop_and_replace() {
  echo "=== Stop and replace container ==="
  if podman container exists "$CONTAINER_NAME"; then
    podman stop -t "$APP_STOP_TIMEOUT" "$CONTAINER_NAME" || true
    podman rm -f -t 0 "$CONTAINER_NAME"
  fi
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    if ! ss -tlnH "( sport = :${PORT} )" 2>/dev/null | grep -q .; then
      break
    fi
    sleep 1
  done
  # results/ (session DB + workspaces), logs/ (app + audit, 365d), claude-projects/
  # (CLI jsonl, mounted at /root/.claude/projects — only the subdir, not all of
  # .claude/, so operator-local state / secrets stay in the image).
  mkdir -p "$REMOTE_DIR/results" "$REMOTE_DIR/logs" "$REMOTE_DIR/claude-projects"
}


# Run the app container. $1 = image reference.
dc_run_app() {
  local image_ref="$1"
  # Egress mode: default = --internal net, all egress via squid (HTTP(S)_PROXY);
  # NO_PROXY covers loopback + squid (+ litellm so the app→litellm:4000 hop
  # bypasses squid, which would deny the un-whitelisted internal port).
  # SKIP_EGRESS_PROXY=1 = default podman net, direct egress.
  APP_NET_ARGS=()
  if [ "$SKIP_EGRESS_PROXY" = '1' ]; then
    : # no extra args; podman default network + auto host.containers.internal
  else
    APP_NET_ARGS+=(--network "$EGRESS_NETWORK")
    APP_NET_ARGS+=(-e "HTTP_PROXY=http://${SQUID_NAME}:3128")
    APP_NET_ARGS+=(-e "HTTPS_PROXY=http://${SQUID_NAME}:3128")
    APP_NO_PROXY="localhost,127.0.0.1,${SQUID_NAME}"
    [ "$LITELLM_ENABLED" = 'yes' ] && APP_NO_PROXY="${APP_NO_PROXY},${LITELLM_NAME}"
    APP_NET_ARGS+=(-e "NO_PROXY=${APP_NO_PROXY}")
  fi
  # Per-caller token registry: mount tokens.toml when present so a .env
  # API_AUTH_TOKENS_FILE=/app/tokens.toml resolves. Absent → no-op.
  TOKENS_MOUNT=()
  [ -f "$REMOTE_DIR/tokens.toml" ] && TOKENS_MOUNT+=(-v "$REMOTE_DIR/tokens.toml:/app/tokens.toml:ro,Z")
  # Gateway token registry (independent of API tokens — least privilege): mount
  # gateway-tokens.toml when present so a .env GATEWAY_AUTH_TOKENS_FILE=
  # /app/gateway-tokens.toml resolves. Absent → no-op. NOTE: whenever .env sets
  # GATEWAY_AUTH_TOKENS_FILE this file MUST be present, else load_gateway_tokens
  # raises TokenConfigError at boot (fail-loud) and the app won't start.
  [ -f "$REMOTE_DIR/gateway-tokens.toml" ] && TOKENS_MOUNT+=(-v "$REMOTE_DIR/gateway-tokens.toml:/app/gateway-tokens.toml:ro,Z")

  podman run -d \
    --name "$CONTAINER_NAME" \
    "${APP_NET_ARGS[@]}" \
    -p "$PORT:8000" \
    -v "$REMOTE_DIR/results:/app/results" \
    -v "$REMOTE_DIR/logs:/app/logs" \
    -v "$REMOTE_DIR/claude-projects:/root/.claude/projects" \
    "${TOKENS_MOUNT[@]}" \
    --env-file "$REMOTE_DIR/.env" \
    --restart unless-stopped \
    --stop-timeout "$APP_STOP_TIMEOUT" \
    "$image_ref"
}


# Verify container running + /health 200, then the egress self-check:
# whitelist upstream reachable (non-000) + non-whitelisted denied (403) +
# (when litellm on) each litellm upstream reachable through squid.
dc_verify() {
  echo ''
  echo '=== Verification ==='
  STARTUP_SLEEP="${STARTUP_SLEEP:-5}"
  HEALTH_TIMEOUT_SECS="${HEALTH_TIMEOUT_SECS:-30}"
  sleep "$STARTUP_SLEEP"

  STATUS=$(podman inspect --format='{{.State.Status}}' "$CONTAINER_NAME" 2>/dev/null || echo 'missing')
  if [ "$STATUS" != 'running' ]; then
    echo "FAIL: container status is '${STATUS}' (expected running)"
    podman logs --tail 50 "$CONTAINER_NAME" 2>/dev/null || true
    exit 1
  fi
  echo "Container status:    running"

  HEALTH_PASS=0
  for i in $(seq 1 "$HEALTH_TIMEOUT_SECS"); do
    HTTP=$(curl -s -o /dev/null -w '%{http_code}' "http://localhost:${PORT}/health" || true)
    if [ "$HTTP" = '200' ]; then
      echo "Health check:        PASS (HTTP 200) after ${i}s"
      HEALTH_PASS=1
      break
    fi
    if [ $((i % 5)) -eq 0 ]; then
      echo "  ...still booting (${i}/${HEALTH_TIMEOUT_SECS}s, last HTTP=${HTTP:-none})"
    fi
    if [ "$i" -eq "$HEALTH_TIMEOUT_SECS" ]; then
      echo "Health check:        FAIL after ${HEALTH_TIMEOUT_SECS}s (last HTTP code: ${HTTP})"
      podman logs --tail 80 "$CONTAINER_NAME" 2>/dev/null || true
      exit 1
    fi
    sleep 1
  done
  [ "$HEALTH_PASS" = '1' ] || { echo 'FAIL: health loop exited without success'; exit 1; }

  [ "$SKIP_EGRESS_PROXY" = '1' ] && return 0
  echo ''
  echo '=== Egress proxy self-check ==='
  CONFIGURED_BASE_URL=$(grep -E '^[[:space:]]*ANTHROPIC_BASE_URL=' "$REMOTE_DIR/.env" 2>/dev/null \
    | tail -1 | cut -d'=' -f2- | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' -e 's/^["'\'']//' -e 's/["'\'']$//' -e 's:/*$::')
  WHITELIST_PROBE_URL="${CONFIGURED_BASE_URL:-https://api.anthropic.com}/v1/"
  # App image has no curl → drive urllib from inside (honors HTTP(S)_PROXY).
  # https whitelist arm confirms CONNECT tunneling; plain-http deny arm gets a
  # stable in-band 403 (CONNECT-denied would read 000).
  PROBE_PY='import urllib.request, urllib.error, sys
url = sys.argv[1]
try:
    r = urllib.request.urlopen(url, timeout=12)
    print(r.status)
except urllib.error.HTTPError as e:
    print(e.code)
except Exception:
    print("000")
'
  ALLOWED='000'
  for attempt in 1 2 3; do
    ALLOWED=$(podman exec "$CONTAINER_NAME" \
      python3 -c "$PROBE_PY" "$WHITELIST_PROBE_URL" 2>/dev/null || echo '000')
    [ "$ALLOWED" != '000' ] && break
    sleep 2
  done
  BLOCKED=$(podman exec "$CONTAINER_NAME" \
    python3 -c "$PROBE_PY" "http://example.com/" 2>/dev/null || echo '000')

  echo "  whitelist (${WHITELIST_PROBE_URL}): HTTP ${ALLOWED}  (expect non-000)"
  echo "  blocked   (http://example.com):        HTTP ${BLOCKED}  (expect 403)"
  if [ "$ALLOWED" = '000' ] || [ "$BLOCKED" != '403' ]; then
    echo 'FAIL: egress proxy not enforcing expected policy'
    if [ "$ALLOWED" = '000' ]; then
      echo "       ${WHITELIST_PROBE_URL} unreachable — check deploy/squid.conf public_whitelist."
    fi
    echo '--- squid logs (tail) ---'
    podman logs --tail 30 "$SQUID_NAME" 2>/dev/null || true
    exit 1
  fi

  # litellm's real public egress is litellm→upstream (the app→litellm hop
  # bypasses squid). Probe EACH api_base from litellm.config.yaml through squid.
  if [ "$LITELLM_ENABLED" = 'yes' ]; then
    mapfile -t UPSTREAMS < <(podman exec "$LITELLM_NAME" python3 -c "
import yaml
d = yaml.safe_load(open('/app/config.yaml'))
seen = set()
for m in d.get('model_list', []):
    b = (m.get('litellm_params') or {}).get('api_base')
    if b and b not in seen:
        seen.add(b); print(b.rstrip('/'))
" 2>/dev/null)
    if [ "${#UPSTREAMS[@]}" -eq 0 ]; then
      echo 'FAIL: no api_base found in deploy/litellm.config.yaml model_list'
      podman logs --tail 30 "$LITELLM_NAME" 2>/dev/null || true
      exit 1
    fi
    for up in "${UPSTREAMS[@]}"; do
      GW_UP='000'
      for attempt in 1 2 3; do
        GW_UP=$(podman exec "$LITELLM_NAME" python3 -c "$PROBE_PY" "${up}/models" 2>/dev/null || echo '000')
        [ "$GW_UP" != '000' ] && break
        sleep 2
      done
      echo "  litellm→upstream (${up}/models via squid): HTTP ${GW_UP}  (expect non-000)"
      if [ "$GW_UP" = '000' ]; then
        echo "FAIL: litellm cannot reach upstream ${up} through squid"
        echo '       add its host to deploy/squid.conf public_whitelist (§1.2).'
        podman logs --tail 30 "$SQUID_NAME" 2>/dev/null || true
        podman logs --tail 30 "$LITELLM_NAME" 2>/dev/null || true
        exit 1
      fi
    done
  fi
  echo 'Egress proxy:        PASS'
}
