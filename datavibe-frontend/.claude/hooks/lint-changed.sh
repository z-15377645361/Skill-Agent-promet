#!/usr/bin/env bash
#
# PostToolUse hook — AI-agent quality gate (the "阻断链路").
#
# After Claude edits a TS/TSX file under src/, run eslint on just that file
# with zero-warning tolerance. A non-zero exit (code 2) feeds the lint output
# back to the agent so it fixes the issue in the SAME turn, instead of the
# error surfacing later at the pre-commit hook or in CI. This puts the AI
# behind the exact same gate as a human committer.
#
# Single-file eslint keeps it fast (~1s). Full typecheck / component tests
# stay at pre-commit, where running the whole suite is worth the latency.

set -euo pipefail

# The tool-call payload arrives as JSON on stdin. Parse with node (always
# present in this project) rather than assuming jq is installed.
file="$(node -e 'let s="";process.stdin.on("data",d=>s+=d).on("end",()=>{try{process.stdout.write((JSON.parse(s).tool_input||{}).file_path||"")}catch(e){}})')"

[ -z "$file" ] && exit 0

# Only TS/TSX, and only inside src/ (eslint config ignores configs/dist).
case "$file" in
  *.ts | *.tsx) ;;
  *) exit 0 ;;
esac
case "$file" in
  */src/* | src/*) ;;
  *) exit 0 ;;
esac

cd "${CLAUDE_PROJECT_DIR:-.}"

if ! out="$(npx eslint --max-warnings 0 "$file" 2>&1)"; then
  {
    echo "ESLint failed on ${file} — fix these before continuing:"
    echo "$out"
  } >&2
  exit 2
fi

exit 0
