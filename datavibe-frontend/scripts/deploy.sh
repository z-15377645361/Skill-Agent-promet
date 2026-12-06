#!/usr/bin/env bash
#
# One-click deploy for datavibe-frontend.
#
# Pulls a release tarball from GitHub, extracts it into a per-version
# `releases/<tag>/` directory, then flips the `current` symlink to it in a
# single atomic rename. nginx serves from `current/`, so the switch-over is
# instantaneous and visitors never see a half-synced tree.
#
# Rollback is just a symlink flip: if `releases/<tag>/` is still on disk, the
# script skips the download entirely and re-points `current` at it.
#
# Layout (under the target dir):
#   datavibe-frontend/
#   ├── releases/
#   │   ├── v0.1.0/   index.html assets/ …
#   │   └── v0.1.1/
#   └── current -> releases/v0.1.1
#
# Usage:
#   ./deploy.sh                   # latest release
#   ./deploy.sh -t v0.1.0         # specific tag (also: rollback)
#   ./deploy.sh -f /path/x.tar.gz # locally built tarball (no GitHub at all)
#   ./deploy.sh -k 10             # keep the 10 newest releases (default 7)
#   ./deploy.sh --dry-run         # preview the switch without applying
#   ./deploy.sh -d /custom/path   # alternative target dir
#   ./deploy.sh -r owner/repo     # alternative GitHub repo
#
# Environment:
#   GITHUB_DATAVIBE_FRONTEND_TOKEN   GitHub PAT for private-repo download
#                                    (omit for public repos; unused in -f mode).
#
# -f/--file mode consumes a tarball produced by scripts/local_build_upload.sh
# (same shape as the CI artifact). No GitHub API, no token — so it runs fine
# under a plain non-interactive shell. The tag is parsed from the filename
# (datavibe-frontend-<TAG>.tar.gz) unless -t overrides it; a <file>.sha256 sidecar
# is verified when present.

set -euo pipefail

REPO="YS-Insight/datavibe-frontend"
TAG=""
LOCAL_FILE=""
TARGET_DIR="/home/datavibe/svr/datavibe-frontend"
KEEP=7
DRY_RUN=false

usage() {
  cat <<EOF
Usage: $0 [-r OWNER/REPO] [-d /path/to/target] [-t TAG] [-f TARBALL] [-k N] [--dry-run]

Options:
  -r, --repo    GitHub repository (default: $REPO)
  -d, --dir     Target deployment directory (default: $TARGET_DIR)
  -t, --tag     Specific tag to deploy (default: latest release)
  -f, --file    Locally built tarball to install (skips GitHub entirely)
  -k, --keep    Number of newest releases to retain (default: $KEEP)
  --dry-run     Show what would change without applying
  -h, --help    Show this help
EOF
  exit 1
}

while [[ $# -gt 0 ]]; do
  case $1 in
    -r|--repo)
      if [[ -z "${2:-}" ]]; then echo "Error: $1 requires a value" >&2; usage; fi
      REPO="$2"; shift 2 ;;
    -d|--dir)
      if [[ -z "${2:-}" ]]; then echo "Error: $1 requires a value" >&2; usage; fi
      TARGET_DIR="$2"; shift 2 ;;
    -t|--tag)
      if [[ -z "${2:-}" ]]; then echo "Error: $1 requires a value" >&2; usage; fi
      TAG="$2"; shift 2 ;;
    -f|--file)
      if [[ -z "${2:-}" ]]; then echo "Error: $1 requires a value" >&2; usage; fi
      LOCAL_FILE="$2"; shift 2 ;;
    -k|--keep)
      if [[ -z "${2:-}" ]]; then echo "Error: $1 requires a value" >&2; usage; fi
      if ! [[ "$2" =~ ^[0-9]+$ ]] || [[ "$2" -lt 1 ]]; then
        echo "Error: --keep needs a positive integer" >&2; usage
      fi
      KEEP="$2"; shift 2 ;;
    --dry-run)
      DRY_RUN=true; shift ;;
    -h|--help)
      usage ;;
    *)
      echo "Unknown option: $1" >&2; usage ;;
  esac
done

# Run from a world-accessible cwd: when invoked as a non-root deploy user the
# inherited cwd (e.g. /root) may be unreadable, and `find` warns it can't
# restore it. All paths below are absolute, so the cwd itself is irrelevant.
cd "${TMPDIR:-/tmp}" 2>/dev/null || true

RELEASES_DIR="$TARGET_DIR/releases"
CURRENT_LINK="$TARGET_DIR/current"

# A release dir is usable only if it carries the SPA entrypoint + hashed assets.
release_valid() { [[ -f "$1/index.html" && -d "$1/assets" ]]; }

# Extract $1 (tarball) into releases/$2 with shape detection + sanity check +
# rename-into-place. Shared by the GitHub-download path and -f/--file mode so
# the install semantics can't drift between the two.
install_tarball() {
  local tarball="$1" tag="$2"
  local extract_dir extracted_dir dest

  extract_dir="$(mktemp -d "${TMPDIR:-/tmp}/datavibe-frontend-extract-XXXXXX")"
  tar -xzf "$tarball" -C "$extract_dir"

  # Tarball might be `tar -C dist .` (flat) or wrap in a top-level dir;
  # detect both shapes the same way knowledge-hub does.
  if [[ $(find "$extract_dir" -maxdepth 1 -mindepth 1 -type d | wc -l) -eq 1 ]] \
     && [[ ! -f "$extract_dir/index.html" ]]; then
    extracted_dir=$(find "$extract_dir" -maxdepth 1 -mindepth 1 -type d | head -1)
  else
    extracted_dir="$extract_dir"
  fi

  # Sanity check before we publish the new release dir.
  if ! release_valid "$extracted_dir"; then
    echo "Error: extracted release missing index.html or assets/ — refusing to install" >&2
    rm -rf "$extract_dir"
    exit 65
  fi

  # Install into releases/<tag> via a rename so a half-extracted tree is
  # never visible under that name (the swap below only ever points at a
  # complete dir).
  mkdir -p "$RELEASES_DIR"
  dest="$RELEASES_DIR/$tag"
  rm -rf "$dest"
  # Plain mv (not GNU ``mv -T``): dest was just removed so there's no
  # move-into-dir ambiguity, and BSD mv (macOS) lacks -T — this keeps the
  # function testable off-server.
  mv "$extracted_dir" "$dest"
  rm -rf "$extract_dir"
  echo "Installed release into $dest"
}

# Legacy flat layout (old deploy.sh rsync'd files straight into webroot root).
# Detect it now so we can nudge the operator to clean up after the cut-over.
LEGACY=false
if [[ ! -e "$CURRENT_LINK" && -f "$TARGET_DIR/index.html" ]]; then
  LEGACY=true
fi

AUTH_HEADERS=()
if [[ -n "${GITHUB_DATAVIBE_FRONTEND_TOKEN:-}" ]]; then
  AUTH_HEADERS+=(-H "Authorization: token ${GITHUB_DATAVIBE_FRONTEND_TOKEN}")
fi

# ---------------------------------------------------------------------
# Resolve tag + obtain the release on disk (skip network when possible)
# ---------------------------------------------------------------------
if [[ -n "$LOCAL_FILE" ]]; then
  # Local-tarball mode (scripts/local_build_upload.sh output) — no GitHub.
  if [[ ! -f "$LOCAL_FILE" ]]; then
    echo "Error: tarball not found: $LOCAL_FILE" >&2
    exit 66
  fi

  # Tag from -t, else parsed from the canonical filename.
  if [[ -z "$TAG" ]]; then
    base="$(basename "$LOCAL_FILE")"
    TAG="${base#datavibe-frontend-}"
    TAG="${TAG%.tar.gz}"
    if [[ -z "$TAG" || "$TAG" == "$base" ]]; then
      echo "Error: cannot parse tag from '$base' (expected datavibe-frontend-<TAG>.tar.gz); pass -t TAG" >&2
      exit 66
    fi
  fi
  echo "Tag: $TAG (local file: $LOCAL_FILE)"

  # Verify the sha256 sidecar when local_build_upload.sh shipped one.
  if [[ -f "${LOCAL_FILE}.sha256" ]] && command -v sha256sum &>/dev/null; then
    echo "Verifying checksum..."
    ( cd "$(dirname "$LOCAL_FILE")" && sha256sum -c "$(basename "$LOCAL_FILE").sha256" >/dev/null )
    echo "Checksum OK"
  fi

  if [[ "$DRY_RUN" == true ]]; then
    echo "DRY RUN - would install $LOCAL_FILE into $RELEASES_DIR/$TAG"
  else
    install_tarball "$LOCAL_FILE" "$TAG"
  fi
elif [[ -n "$TAG" ]] && release_valid "$RELEASES_DIR/$TAG"; then
  # Rollback fast path — the version is already extracted locally.
  echo "Release $TAG already present in releases/ — skipping download"
else
  if [[ -n "$TAG" ]]; then
    echo "Fetching release: $TAG"
    API_URL="https://api.github.com/repos/${REPO}/releases/tags/${TAG}"
  else
    echo "Fetching latest release..."
    API_URL="https://api.github.com/repos/${REPO}/releases/latest"
  fi

  RELEASE_JSON=$(curl -fsSL -H "Accept: application/vnd.github.v3+json" \
    "${AUTH_HEADERS[@]+"${AUTH_HEADERS[@]}"}" \
    "$API_URL")

  if command -v python3 &>/dev/null; then
    TAG=$(echo "$RELEASE_JSON" | python3 -c "import sys,json; print(json.load(sys.stdin)['tag_name'])")
    # Releases also carry a `*-sourcemaps.tar.gz` asset (and its .sha256
    # sidecar) for off-band stack-trace symbolication. Skip those — the
    # deploy needs the main app tarball.
    ASSET_ID=$(echo "$RELEASE_JSON" | python3 -c "
import sys, json
for asset in json.load(sys.stdin).get('assets', []):
    name = asset['name']
    if name.startswith('datavibe-frontend') and name.endswith('.tar.gz') \
       and 'sourcemaps' not in name:
        print(asset['id'])
        break
")
    ASSET_SHA=$(echo "$RELEASE_JSON" | python3 -c "
import sys, json
for asset in json.load(sys.stdin).get('assets', []):
    name = asset['name']
    if name.startswith('datavibe-frontend') and name.endswith('.tar.gz.sha256') \
       and 'sourcemaps' not in name:
        print(asset['id'])
        break
")
  else
    # Fallback path when python3 isn't available — best-effort grep
    # parsing. Good enough for the canonical release shape produced by
    # `.github/workflows/release.yml`.
    TAG=$(echo "$RELEASE_JSON" | grep -o '"tag_name"[[:space:]]*:[[:space:]]*"[^"]*"' | head -1 | sed 's/.*"\([^"]*\)"/\1/')
    ASSET_ID=$(echo "$RELEASE_JSON" | grep -o '"assets"' -A 200 | grep -o '"id"[[:space:]]*:[[:space:]]*[0-9]*' | head -1 | grep -o '[0-9]*$')
    ASSET_SHA=""
  fi

  if [[ -z "$TAG" ]]; then
    echo "Error: Could not determine release tag" >&2
    exit 1
  fi
  echo "Tag: $TAG"

  if release_valid "$RELEASES_DIR/$TAG"; then
    # `latest` resolved to a version we already have unpacked.
    echo "Release $TAG already present in releases/ — skipping download"
  elif [[ "$DRY_RUN" == true ]]; then
    echo "DRY RUN - would download $TAG and install into $RELEASES_DIR/$TAG"
  else
    if [[ -z "$ASSET_ID" ]]; then
      echo "Error: Could not find datavibe-frontend asset for ${TAG}" >&2
      exit 1
    fi

    # -----------------------------------------------------------------
    # Download + verify (when checksum sidecar is present)
    # -----------------------------------------------------------------
    TMP_DIR="/tmp/datavibe-frontend-deploy-$(date +%s)"
    mkdir -p "$TMP_DIR"
    trap 'rm -rf "$TMP_DIR"' EXIT

    TARBALL="$TMP_DIR/datavibe-frontend-${TAG}.tar.gz"
    echo "Downloading asset ${ASSET_ID}..."
    curl -fsSL -L \
      -H "Accept: application/octet-stream" \
      "${AUTH_HEADERS[@]+"${AUTH_HEADERS[@]}"}" \
      "https://api.github.com/repos/${REPO}/releases/assets/${ASSET_ID}" \
      -o "$TARBALL"

    if [[ -n "$ASSET_SHA" ]] && command -v sha256sum &>/dev/null; then
      echo "Verifying checksum..."
      SHA_FILE="$TMP_DIR/datavibe-frontend-${TAG}.tar.gz.sha256"
      curl -fsSL -L \
        -H "Accept: application/octet-stream" \
        "${AUTH_HEADERS[@]+"${AUTH_HEADERS[@]}"}" \
        "https://api.github.com/repos/${REPO}/releases/assets/${ASSET_SHA}" \
        -o "$SHA_FILE"
      # Sidecar references a bare filename; sha256sum -c needs the file to
      # be in cwd, so chdir into TMP_DIR for the check.
      ( cd "$TMP_DIR" && sha256sum -c "$(basename "$SHA_FILE")" >/dev/null )
      echo "Checksum OK"
    fi

    install_tarball "$TARBALL" "$TAG"
  fi
fi

# ---------------------------------------------------------------------
# Atomic activation: flip `current` -> releases/<tag>
# ---------------------------------------------------------------------
if [[ "$DRY_RUN" == true ]]; then
  CUR_NOW="(none)"
  [[ -L "$CURRENT_LINK" ]] && CUR_NOW=$(readlink "$CURRENT_LINK")
  echo ""
  echo "DRY RUN - would switch current: $CUR_NOW -> releases/$TAG"
else
  # `touch` marks this version as most-recently-activated so rollbacks bubble
  # back to the top of the mtime ordering and survive retention pruning.
  touch "$RELEASES_DIR/$TAG"
  # Relative link text keeps the webroot relocatable. Create-then-rename so
  # the switch is a single atomic rename(2) — visitors see all-old or all-new.
  ln -sfn "releases/$TAG" "$TARGET_DIR/.current.tmp"
  mv -Tf "$TARGET_DIR/.current.tmp" "$CURRENT_LINK"
  echo ""
  echo "Activated: current -> releases/$TAG"
fi

# ---------------------------------------------------------------------
# Retention: keep the $KEEP newest releases, never delete the live one
# ---------------------------------------------------------------------
CURRENT_BASE=""
[[ -L "$CURRENT_LINK" ]] && CURRENT_BASE=$(basename "$(readlink "$CURRENT_LINK")")

if [[ -d "$RELEASES_DIR" ]]; then
  i=0
  while IFS= read -r d; do
    name=$(basename "$d")
    i=$((i + 1))
    if (( i <= KEEP )); then continue; fi
    if [[ "$name" == "$CURRENT_BASE" ]]; then continue; fi
    if [[ "$DRY_RUN" == true ]]; then
      echo "DRY RUN - would prune old release: $name"
    else
      echo "Pruning old release: $name"
      rm -rf "$d"
    fi
  done < <(ls -1dt "$RELEASES_DIR"/*/ 2>/dev/null)
fi

echo ""
if [[ "$DRY_RUN" == true ]]; then
  echo "Done. Dry-run preview of ${TAG} for ${TARGET_DIR}"
else
  echo "Done. Deployed ${TAG} to ${TARGET_DIR} (current -> releases/${TAG})"
fi

if [[ "$LEGACY" == true ]]; then
  echo ""
  echo "Note: legacy flat files (index.html, assets/, …) still sit at the webroot"
  echo "      root from the old deploy. Once nginx points at current/ and you've"
  echo "      verified the site, remove them:  (cd \"$TARGET_DIR\" && rm -rf index.html assets favicon.svg)"
fi
