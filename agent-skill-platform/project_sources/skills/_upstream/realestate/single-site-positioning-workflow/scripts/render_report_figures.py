#!/usr/bin/env python3
"""Render a figures.json manifest into a self-contained ECharts HTML.

Each figure follows the figure-spec schema in
`references/report-figure-spec.zh-CN.md`. ECharts natively covers every
supported type (pie / bar / stacked_bar / line / radar / funnel / scatter /
quadrant / waterfall), so the same manifest that lives inside the Markdown
report also drives a stable HTML deliverable and the Step 7 PPT charts.

Pure standard library; no third-party dependency. ECharts is loaded from a CDN.

Usage:
    python3 render_report_figures.py figures.json -o report-figures.html
"""

from __future__ import annotations

import argparse
import datetime
import html as _html
import json
import re
from pathlib import Path


ECHARTS_CDN = "https://cdn.jsdelivr.net/npm/echarts@5/dist/echarts.min.js"

# data_layer -> visual treatment, so fact / inference / hypothesis read differently.
LAYER_OPACITY = {"fact": 1.0, "inference": 0.65, "hypothesis": 0.4}
LAYER_CLS = {"fact": "fact", "inference": "inf", "hypothesis": "hyp"}
LAYER_LABEL = {"fact": "事实", "inference": "推断", "hypothesis": "假设"}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Render figures.json to an ECharts HTML.")
    parser.add_argument("manifest", help="Path to figures.json (an array of figure-spec objects)")
    parser.add_argument("-o", "--output", required=True, help="Output HTML path")
    parser.add_argument("--title", default="定位报告可视化", help="HTML document title")
    return parser.parse_args()


def load_figures(path: str) -> list[dict]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(data, dict):
        data = data.get("figures", [])
    if not isinstance(data, list):
        raise ValueError("figures manifest must be a JSON array (or {\"figures\": [...]})")
    return data


# The figure-spec -> ECharts option mapping lives in JS so the same logic can be
# reused by any browser-side renderer (HTML deliverable and PPT export alike).
BUILD_OPTION_JS = r"""
var PALETTE = ['#2f6db0','#e1932a','#3f9e7a','#b0533a','#6a5acd',
               '#4aa9c0','#c9577f','#7a8b3a','#9a6cb4','#5b8def'];
function layerOpacity(fig) {
  return ({fact: 1.0, inference: 0.65, hypothesis: 0.4})[fig.data_layer] || 1.0;
}
function layerDashed(fig) { return fig.data_layer === 'hypothesis'; }

function buildOption(fig) {
  var op = layerOpacity(fig);
  var common = { color: PALETTE,
                 title: { text: fig.title || '', left: 'center',
                          textStyle: { fontSize: 15, fontWeight: 600, color: '#1f2a37' } },
                 tooltip: { confine: true },
                 legend: { top: 26, type: 'scroll', textStyle: { color: '#475569' } },
                 grid: { top: 64, left: 48, right: 24, bottom: 40, containLabel: true } };
  switch (fig.type) {
    case 'pie':
      return Object.assign(common, {
        series: [{ type: 'pie', radius: ['35%','65%'], data: fig.data,
                   itemStyle: { opacity: op }, label: { formatter: '{b}: {d}%' } }]
      });
    case 'bar':
    case 'stacked_bar':
      return Object.assign(common, {
        xAxis: { type: 'category', data: fig.categories || [] },
        yAxis: { type: 'value', name: fig.unit || '' },
        series: (fig.series || []).map(function (s) {
          return { name: s.name, type: 'bar',
                   stack: fig.type === 'stacked_bar' ? 'total' : undefined,
                   data: s.data, itemStyle: { opacity: op } };
        })
      });
    case 'line':
      return Object.assign(common, {
        xAxis: { type: 'category', data: fig.categories || [] },
        yAxis: { type: 'value', name: fig.unit || '' },
        series: (fig.series || []).map(function (s) {
          return { name: s.name, type: 'line', data: s.data,
                   lineStyle: { opacity: op, type: layerDashed(fig) ? 'dashed' : 'solid' },
                   itemStyle: { opacity: op } };
        })
      });
    case 'radar':
      return Object.assign(common, {
        radar: { indicator: (fig.indicators || []).map(function (i) {
                   return { name: i.name, max: i.max }; }) },
        series: [{ type: 'radar', data: (fig.series || []).map(function (s) {
                   return { name: s.name, value: s.data }; }),
                   areaStyle: { opacity: op * 0.3 }, lineStyle: { opacity: op } }]
      });
    case 'funnel':
      return Object.assign(common, {
        series: [{ type: 'funnel', sort: 'descending', data: fig.data,
                   itemStyle: { opacity: op }, label: { formatter: '{b}: {c}' } }]
      });
    case 'scatter':
      return Object.assign(common, {
        xAxis: { type: 'value', name: fig.xName || '', scale: true },
        yAxis: { type: 'value', name: fig.yName || '', scale: true },
        series: (fig.series || []).map(function (s) {
          return { name: s.name, type: 'scatter', data: s.data,
                   symbolSize: function (d) { return d[2] ? Math.sqrt(d[2]) : 14; },
                   label: { show: true, formatter: function (p) { return p.data[3] || ''; },
                            position: 'right' },
                   itemStyle: { opacity: op } };
        })
      });
    case 'quadrant':
      var pts = (fig.items || []).map(function (it) { return [it.x, it.y, 0, it.name]; });
      return Object.assign(common, {
        xAxis: { type: 'value', name: fig.xName || '', scale: true },
        yAxis: { type: 'value', name: fig.yName || '', scale: true },
        series: [{ type: 'scatter', data: pts, symbolSize: 16,
                   label: { show: true, formatter: function (p) { return p.data[3] || ''; },
                            position: 'right' },
                   itemStyle: { opacity: op },
                   markLine: { silent: true, symbol: 'none', lineStyle: { type: 'dashed' },
                     data: [ fig.xSplit != null ? { xAxis: fig.xSplit } : null,
                             fig.ySplit != null ? { yAxis: fig.ySplit } : null
                           ].filter(Boolean) } }]
      });
    case 'waterfall':
      var cats = fig.categories || [];
      var vals = fig.values || [];
      var base = [], delta = [], run = 0;
      for (var i = 0; i < vals.length; i++) {
        base.push(vals[i] >= 0 ? run : run + vals[i]);
        delta.push(Math.abs(vals[i]));
        run += vals[i];
      }
      return Object.assign(common, {
        xAxis: { type: 'category', data: cats },
        yAxis: { type: 'value', name: fig.unit || '' },
        series: [
          { type: 'bar', stack: 'wf', itemStyle: { color: 'transparent' }, data: base },
          { type: 'bar', stack: 'wf', data: delta, itemStyle: { opacity: op } }
        ]
      });
    case 'heatmap':
      return Object.assign(common, {
        tooltip: { position: 'top' },
        grid: { height: '58%', top: '14%' },
        xAxis: { type: 'category', data: fig.xCategories || [], splitArea: { show: true } },
        yAxis: { type: 'category', data: fig.yCategories || [], splitArea: { show: true } },
        visualMap: { min: fig.min != null ? fig.min : 0, max: fig.max != null ? fig.max : 100,
                     calculable: true, orient: 'horizontal', left: 'center', bottom: '2%',
                     inRange: { color: ['#e6f2ff', '#1a4a6b'] } },
        series: [{ type: 'heatmap', data: fig.data || [], label: { show: true },
                   itemStyle: { opacity: op } }]
      });
    case 'sankey':
      return Object.assign(common, {
        series: [{ type: 'sankey', data: fig.nodes || [], links: fig.links || [],
                   emphasis: { focus: 'adjacency' }, label: {},
                   lineStyle: { color: 'gradient', opacity: 0.5 * op },
                   itemStyle: { opacity: op } }]
      });
    case 'treemap':
      return Object.assign(common, {
        series: [{ type: 'treemap', data: fig.data || [], roam: false,
                   label: { show: true, formatter: '{b}' },
                   itemStyle: { opacity: op, borderColor: '#fff' } }]
      });
    default:
      return Object.assign(common, {
        graphic: { type: 'text', left: 'center', top: 'middle',
                   style: { text: '未知图表类型: ' + fig.type } } });
  }
}
"""


def _esc(s: object) -> str:
    return _html.escape(str(s)) if s is not None else ""


def _section_key(fid: str) -> str:
    m = re.match(r"fig-(\d+)", fid or "")
    return m.group(1) if m else "x"


def build_html(figures: list[dict], doc_title: str) -> str:
    # Group figures by their id prefix (fig-<N>-*) so the page reads as sections.
    groups: dict[str, list[tuple[int, dict]]] = {}
    layer_counts = {"fact": 0, "inference": 0, "hypothesis": 0}
    for idx, fig in enumerate(figures):
        fid = fig.get("id", f"fig-{idx}")
        groups.setdefault(_section_key(fid), []).append((idx, fig))
        if fig.get("data_layer") in layer_counts:
            layer_counts[fig["data_layer"]] += 1

    def gsort(k: str) -> tuple[int, int]:
        return (0, int(k)) if k.isdigit() else (1, 0)

    nav_items, sections = [], []
    for key, items in sorted(groups.items(), key=lambda kv: gsort(kv[0])):
        label = f"Step {key}" if key.isdigit() else "其他图表"
        sec_id = f"sec-{key}"
        nav_items.append(f'<a href="#{sec_id}">{label}<span>{len(items)}</span></a>')
        cards = []
        for idx, fig in items:
            fid = _esc(fig.get("id", f"fig-{idx}"))
            layer = fig.get("data_layer", "")
            cls = LAYER_CLS.get(layer, "")
            chip = f'<span class="chip chip-{cls}">{LAYER_LABEL.get(layer, "")}</span>' if cls else ""
            foot_bits = []
            if fig.get("source"):
                foot_bits.append(f'来源：{_esc(fig["source"])}')
            if fig.get("unit"):
                foot_bits.append(f'单位：{_esc(fig["unit"])}')
            if fig.get("note"):
                foot_bits.append(_esc(fig["note"]))
            foot = '<div class="foot">' + "　·　".join(foot_bits) + "</div>" if foot_bits else ""
            if fig.get("type") == "external_html":
                path = _esc(fig.get("path", ""))
                body = (
                    f'<iframe class="ext" src="{path}" loading="lazy" '
                    f'sandbox="allow-scripts allow-same-origin allow-popups"></iframe>'
                    if path else
                    '<div class="ext-missing">external_html 缺 path 字段</div>'
                )
            else:
                body = f'<div class="chart" id="chart-{idx}"></div>'
            caption_raw = fig.get("caption", "")
            caption = f'<div class="caption">{_esc(caption_raw)}</div>' if caption_raw else '<div class="caption caption-missing">缺结论 caption（≤30 字，"这张图说明 X，因此 Y"）</div>'
            cards.append(
                f'<article class="card">'
                f'<div class="card-head"><span class="fid">{fid}</span>'
                f'<span class="title">{_esc(fig.get("title", ""))}</span>{chip}</div>'
                f'{body}{caption}{foot}'
                f"</article>"
            )
        sections.append(
            f'<section id="{sec_id}"><h2>{label}'
            f'<span class="badge">{len(items)} 图</span></h2>'
            f'<div class="grid">{"".join(cards)}</div></section>'
        )

    figures_json = json.dumps(figures, ensure_ascii=False)
    today = datetime.date.today().isoformat()
    subtitle = (f"共 {len(figures)} 张图　·　事实 {layer_counts['fact']} / "
                f"推断 {layer_counts['inference']} / 假设 {layer_counts['hypothesis']}　·　{today}")
    legend = (
        '<span class="chip chip-fact">事实</span>'
        '<span class="chip chip-inf">推断</span>'
        '<span class="chip chip-hyp">假设</span>'
        '<span class="legend-note">实色=事实 · 半透明=推断 · 浅色=假设</span>'
    )
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_esc(doc_title)}</title>
<script src="{ECHARTS_CDN}"></script>
<style>
  :root {{ --ink:#1f2a37; --muted:#64748b; --line:#e6e9ef; --bg:#f4f6f9;
           --fact:#2f6db0; --inf:#e1932a; --hyp:#94a3b8; }}
  * {{ box-sizing: border-box; }}
  body {{ font-family: -apple-system, "PingFang SC", "Microsoft YaHei", sans-serif;
          margin: 0; background: var(--bg); color: var(--ink); }}
  header {{ background: linear-gradient(120deg,#1f3a5f,#2f6db0); color:#fff;
            padding: 22px 28px; }}
  header h1 {{ margin: 0 0 6px; font-size: 22px; }}
  header .sub {{ font-size: 13px; opacity: .9; }}
  header .legend {{ margin-top: 12px; display:flex; gap:8px; align-items:center; flex-wrap:wrap; }}
  header .legend-note {{ font-size: 12px; opacity: .85; margin-left: 4px; }}
  nav {{ position: sticky; top: 0; z-index: 9; background:#fff; border-bottom:1px solid var(--line);
         padding: 8px 28px; display:flex; gap:6px; flex-wrap:wrap; }}
  nav a {{ font-size: 13px; color: var(--muted); text-decoration:none; padding: 4px 10px;
           border-radius: 6px; }}
  nav a:hover {{ background: var(--bg); color: var(--ink); }}
  nav a span {{ margin-left:5px; font-size:11px; color:#fff; background:var(--fact);
                border-radius:8px; padding:0 6px; }}
  main {{ padding: 8px 28px 40px; }}
  section h2 {{ font-size: 16px; margin: 26px 0 12px; padding-left:10px;
                border-left: 4px solid var(--fact); }}
  section h2 .badge {{ font-size:12px; color:var(--muted); font-weight:400; margin-left:8px; }}
  .grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(440px, 1fr)); gap: 16px; }}
  .card {{ background:#fff; border:1px solid var(--line); border-radius:10px;
           padding: 12px 14px 10px; box-shadow: 0 1px 3px rgba(15,23,42,.06); }}
  .card-head {{ display:flex; align-items:center; gap:8px; margin-bottom:4px; }}
  .card-head .fid {{ font-size:11px; color:var(--muted); font-family: ui-monospace, monospace; }}
  .card-head .title {{ font-size:13px; font-weight:600; flex:1; }}
  .chip {{ font-size:11px; color:#fff; border-radius:8px; padding:1px 8px; white-space:nowrap; }}
  .chip-fact {{ background: var(--fact); }}
  .chip-inf {{ background: var(--inf); }}
  .chip-hyp {{ background: var(--hyp); }}
  .chart {{ width:100%; height: 360px; }}
  .caption {{ font-size:12px; color:var(--ink); margin-top:6px; line-height:1.5; padding:6px 10px;
              background:#f8fafc; border-left:3px solid var(--fact); border-radius:0 4px 4px 0; }}
  .caption-missing {{ color:#b91c1c; background:#fef2f2; border-left-color:#dc2626; font-style:italic; }}
  .ext {{ width:100%; height: 420px; border:0; border-radius:6px; background:#fff; }}
  .ext-missing {{ width:100%; height: 360px; display:flex; align-items:center; justify-content:center;
                  color:#b91c1c; font-size:12px; background:#fef2f2; border:1px dashed #fca5a5; border-radius:6px; }}
  .foot {{ font-size:11px; color:var(--muted); margin-top:4px; line-height:1.5; }}
  footer {{ text-align:center; color:var(--muted); font-size:12px; padding: 20px; }}
  @media print {{
    nav {{ display:none; }} header {{ -webkit-print-color-adjust: exact; print-color-adjust: exact; }}
    .grid {{ grid-template-columns: 1fr 1fr; }} .card {{ break-inside: avoid; }}
  }}
</style>
</head>
<body>
<header>
  <h1>{_esc(doc_title)}</h1>
  <div class="sub">{subtitle}</div>
  <div class="legend">{legend}</div>
</header>
<nav>{''.join(nav_items)}</nav>
<main>{''.join(sections)}</main>
<footer>由 render_report_figures.py 渲染 · 数据来源见各图脚注 · 图表内容详见母版报告</footer>
<script>
{BUILD_OPTION_JS}
var FIGURES = {figures_json};
var charts = [];
FIGURES.forEach(function (fig, idx) {{
  if (fig.type === 'external_html') return;
  var el = document.getElementById('chart-' + idx);
  if (!el) return;
  var chart = echarts.init(el);
  chart.setOption(buildOption(fig));
  charts.push(chart);
  if (window.ResizeObserver) {{
    new ResizeObserver(function () {{ chart.resize(); }}).observe(el);
  }}
}});
window.addEventListener('resize', function () {{ charts.forEach(function (c) {{ c.resize(); }}); }});
</script>
</body>
</html>
"""


def main() -> None:
    args = parse_args()
    figures = load_figures(args.manifest)
    html = build_html(figures, args.title)
    Path(args.output).write_text(html, encoding="utf-8")
    print(f"Rendered {len(figures)} figures -> {args.output}")


if __name__ == "__main__":
    main()
