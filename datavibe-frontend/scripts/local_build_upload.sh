#!/usr/bin/env bash
# Local-build-then-ship release path — no GitHub Actions involved.
#
# Mirrors what .github/workflows/release.yml produces (same gates, same
# build env, same tarball shape + sha256 sidecar), but builds on this
# machine and scp's the artifact to the server's incoming/ directory.
# Server-side activation stays in deploy.sh (--file mode), so the atomic
# symlink flip / validation / retention logic lives in exactly one place.
#
# Usage:
#   bash scripts/local_build_upload.sh              # build HEAD, auto tag
#   TAG=v0.0.1-dev-20260611.1 bash scripts/...      # explicit tag
#   SKIP_CHECKS=1 bash scripts/...                  # emergency: skip gates
#
# Tag resolution: explicit $TAG > exact git tag on HEAD > generated
# local-YYYYMMDD-HHMMSS-<shortsha>. All three work with deploy.sh's
# releases/<tag>/ naming, mtime-based retention, and rollback-by-name.
#
# REMOTE_HOST is the SSH login (root-capable); REMOTE_USER is the runtime
# service account that owns the webroot (same convention as datavibe-backend's
# scripts/local_build_upload.sh).

set -euo pipefail

REMOTE_HOST="${REMOTE_HOST:-datavibe}"
REMOTE_USER="${REMOTE_USER:-datavibe}"
REMOTE_DIR="${REMOTE_DIR:-/home/datavibe/svr/datavibe-frontend}"
INCOMING_DIR="${REMOTE_DIR}/incoming"

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

# sha256 tooling differs between macOS (shasum) and Linux (sha256sum);
# both emit the "<hex>  <filename>" format deploy.sh verifies with -c.
if command -v sha256sum >/dev/null 2>&1; then
  SHA256="sha256sum"
else
  SHA256="shasum -a 256"
fi

if [[ -z "${TAG:-}" ]]; then
  TAG="$(git describe --tags --exact-match 2>/dev/null \
    || echo "local-$(date +%Y%m%d-%H%M%S)-$(git rev-parse --short HEAD)")"
fi

if [[ -n "$(git status --porcelain)" ]]; then
  echo "WARNING: working tree is dirty — the build will include uncommitted changes." >&2
fi

if [[ "${SKIP_CHECKS:-0}" != "1" ]]; then
  echo "=== Quality gates (same as CI release.yml) ==="
  npm run typecheck
  npm run lint
  npm test
  npm run test:components
else
  echo "=== SKIP_CHECKS=1 — quality gates skipped ==="
fi

echo "=== Production build (tag: ${TAG}) ==="
# Same hardcoded production topology as release.yml: SPA at /fe/,
# backend at /be/. If the topology ever changes, edit BOTH places.
VITE_PUBLIC_BASE=/fe/ \
VITE_DATAVIBE_API_BASE_URL=/be \
VITE_LOG_LEVEL=warn \
npm run build

echo "=== Package tarball ==="
# Artifacts land inside dist/ (gitignored; vite wipes it on the next build,
# so they're naturally transient). $FILE/$MAPS stay bare names — the remote
# side only ever sees basenames.
FILE="datavibe-frontend-${TAG}.tar.gz"
MAPS="datavibe-frontend-${TAG}-sourcemaps.tar.gz"

# Main tarball: dist/ minus *.map, flat layout (`-C dist .`) — identical
# shape to the CI artifact, so deploy.sh handles both interchangeably.
# --exclude='datavibe-frontend-*': the archive is written into the very dir
# being archived; never swallow itself or sibling artifacts.
# COPYFILE_DISABLE: stop macOS bsdtar embedding Apple xattr headers that
# GNU tar on the server warns about on every extracted file.
COPYFILE_DISABLE=1 tar --exclude='*.map' --exclude='datavibe-frontend-*' -czf "dist/$FILE" -C dist .
# Sidecar must reference the bare filename for the server's `sha256sum -c`.
( cd dist && $SHA256 "$FILE" > "${FILE}.sha256" )

# Sourcemaps stay LOCAL (not uploaded): they exist for off-band
# stack-trace symbolication of /api/client-logs records. CI used to attach
# them to the GitHub Release; with the local path they sit in dist/ until
# the next build wipes them — archive elsewhere if you need them later.
if compgen -G "dist/**/*.map" > /dev/null || find dist -name '*.map' -type f | grep -q .; then
  # shellcheck disable=SC2046
  COPYFILE_DISABLE=1 tar --exclude='datavibe-frontend-*' -czf "dist/$MAPS" -C dist $(cd dist && find . -name '*.map' -type f | sort)
  ( cd dist && $SHA256 "$MAPS" > "${MAPS}.sha256" )
  echo "sourcemaps kept locally: dist/${MAPS}"
fi
ls -lh "dist/$FILE" "dist/${FILE}.sha256"

echo "=== Upload to ${REMOTE_HOST}:${INCOMING_DIR}/ ==="
# Ship deploy.sh alongside the tarball (same pattern as datavibe-backend
# shipping server_load_and_run.sh): the server always runs the deploy
# logic matching this build, no stale-copy drift.
ssh "$REMOTE_HOST" "mkdir -p '${INCOMING_DIR}'"
scp "dist/$FILE" "dist/${FILE}.sha256" "$REMOTE_HOST:$INCOMING_DIR/"
scp "$REPO_ROOT/scripts/deploy.sh" "$REMOTE_HOST:$REMOTE_DIR/deploy.sh"

echo "=== Chown uploaded files to ${REMOTE_USER}:${REMOTE_USER} ==="
# Include the incoming/ DIR itself: the mkdir above runs as the ssh login
# (root), and a root-owned dir blocks ${REMOTE_USER} from even stat'ing the
# tarball inside it (deploy.sh --file then fails with "tarball not found").
ssh "$REMOTE_HOST" "
  ( sudo -n chown ${REMOTE_USER}:${REMOTE_USER} '${INCOMING_DIR}' '${INCOMING_DIR}/${FILE}' '${INCOMING_DIR}/${FILE}.sha256' '${REMOTE_DIR}/deploy.sh' 2>/dev/null \
    || chown ${REMOTE_USER}:${REMOTE_USER} '${INCOMING_DIR}' '${INCOMING_DIR}/${FILE}' '${INCOMING_DIR}/${FILE}.sha256' '${REMOTE_DIR}/deploy.sh' ) && \
  chmod +x '${REMOTE_DIR}/deploy.sh'
"

echo "=== Done ==="
echo "Now activate on the server (--file mode needs no GitHub token, so"
echo "plain bash -lc works — no bash -ic / ~/.bashrc token dance):"
echo "  ssh ${REMOTE_HOST} 'sudo -u ${REMOTE_USER} -H bash -lc \"${REMOTE_DIR}/deploy.sh --file ${INCOMING_DIR}/${FILE}\"'"
