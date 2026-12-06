#!/usr/bin/env bash
# 把 HTML 风格规范主文件同步到所有工坊副本。
# 改完主文件（datavibe-research-orchestrator/references/html-style-spec.md）后，跑一次本脚本即可。
set -euo pipefail

suite_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
master="$suite_dir/datavibe-research-orchestrator/references/html-style-spec.md"

if [[ ! -f "$master" ]]; then
  echo "找不到主文件：$master" >&2
  exit 1
fi

for w in product marketing brand channel pricing; do
  dest="$suite_dir/datavibe-workshop-$w/references"
  mkdir -p "$dest"
  cp "$master" "$dest/html-style-spec.md"
  echo "synced → datavibe-workshop-$w/references/html-style-spec.md"
done

echo "done. 5 份副本已与主文件一致。"
