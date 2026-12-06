#!/usr/bin/env python3
"""CSIP marker 健康报表 —— 按需运行的 audit 聚合（tier 3）。

把 ``logs/agent_audit.log*`` 里的 ``STATE_SOURCE`` 行滚成命中率指标，跟
``docs/91.design-rationale.md §15.4`` 的生产基线对比，标出偏离的行。

**这是 grep cookbook 级的按需报表，不是 ops 告警 / dashboard / SLO。**
不挂 cron、不发告警、不写第二个 sink——人工跑、看输出、判断。早期阶段
observability 止步于此（见用户偏好 early-stage-no-ops）。

用法::

    uv run scripts/marker_health.py                  # 默认扫 logs/agent_audit.log*
    uv run scripts/marker_health.py --by-skill       # 额外按 skill 分组
    uv run scripts/marker_health.py --by-project     # 额外按 project 分组
    uv run scripts/marker_health.py --by-upstream    # 额外按 upstream 分组（qwen vs 默认）
    uv run scripts/marker_health.py --by-day         # 额外按日期分组
    uv run scripts/marker_health.py logs/agent_audit.log.2026-05-28  # 指定文件

非默认上游（qwen 经 litellm 代理）会让复杂 CSIP 工作流命中率下降；用
``--by-upstream`` / ``--by-project`` 把被路由的项目（如 realestate→qwen）单独
拎出来跟 §15.4 基线比。``upstream`` 字段是可靠判据——``model`` 在代理下读到的
是声明的 Anthropic 名，区分不出实际上游。

口径（对齐 §15.4，turn.py STATE_SOURCE emit 语义）：

- ``source`` ∈ {prose, tool_use, none}；``none`` = 两个通道都没解出 = unstructured
- ``retry=True`` = 首发没解出、触发了 nudge 重试
- **首发命中**   = ``retry=False AND source != none``（不需 retry 就 commit 了 state）
- **触发 retry** = ``retry=True``
- **不可恢复**   = ``source == none``（retry 后仍 miss，业务降级 unstructured）

§15.4 基线：首发 65–75% / 触发 retry 25–35% / 不可恢复 15–20%。
"""

from __future__ import annotations

import argparse
import glob
import re
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

# §15.4 生产基线 —— 低于 first_shot 下限 / 高于 unrecoverable 上限时报表打 ⚠
BASELINE_FIRST_SHOT_MIN = 0.65
BASELINE_UNRECOVERABLE_MAX = 0.20

_KV_RE = re.compile(r"(\w+)=(\S+)")
_TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})")


def parse_state_source_line(line: str) -> Optional[dict]:
    """Parse one ``STATE_SOURCE`` audit line into a flat dict.

    Returns ``None`` for any line that isn't a STATE_SOURCE row. The date
    (``YYYY-MM-DD`` prefix) is added as ``_date`` for ``--by-day`` grouping.
    """
    if "STATE_SOURCE" not in line:
        return None
    fields = dict(_KV_RE.findall(line))
    if "source" not in fields:
        return None
    ts = _TS_RE.match(line)
    if ts:
        fields["_date"] = ts.group(1)
    return fields


@dataclass
class Bucket:
    """Running counts for one group (overall / one skill / one day)."""

    total: int = 0
    first_shot: int = 0       # retry=False AND source != none
    retried: int = 0          # retry=True
    unrecoverable: int = 0    # source == none
    source_counts: dict = field(default_factory=lambda: defaultdict(int))
    dual_emission: int = 0    # prose_also=true

    def add(self, row: dict) -> None:
        self.total += 1
        source = row.get("source", "none")
        retried = row.get("retry", "False") == "True"
        self.source_counts[source] += 1
        if retried:
            self.retried += 1
        if source == "none":
            self.unrecoverable += 1
        elif not retried:
            self.first_shot += 1
        if row.get("prose_also") == "true":
            self.dual_emission += 1

    def _rate(self, n: int) -> float:
        return n / self.total if self.total else 0.0

    @property
    def first_shot_rate(self) -> float:
        return self._rate(self.first_shot)

    @property
    def retry_rate(self) -> float:
        return self._rate(self.retried)

    @property
    def unrecoverable_rate(self) -> float:
        return self._rate(self.unrecoverable)


def aggregate(rows: Iterable[dict], key: Optional[str] = None) -> dict[str, Bucket]:
    """Fold rows into buckets. ``key=None`` → single ``"ALL"`` bucket;
    otherwise group by ``row[key]`` (missing → ``"-"``)."""
    buckets: dict[str, Bucket] = defaultdict(Bucket)
    for row in rows:
        group = "ALL" if key is None else row.get(key, "-")
        buckets[group].add(row)
    return dict(buckets)


def _iter_rows(paths: list[str]) -> Iterable[dict]:
    for path in paths:
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    row = parse_state_source_line(line)
                    if row is not None:
                        yield row
        except OSError as exc:  # noqa: PERF203 — report and continue
            print(f"  (skip {path}: {exc})", file=sys.stderr)


def _flag(bucket: Bucket) -> str:
    bad = (
        bucket.first_shot_rate < BASELINE_FIRST_SHOT_MIN
        or bucket.unrecoverable_rate > BASELINE_UNRECOVERABLE_MAX
    )
    return "⚠" if bad else " "


def render(buckets: dict[str, Bucket], title: str) -> str:
    lines = [f"\n## {title}"]
    lines.append(
        f"  {'group':<34} {'turns':>6} {'first_shot':>11} "
        f"{'retry':>7} {'unrecov':>8}  src(prose/tool/none)  dual"
    )
    for name in sorted(buckets, key=lambda k: (k != "ALL", k)):
        b = buckets[name]
        sc = b.source_counts
        src = f"{sc.get('prose', 0)}/{sc.get('tool_use', 0)}/{sc.get('none', 0)}"
        lines.append(
            f"{_flag(b)} {name[:34]:<34} {b.total:>6} "
            f"{b.first_shot_rate:>10.1%} {b.retry_rate:>6.1%} "
            f"{b.unrecoverable_rate:>7.1%}  {src:>18}  {b.dual_emission:>4}"
        )
    return "\n".join(lines)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="CSIP marker health report from audit logs (tier 3)",
    )
    parser.add_argument(
        "paths", nargs="*",
        help="audit log files (default: logs/agent_audit.log*)",
    )
    parser.add_argument("--by-skill", action="store_true", help="group by skill")
    parser.add_argument("--by-day", action="store_true", help="group by date")
    parser.add_argument("--by-project", action="store_true", help="group by project")
    # ``upstream`` is the reliable slice for non-default routing (qwen via the
    # litellm proxy) — ``model`` reads the declared Anthropic name even when a
    # third party served the turn. Use --by-project / --by-upstream to check a
    # routed project against the §15.4 baseline; --by-model stays advisory.
    parser.add_argument("--by-upstream", action="store_true", help="group by upstream label")
    parser.add_argument("--by-model", action="store_true", help="group by model (advisory; see --by-upstream)")
    args = parser.parse_args(argv)

    paths = args.paths or sorted(glob.glob(str(Path("logs") / "agent_audit.log*")))
    if not paths:
        print("no audit logs found (looked for logs/agent_audit.log*)", file=sys.stderr)
        return 2

    rows = list(_iter_rows(paths))
    if not rows:
        print("no STATE_SOURCE rows in the given logs", file=sys.stderr)
        return 1

    print(f"scanned {len(paths)} file(s), {len(rows)} STATE_SOURCE row(s)")
    print(
        f"baseline §15.4: first_shot ≥{BASELINE_FIRST_SHOT_MIN:.0%}, "
        f"unrecoverable ≤{BASELINE_UNRECOVERABLE_MAX:.0%}  (⚠ = breached)"
    )
    print(render(aggregate(rows), "OVERALL"))
    if args.by_skill:
        print(render(aggregate(rows, "skill"), "BY SKILL"))
    if args.by_project:
        print(render(aggregate(rows, "project"), "BY PROJECT"))
    if args.by_upstream:
        print(render(aggregate(rows, "upstream"), "BY UPSTREAM"))
    if args.by_model:
        print(render(aggregate(rows, "model"), "BY MODEL"))
    if args.by_day:
        print(render(aggregate(rows, "_date"), "BY DAY"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
