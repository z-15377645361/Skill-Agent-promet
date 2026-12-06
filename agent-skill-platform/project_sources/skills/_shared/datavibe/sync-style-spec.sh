#!/usr/bin/env bash
# 把 HTML 风格规范 canonical 同步到所有 datavibe skill 的 references/ 副本。
# canonical: project_sources/skills/_shared/datavibe/html-style-spec.md
# 改完 canonical 后跑一次本脚本即可。
# tests/unit/test_skill_shared_assets.py 会校验所有副本与 canonical 一致，漂移即 CI 失败。
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
canonical="$here/html-style-spec.md"
skills_dir="$(cd "$here/../.." && pwd)"   # project_sources/skills

if [[ ! -f "$canonical" ]]; then
  echo "找不到 canonical：$canonical" >&2
  exit 1
fi

targets=(
  workflow/datavibe-research-orchestrator
  workflow/datavibe-workshop-product
  workflow/datavibe-workshop-marketing
  workflow/datavibe-workshop-brand
  workflow/datavibe-workshop-channel
  workflow/datavibe-workshop-pricing
)

for t in "${targets[@]}"; do
  dest="$skills_dir/$t/references"
  mkdir -p "$dest"
  cp "$canonical" "$dest/html-style-spec.md"
  echo "synced → $t/references/html-style-spec.md"
done

echo "done. ${#targets[@]} 份副本已与 canonical 一致。"
