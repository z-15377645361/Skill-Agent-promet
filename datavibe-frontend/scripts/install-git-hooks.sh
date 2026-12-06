#!/bin/bash
# Symlink every file under scripts/git-hooks/ into .git/hooks/.
# Idempotent — re-running is safe.

set -e

REPO_ROOT=$(cd "$(dirname "$0")/.." && pwd)
SRC_DIR="$REPO_ROOT/scripts/git-hooks"
DST_DIR="$REPO_ROOT/.git/hooks"

if [ ! -d "$DST_DIR" ]; then
    echo "Error: $DST_DIR not found — is this a git repo?" >&2
    exit 1
fi

if [ ! -d "$SRC_DIR" ]; then
    echo "Error: $SRC_DIR not found" >&2
    exit 1
fi

count=0
for src in "$SRC_DIR"/*; do
    [ -f "$src" ] || continue
    name=$(basename "$src")
    chmod +x "$src"
    ln -sf "../../scripts/git-hooks/$name" "$DST_DIR/$name"
    echo "[install-git-hooks] linked .git/hooks/$name -> ../../scripts/git-hooks/$name"
    count=$((count + 1))
done

if [ "$count" -eq 0 ]; then
    echo "[install-git-hooks] no hooks found in $SRC_DIR"
else
    echo "[install-git-hooks] $count hook(s) installed"
fi
