#!/usr/bin/env python3
"""把母版 .md 正文 + figures.json 合并渲染成单文件咨询报告 HTML。

与 render_report_figures.py 的分工：
- render_report_figures.py：只把 figures.json 渲染成"图表画廊"HTML（组件级，用于快速预览图）。
- render_report_html.py（本脚本）：**最终客户交付**——把母版 .md 的全部正文（标题/段落/数据表/结论）转成 HTML，
  并在每个"→ 见 figures.json#fig-x"引用处内嵌对应的真实 ECharts 图表，产出单文件、可双击打开的报告。

设计原则（呼应 report-skeleton.md 咨询级呈现规范）：保全 .md 的全部文字与数据表（翔实），
图表按 figure id 就地内嵌（图随文走），不丢任何正文内容。

用法：
    python3 scripts/render_report_html.py \
        --report outputs/aquria-geo-positioning-report.md \
        --figures outputs/figures.json \
        -o outputs/aquria-geo-positioning-report.html

可选 --echarts <url> 自定义 ECharts 来源（默认 jsdelivr CDN；墙内/离线可指向本地 echarts.min.js）。
"""
from __future__ import annotations
import argparse
import html
import json
import re
from pathlib import Path

DEFAULT_ECHARTS = "https://cdn.jsdelivr.net/npm/echarts@5/dist/echarts.min.js"


def load_build_option_js(script_dir: Path) -> str:
    """复用 render_report_figures.py 里的 figure-spec → ECharts option 逻辑，避免两处分叉。"""
    src = (script_dir / "render_report_figures.py").read_text(encoding="utf-8")
    return src.split('BUILD_OPTION_JS = r"""', 1)[1].split('"""', 1)[0]


def inline(s: str) -> str:
    s = html.escape(s)
    s = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)
    s = re.sub(r"`(.+?)`", r"<code>\1</code>", s)
    s = re.sub(r"(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)", r"<em>\1</em>", s)
    s = re.sub(r"\[(.+?)\]\((.+?)\)", r'<a href="\2">\1</a>', s)
    return s


def md_to_html(md: str, figs: dict, charts: list) -> str:
    lines = md.splitlines()
    out, i, chart_n = [], 0, 0
    while i < len(lines):
        ln = lines[i]
        if ln.strip().startswith("```"):  # 跳过所有代码块（mermaid 预览等；真实图走 ECharts）
            i += 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                i += 1
            i += 1
            continue
        if ln.lstrip().startswith("|"):  # 表格
            tbl = []
            while i < len(lines) and lines[i].lstrip().startswith("|"):
                tbl.append(lines[i]); i += 1
            rows = [r for r in tbl if not re.match(r"^\s*\|[\s\-:|]+\|\s*$", r)]
            out.append("<table>")
            for r_idx, r in enumerate(rows):
                cells = [c.strip() for c in r.strip().strip("|").split("|")]
                tag = "th" if r_idx == 0 else "td"
                out.append("<tr>" + "".join(f"<{tag}>{inline(c)}</{tag}>" for c in cells) + "</tr>")
            out.append("</table>")
            continue
        m = re.match(r"^(#{1,4})\s+(.*)", ln)
        if m:
            lvl = len(m.group(1)); out.append(f"<h{lvl}>{inline(m.group(2))}</h{lvl}>"); i += 1; continue
        if ln.strip() == "---":
            out.append("<hr>"); i += 1; continue
        if ln.startswith(">"):
            out.append(f"<blockquote>{inline(ln.lstrip('> ').rstrip())}</blockquote>"); i += 1; continue
        if ln.lstrip().startswith(("- ", "* ")):
            out.append("<ul>")
            while i < len(lines) and lines[i].lstrip().startswith(("- ", "* ")):
                out.append(f"<li>{inline(lines[i].lstrip()[2:])}</li>"); i += 1
            out.append("</ul>"); continue
        if ln.strip():
            out.append(f"<p>{inline(ln)}</p>")
        # 就地内嵌图表：任何行引用 figures.json#fig-x
        for fid in re.findall(r"figures\.json#(fig-[\w\-]+)", ln):
            fig = figs.get(fid)
            if not fig:
                out.append(f'<div class="figerr">⚠ 引用了不存在的图 {html.escape(fid)}</div>')
                continue
            cap = f'{html.escape(fig.get("caption",""))}　〔{fig.get("data_layer","")}〕 {html.escape(fig.get("source",""))}'
            if fig.get("type") == "external_html":
                p = fig.get("path", "")
                # B3：把外链 HTML 读进来用 iframe srcdoc 内嵌，使报告成为真正的单文件
                content = None
                for cand in (p, p.split("outputs/")[-1], "outputs/" + p.split("outputs/")[-1]):
                    try:
                        content = Path(cand).read_text(encoding="utf-8"); break
                    except Exception:
                        continue
                if content is not None:
                    sd = content.replace("&", "&amp;").replace('"', "&quot;")
                    out.append(f'<div class="fig"><iframe srcdoc="{sd}" '
                               f'style="width:100%;height:460px;border:1px solid #ddd"></iframe>'
                               f'<div class="cap">{cap}（地图已内嵌单文件）</div></div>')
                else:
                    src = html.escape(p.split("outputs/")[-1])
                    out.append(f'<div class="fig"><iframe src="{src}" '
                               f'style="width:100%;height:460px;border:1px solid #ddd"></iframe>'
                               f'<div class="cap">{cap}（外链：需与本 .html 同目录保留 {src}）</div></div>')
            else:
                chart_n += 1; dom = f"chart{chart_n}"
                out.append(f'<div class="fig"><div id="{dom}" class="chart"></div><div class="cap">{cap}</div></div>')
                charts.append((dom, fig))
        i += 1
    return "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser(description="母版 .md + figures.json → 单文件咨询报告 HTML")
    ap.add_argument("--report", required=True, help="母版 .md 路径")
    ap.add_argument("--figures", required=True, help="figures.json 路径")
    ap.add_argument("-o", "--output", required=True, help="输出 .html 路径")
    ap.add_argument("--echarts", default=DEFAULT_ECHARTS,
                    help="ECharts 来源：给本地 echarts.min.js 路径→内联进单文件(离线/墙内可用)；给 URL→多源CDN回退(默认 jsdelivr+国内镜像)")
    args = ap.parse_args()

    script_dir = Path(__file__).resolve().parent
    md = Path(args.report).read_text(encoding="utf-8")
    figs = {f["id"]: f for f in json.loads(Path(args.figures).read_text(encoding="utf-8"))}
    build_js = load_build_option_js(script_dir)

    charts: list = []
    body = md_to_html(md, figs, charts)
    charts_js = ";\n".join(
        f'echarts.init(document.getElementById("{d}")).setOption(buildOption({json.dumps(f, ensure_ascii=False)}))'
        for d, f in charts
    )

    # B2：ECharts 注入策略——本地文件→内联（离线/墙内自包含）；URL→多源回退（含国内镜像），全失败给可读提示
    echarts_path = Path(args.echarts)
    if echarts_path.exists() and echarts_path.is_file():
        echarts_inject = (f"<script>/* inlined echarts from {html.escape(str(echarts_path))} */\n"
                          f"{echarts_path.read_text(encoding='utf-8')}</script>\n<script>__renderCharts();</script>")
    else:
        seen, srcs = set(), []
        for u in (args.echarts,
                  "https://cdn.bootcdn.net/ajax/libs/echarts/5.4.3/echarts.min.js",
                  "https://cdn.staticfile.org/echarts/5.4.3/echarts.min.js"):
            if u not in seen:
                seen.add(u); srcs.append(u)
        echarts_inject = ("<script>var __E=" + json.dumps(srcs) + ";(function(){var i=0;function n(){"
                          "if(i>=__E.length){document.body.insertAdjacentHTML('afterbegin',"
                          "'<div style=\\'color:#b0533a;padding:8px;border:1px solid #e1932a;background:#fff8e6\\'>"
                          "⚠ 图表库加载失败（可能离线或 CDN 被墙）。重渲染时加 --echarts &lt;本地 echarts.min.js&gt; 即可离线查看全部图表。</div>');return;}"
                          "var s=document.createElement('script');s.src=__E[i++];"
                          "s.onload=function(){typeof echarts!=='undefined'?__renderCharts():n();};"
                          "s.onerror=n;document.head.appendChild(s);}n();})();</script>")

    doc = f"""<!doctype html><html lang="zh"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>单地块定位研究报告</title>
<style>
body{{font-family:-apple-system,'PingFang SC',sans-serif;max-width:900px;margin:0 auto;padding:32px;color:#1f2a37;line-height:1.75}}
h1{{font-size:26px;border-bottom:3px solid #2f6db0;padding-bottom:8px}}
h2{{font-size:21px;margin-top:38px;border-left:5px solid #2f6db0;padding-left:10px}}
h3{{font-size:17px;margin-top:22px;color:#2f6db0}}
table{{border-collapse:collapse;width:100%;margin:14px 0;font-size:14px}}
th,td{{border:1px solid #d6dee8;padding:6px 10px;text-align:left;vertical-align:top}}
th{{background:#eef4fb}}
blockquote{{background:#fff8e6;border-left:4px solid #e1932a;padding:8px 14px;margin:12px 0;color:#5c4a1a;font-size:14px}}
.fig{{margin:18px 0;padding:10px;border:1px solid #e6ebf2;border-radius:8px;background:#fafcff}}
.chart{{width:100%;height:420px}}
.cap{{font-size:12px;color:#64748b;margin-top:6px}}
.figerr{{color:#b0533a;font-size:13px}}
code{{background:#eef2f7;padding:1px 5px;border-radius:3px;font-size:13px}}
hr{{border:none;border-top:1px solid #e2e8f0;margin:26px 0}}
a{{color:#2f6db0}}
</style></head><body>
{body}
<script>{build_js}
function __renderCharts(){{
{charts_js}
}}
</script>
{echarts_inject}
</body></html>"""

    Path(args.output).write_text(doc, encoding="utf-8")
    mode = "ECharts 内联(离线自包含)" if echarts_path.exists() and echarts_path.is_file() else "ECharts 多源CDN回退"
    print(f"已生成 {args.output}：内嵌 {len(charts)} 张图({mode}) + 等时圈 srcdoc 单文件；正文全文保全")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
