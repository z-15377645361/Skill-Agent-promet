#!/usr/bin/env python3
"""Audit single-site-positioning outputs against the skill's hard rules.

Turns the machine-checkable part of `references/quality-checklist.md` into
pass/fail, so structural drift (all-bar charts, missing figures, 3 decks,
dropped competitors, fabricated figure ids in the PPT) is caught automatically
instead of relying on the model following prose instructions.

It does NOT judge content quality (whether a tone keyword is justified, whether
data is real, whether the analysis is insightful) — those still need human review.
A green audit is a necessary, not sufficient, condition.

Usage:
    python3 audit_outputs.py --figures figures.json \
        [--report master_report.md] [--ppt ppt_plan.md] \
        [--competitors "金隅花溪云锦,中铁建花语璟云"]

Exit code: 0 if no FAIL, 1 if any FAIL (WARN does not fail the build).
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

ALLOWED_TYPES = {
    "pie",
    "bar",
    "stacked_bar",
    "line",
    "quadrant",
    "radar",
    "funnel",
    "scatter",
    "waterfall",
    "heatmap",
    "sankey",
    "treemap",
    "external_html",
}
# Required fields per chart type (beyond the universal id/type/data_layer/source).
TYPE_FIELDS = {
    "pie": ["data"],
    "funnel": ["data"],
    "treemap": ["data"],
    "bar": ["categories", "series"],
    "stacked_bar": ["categories", "series"],
    "line": ["categories", "series"],
    "radar": ["indicators", "series"],
    "scatter": ["series"],
    "quadrant": ["items"],
    "waterfall": ["categories", "values"],
    "heatmap": ["xCategories", "yCategories", "data"],
    "sankey": ["nodes", "links"],
    "external_html": ["path"],
}
LAYERS = {"fact", "inference", "hypothesis"}
BAR_RATIO_LIMIT = 0.30
REPORT_CHAPTERS = [f"第 {i} 章" for i in range(1, 10)]

# 受限词表（visualization-spec.zh-CN.md 硬规则 3）—— PPT「拟用图表」字段只能从此处选
ALLOWED_CHART_VOCAB = ALLOWED_TYPES | {
    "map",
    "chord",
    "sunburst",
    "bubble",
    "box",
    "tornado",
    "grouped_bar",
    "area",
    "timeline",
    "matrix_table",
    "card",
}
# 应该 heatmap 的命名特征（硬规则 1：矩阵必须色块化）
MATRIX_NAMING_RE = re.compile(r"矩阵|mapping|适配|覆盖|对标|互斥|交叉", re.I)
# PPT 含糊词（视为图缺失）
VAGUE_CHART_RE = re.compile(r"(?:[^a-z_])(?:[A-Za-z一-鿿]+?)(?:图)(?!表)")
# 受限词表里的中文/英文别名 → 标准类型
CHART_ALIASES = {
    "热力图": "heatmap",
    "热力": "heatmap",
    "色块": "heatmap",
    "桑基": "sankey",
    "桑基图": "sankey",
    "弦图": "chord",
    "雷达": "radar",
    "雷达图": "radar",
    "瀑布": "waterfall",
    "瀑布图": "waterfall",
    "漏斗": "funnel",
    "漏斗图": "funnel",
    "散点": "scatter",
    "散点图": "scatter",
    "气泡": "bubble",
    "气泡图": "bubble",
    "树图": "treemap",
    "矩形树图": "treemap",
    "旭日图": "sunburst",
    "饼图": "pie",
    "环形图": "pie",
    "条形图": "bar",
    "柱状图": "bar",
    "堆叠条": "stacked_bar",
    "堆叠条形图": "stacked_bar",
    "分组条": "grouped_bar",
    "分组条形图": "grouped_bar",
    "折线": "line",
    "折线图": "line",
    "面积图": "area",
    "四象限": "quadrant",
    "象限图": "quadrant",
    "龙卷风": "tornado",
    "龙卷风图": "tornado",
    "箱线图": "box",
    "地图": "map",
    "等时圈地图": "external_html",
    "等时圈": "external_html",
    "时间线": "timeline",
    "甘特": "timeline",
    "卡片": "card",
    "对照表": "matrix_table",
}
# "测试"排除合法的"压力测试"；test/demo 用词边界避免误伤英文词内片段
PLACEHOLDER_RE = re.compile(
    r"(?<!压力)测试|示例|占位|样例|待填|todo|placeholder|\btest\b|\bdemo\b|xxx", re.I
)

results: list[tuple[str, str]] = []  # (level, message)


def add(level: str, msg: str) -> None:
    results.append((level, msg))


def _norm(s: object) -> str:
    """Normalize a name for loose matching: drop spaces and separators."""
    return re.sub(r"[\s·•・.\-—_]", "", str(s))


def _labels(f: dict) -> list[str]:
    """Collect all human-readable labels in a figure for placeholder scanning."""
    out = [str(f.get("title", ""))]
    for d in f.get("data", []) or []:
        if isinstance(d, dict):
            out.append(str(d.get("name", "")))
        elif isinstance(d, list):
            out += [x for x in d if isinstance(x, str)]
    for s in f.get("series", []) or []:
        out.append(str(s.get("name", "")))
        for d in s.get("data", []) or []:
            if isinstance(d, list):
                out += [x for x in d if isinstance(x, str)]
    for it in f.get("items", []) or []:
        out.append(str(it.get("name", "")))
    for n in f.get("nodes", []) or []:
        out.append(str(n.get("name", "")))
    for key in ("xCategories", "yCategories", "categories"):
        out += [str(c) for c in (f.get(key, []) or [])]
    return [x for x in out if x]


def _parse_chapter_figure_list(chapter_text: str) -> list[dict[str, str]]:
    """Parse a `## 本章应出图` table; each row: figure-id / 类型 / 图名 / 来源."""
    m = re.search(r"##\s*本章应出图\s*\n([\s\S]+?)(?=\n##\s|\Z)", chapter_text)
    if not m:
        return []
    block = m.group(1)
    rows = []
    for line in block.split("\n"):
        if not line.startswith("|"):
            continue
        cells = [c.strip().strip("`") for c in line.strip("|").split("|")]
        if len(cells) < 4 or cells[0].startswith("-") or cells[0] in ("figure-id",):
            continue
        if not re.match(r"fig-[\w\-]+$", cells[0]):
            continue
        rows.append(
            {"id": cells[0], "type": cells[1], "name": cells[2], "source": cells[3]}
        )
    return rows


def audit_figures(path: str) -> list[dict]:
    try:
        figs = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as e:
        add("FAIL", f"figures.json 文件读取失败: {e}")
        return []
    except json.JSONDecodeError as e:
        add("FAIL", f"figures.json JSON 解析失败: {e}")
        return []
    if isinstance(figs, dict):
        figs = figs.get("figures", [])
    if not isinstance(figs, list) or not figs:
        add("FAIL", "figures.json 不是非空数组")
        return []

    ids: dict[str, int] = {}
    bar_n = 0
    for i, f in enumerate(figs):
        tag = f.get("id", f"#{i}")
        t = f.get("type")
        if t == "bar":
            bar_n += 1
        if t not in ALLOWED_TYPES:
            add("FAIL", f"{tag}: 非法 type «{t}»")
        for field in ("id", "type", "data_layer", "source"):
            if not f.get(field):
                add("FAIL", f"{tag}: 缺通用字段 «{field}»")
        if f.get("data_layer") and f["data_layer"] not in LAYERS:
            add(
                "FAIL",
                f"{tag}: data_layer «{f['data_layer']}» 非法（应 fact/inference/hypothesis）",
            )
        # 特定陷阱：heatmap 写成了 ECharts 原生的 xAxis/yAxis（会渲染空白）
        if (
            t == "heatmap"
            and ("xAxis" in f or "yAxis" in f)
            and not (f.get("xCategories") and f.get("yCategories"))
        ):
            add(
                "FAIL",
                f"{tag}: heatmap 用了 xAxis/yAxis，应改名为 xCategories/yCategories（否则渲染空白）",
            )
        else:
            for field in TYPE_FIELDS.get(t, []):
                if not f.get(field):
                    add("FAIL", f"{tag} ({t}): 缺类型必填字段 «{field}»")
        # 占位/测试标签泄漏到成品
        for lab in _labels(f):
            if PLACEHOLDER_RE.search(lab):
                add("WARN", f"{tag}: 疑似占位/测试标签「{lab}」，成品应清理")
        # 结论 caption（visualization-spec 通用原则要求）
        cap = (f.get("caption") or "").strip()
        if not cap:
            add(
                "WARN",
                f"{tag}: 缺结论 caption（≤30 字，'这张图说明 X，因此 Y'）——读图人不该猜",
            )
        elif len(cap) > 60:
            add("WARN", f"{tag}: caption 过长 ({len(cap)} 字)，建议 ≤30 字结论")
        # 硬规则 1：矩阵命名必须 heatmap
        title = str(f.get("title") or "")
        if MATRIX_NAMING_RE.search(title) and t not in {"heatmap", "matrix_table"}:
            add(
                "WARN",
                f"{tag}: 标题含「矩阵/对标/覆盖/适配」但 type=«{t}» — 硬规则 1 要求色块 heatmap，不要 markdown 表",
            )
        if f.get("id"):
            ids[f["id"]] = ids.get(f["id"], 0) + 1

    for fid, n in ids.items():
        if n > 1:
            add("WARN", f"figure id 重复 {n} 次: {fid}")

    total = len(figs)
    ratio = bar_n / total if total else 0
    if ratio > BAR_RATIO_LIMIT:
        add(
            "WARN",
            f"bar 占比 {bar_n}/{total}={ratio:.0%} 超 {BAR_RATIO_LIMIT:.0%}"
            " — 逐图复核选型：矩阵→heatmap / 映射→sankey / 等时圈→地图 / 事实→表格",
        )
    else:
        add("PASS", f"bar 占比 {bar_n}/{total}={ratio:.0%}（≤{BAR_RATIO_LIMIT:.0%}）")

    # 图表穿插自检：figure-id 前缀（fig-N-*）应覆盖多个章节，避免集中在尾部
    chapter_prefixes: set[str] = set()
    for f in figs:
        fid = str(f.get("id", ""))
        m = re.match(r"fig-(\d+)-", fid)
        if m:
            chapter_prefixes.add(m.group(1))
    if total >= 5 and len(chapter_prefixes) < 5:
        add(
            "WARN",
            f"图表分布过窄：{total} 张图只覆盖 {len(chapter_prefixes)} 个章节前缀 ({sorted(chapter_prefixes)}) — "
            "硬要求 3 + 5 要求图表穿插，不允许集中尾部或集中 Step 7",
        )
    elif chapter_prefixes:
        add(
            "PASS",
            f"图表分布覆盖 {len(chapter_prefixes)} 个章节前缀 ({sorted(chapter_prefixes)})",
        )

    add("PASS", f"figures.json 共 {total} 张，字段校验完成")
    return figs


def audit_report(path: str, fig_ids: set[str]) -> list[dict[str, str]]:
    """Returns the union of all chapters' declared figure rows (for cross-check)."""
    text = Path(path).read_text(encoding="utf-8")
    missing = [c for c in REPORT_CHAPTERS if c not in text]
    if missing:
        add("WARN", f"母版报告缺章节标题: {', '.join(missing)}")
    else:
        add("PASS", "母版报告 9 章标题齐全")

    # 每章是否有内嵌图块（figure-spec 代码块或"图 N-"引用）+ 本章应出图块
    chapters = re.split(r"(?=##\s*第 \d+ 章)", text)
    all_declared: list[dict[str, str]] = []
    for ch in chapters:
        m = re.match(r"##\s*(第 \d+ 章[^\n]*)", ch.strip())
        if not m:
            continue
        name = m.group(1).strip()
        if "```figure-spec" not in ch and not re.search(r"图\s*\d+-\d+", ch):
            add("WARN", f"«{name}» 没有内嵌图块或图引用")
        # 硬规则 4：每章必须有 ## 本章应出图 清单
        declared = _parse_chapter_figure_list(ch)
        if not declared:
            add("FAIL", f"«{name}» 缺 `## 本章应出图` 清单（硬规则 4）")
            continue
        all_declared.extend(declared)
        for row in declared:
            fid = row["id"]
            if fid not in fig_ids:
                add("FAIL", f"«{name}» 应出图 {fid} 未在 figures.json 注册")
            # 硬规则 3：类型必须在受限词表内
            chart_type = row["type"].lower()
            if (
                chart_type
                and chart_type not in ALLOWED_CHART_VOCAB
                and chart_type not in CHART_ALIASES
            ):
                add(
                    "WARN",
                    f"«{name}» {fid} 类型 «{row['type']}» 不在受限词表（硬规则 3）",
                )
            # 硬规则 1：矩阵命名要 heatmap
            if MATRIX_NAMING_RE.search(row["name"]) and chart_type not in {
                "heatmap",
                "matrix_table",
                "热力图",
                "热力",
            }:
                add(
                    "WARN",
                    f"«{name}» {fid} 名含「矩阵/对标/覆盖」但类型 «{row['type']}» 非 heatmap（硬规则 1）",
                )

    if all_declared:
        add("PASS", f"母版报告各章「本章应出图」共声明 {len(all_declared)} 张图")

    if not all(k in text for k in ("事实", "推断", "假设")):
        add("WARN", "母版报告未见完整「事实/推断/假设」三层标记")
    else:
        add("PASS", "母版报告含三层分层标记")

    # 产品定位章关键内容
    if "第 8 章" in text:
        for kw in ("项目调性", "面积段"):
            if kw not in text:
                add("WARN", f"产品定位章未见关键内容: {kw}")
    return all_declared


def audit_ppt(path: str, fig_ids: set[str]) -> None:
    text = Path(path).read_text(encoding="utf-8")
    refs = set(re.findall(r"fig-[\w\-]+", text))
    ghost = sorted(r for r in refs if r not in fig_ids)
    if ghost:
        add("FAIL", f"PPT 引用了 figures.json 之外的图（临场造图）: {', '.join(ghost)}")
    elif refs:
        add("PASS", f"PPT 引用的 {len(refs)} 个 figure id 全部存在于 figures.json")
    else:
        add("WARN", "PPT 计划里没发现 figure id 引用（每页应引用 figures.json 的图）")

    if (
        re.search(r"[3三]\s*份\s*PPT", text)
        and "不再" not in text
        and "而非" not in text
    ):
        add("WARN", "PPT 计划疑似仍是 3 份（应为单份分对象章节）")

    # 硬规则 3：PPT「拟用图表」字段必须在受限词表
    vague_hits: list[str] = []
    for line in text.split("\n"):
        if not line.startswith("|") or "拟用图表" in line:
            continue
        for cell in line.split("|"):
            cell = cell.strip()
            if not cell or not VAGUE_CHART_RE.search(" " + cell):
                continue
            # 过滤已知合法别名
            norm_hit = False
            for alias in CHART_ALIASES:
                if alias in cell:
                    norm_hit = True
                    break
            if not norm_hit:
                # 提取 "XX图" 子串
                m = re.search(r"([A-Za-z一-鿿]+图)", cell)
                if m:
                    vague_hits.append(m.group(1))
    vague_hits = sorted(set(vague_hits))
    if vague_hits:
        add(
            "WARN",
            f"PPT 拟用图表含含糊词 {vague_hits[:6]}{'…' if len(vague_hits) > 6 else ''} — 硬规则 3 要求受限词表，不允许「XX图/结构图/趋势图」等",
        )


def audit_competitors(names: str, report: str | None, figs: list[dict]) -> None:
    raw = (Path(report).read_text(encoding="utf-8") if report else "") + json.dumps(
        figs, ensure_ascii=False
    )
    hay = _norm(raw)  # 归一化：去掉空格/·/-等，减少变体误报
    for nm in [n.strip() for n in names.split(",") if n.strip()]:
        # 候选：原名 + 去掉"及未来二期/及二期"等尾巴的核心名
        cands = {nm, re.sub(r"(及|与|、).*$", "", nm)}
        found = any(_norm(c) and _norm(c) in hay for c in cands)
        if found:
            add("PASS", f"竞品已纳入: {nm}")
        else:
            add(
                "WARN",
                f"竞品「{nm}」未匹配到 — 注意「玖/九、·、及未来二期」等变体，请人工确认是否真漏",
            )


def main() -> int:
    p = argparse.ArgumentParser(description="Audit single-site-positioning outputs.")
    p.add_argument("--figures", required=True, help="figures.json 路径")
    p.add_argument("--report", help="母版 MD 报告路径")
    p.add_argument("--ppt", help="Step 7 PPT 计划（含 figure id 引用）路径")
    p.add_argument("--competitors", help="用户在 Step 0 提供的竞品名，逗号分隔")
    args = p.parse_args()

    figs = audit_figures(args.figures)
    fig_ids = {f.get("id") for f in figs if f.get("id")}
    if args.report:
        audit_report(args.report, fig_ids)
    if args.ppt:
        audit_ppt(args.ppt, fig_ids)
    if args.competitors:
        audit_competitors(args.competitors, args.report, figs)

    fails = [m for lvl, m in results if lvl == "FAIL"]
    warns = [m for lvl, m in results if lvl == "WARN"]
    order = {"FAIL": 0, "WARN": 1, "PASS": 2}
    for lvl, msg in sorted(results, key=lambda r: order[r[0]]):
        mark = {"FAIL": "[FAIL]", "WARN": "[WARN]", "PASS": "[PASS]"}[lvl]
        print(f"{mark} {msg}")

    print("\n=== 汇总 ===")
    print(
        f"FAIL {len(fails)} · WARN {len(warns)} · PASS {sum(1 for level, _ in results if level == 'PASS')}"
    )
    if fails:
        print("结论：不通过 — 有硬错，必须就地修复后重跑审计。")
        return 1
    if warns:
        print("结论：有警告 — 逐条判断「改 或 保留+写理由」；硬结构无误。")
        return 0
    print("结论：通过（结构层）。注意：审计绿≠内容对，调性/数据真实性/洞察仍需人审。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
