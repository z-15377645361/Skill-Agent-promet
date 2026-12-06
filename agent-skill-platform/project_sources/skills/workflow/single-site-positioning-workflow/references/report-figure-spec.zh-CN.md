# 报告图表块标准（机器/人读分离：.md 人读、figures.json 机读）

## 为什么是这套标准

两个要同时满足、又互相拉扯的目标：

1. **下游要有确定性图源**：图表不能只在文字里"口头描述"，否则转 PPT / HTML 时模型临场猜，导致不稳定、经常没图。
2. **.md 要给人读**：把整块 `figure-spec` JSON 塞进正文，人读 .md 时全是噪音，可读性极差，而且和 `figures.json` 重复存了两遍同一份图谱。

**解决办法——按读者拆成两份产物，用 figure id 绑定：**

| 产物 | 读者 | 装什么 |
|---|---|---|
| 母版 `.md` | **人** | 每图：题注 + 数据表 + Mermaid/Unicode 预览 + caption + **figure id 引用**。**不放 figure-spec JSON** |
| `figures.json` | **机器** | 所有图的 `figure-spec` 规格对象，按 `id` 索引。**唯一图谱源**，必须用 Write 落盘 |
| 报告 `.html` | **人（客户）** | 由 `.md` 正文 + `figures.json` 渲染合并：文字/表格来自 .md，真实图表（ECharts）来自 figures.json |

绑定机制：**.md 里引用的每个 `fig-x-y` 必须在 `figures.json` 里存在**（交付前自查 cross-check，兜住"臆造图号"）。这样 .md 干净可读、figures.json 给机器确定性渲染、两者不重复、HTML 两边合并。

## 核心规则

- 凡是 `visualization-spec.zh-CN.md` 要求出图的地方，**.md 正文当场放"人读三件套 + 图号"**，不能只写"建议用 XX 图"：
  1. **题注**：图号 + 标题（讲人话）+ 数据层标记（事实 / 推断 / 假设）+ 来源
  2. **数据表**：Markdown 表格，永远可渲染、可审计、可追溯（这是 .md"自带可视化"的主力）
  3. **预览块**：Mermaid（支持的类型）或 Unicode 条形（不支持的类型），让 .md 里能直接看到图形雏形
  4. **图号**：一行 `→ 图表规格见 figures.json#fig-<章>-<序>`，把机读规格指向 figures.json
- **同一张图的 `figure-spec` 对象写进 `figures.json`，不内嵌进 .md**。每产出一张图，就把它的 spec 追加进 figures.json 并 Write 落盘（见下"落盘约定"）。
- 数据一致性：.md 数据表、Mermaid 预览、figures.json 里的 figure-spec，三者数值必须一致。

## .md 里的图表块模板（人读，无 JSON）

````markdown
**图 4-1　核心客群容量占比**　〔推断〕　来源：Step 3 分板块有效容量表

| 客群 | 容量(套) | 占比 |
|---|---|---|
| 地缘改善置换 | 4200 | 38% |
| 业缘通勤导入 | 3100 | 28% |
| 学缘教育驱动 | 2300 | 21% |
| 跨区价格外溢 | 1400 | 13% |

```mermaid
pie showData
  title 核心客群容量占比
  "地缘改善置换" : 38
  "业缘通勤导入" : 28
  "学缘教育驱动" : 21
  "跨区价格外溢" : 13
```

*结论：地缘改善置换占主力（38%），定价与产品须优先承接。→ 图表规格见 `figures.json#fig-4-1`*
````

> 注意：模板里**没有 ` ```figure-spec ` 块**。那块规格在 `figures.json` 里（形状见下"figure-spec 对象形状"）。

## figures.json（机读图谱源，必须落盘）

全报告所有图的 figure-spec 收进一个数组，存为 `figures.json`：

```json
[
  { "id": "fig-4-1", "type": "pie", "data_layer": "inference", "source": "...", "data": [ ... ] },
  { "id": "fig-5-2", "type": "scatter", "data_layer": "fact", "source": "...", "...": "..." }
]
```

- **落盘约定**：每个分析步骤产出图时，把本步的 figure-spec **追加进 `figures.json` 并用 Write 落盘**（与 `output/steps/stepN.md` 同步产出）。figures.json 是必需交付物，**只在 .md 里画了表、没把 spec 落进 figures.json = 该图没完成**。
- 用途一：报告 HTML 用 **canonical 渲染器**（`references/figure-render.js`）把 `figures.json` 渲染成自包含 ECharts 图（详见下方「报告 HTML 怎么渲染」）。**模型不再逐图手写 ECharts option**——历史上手写映射出过严重 bug（雷达 `indicator` 放错位置 → ECharts 抛错、且无 try/catch 时第一个崩图把后面所有图一起带空白）。
- 用途二：Step 7 单份 PPT 取图的唯一图源——每页用图直接引用 `figure id`，不临场造图。
- 报告 `.html` = `.md` 正文（markdown→HTML、mermaid→SVG）+ figures.json（id→ECharts 真实图表）合并；id 是两边的接缝。

## 选型规则（先选对图，别一律画条形）

**`bar` 不是兜底默认。** 选图先看"内容语义"，按下表对号入座；选不到再考虑 bar，且 bar 只用于"少数类目的量级对比"。

| 内容语义 | 该用 | 不要用 |
|---|---|---|
| 交叉表 / 矩阵 / 覆盖度 / 强弱关系（如锚点×阈值、9大类×36子类、驱动力×子类、竞品对标、触发/抗性、需求×产品要素） | `heatmap` | ❌ bar |
| 映射 / 流向 / 来源去向（如驱动力→子类、客群→产品） | `sankey` | ❌ bar |
| 占比 / 构成 | `pie` | ❌ bar |
| 多维评分 / 适配 | `radar` | ❌ bar |
| 逐级折损 / 漏斗（容量推演） | `funnel` | ❌ bar |
| 分布 / 定位 / 空白带（竞品价格×档次、价格×面积） | `scatter` | ❌ bar |
| 逐级增减 / 情景（去重、价格四情景） | `waterfall` | ❌ bar |
| 层级容量占比（分板块/分客群容量） | `treemap` 或 `pie` | ❌ bar |
| 趋势 / 时间序列 | `line` | ❌ bar |
| **地理可达（等时圈、通勤圈、底图）** | **`external_html`（由 `mcp__amap__commute_reachability` 取数后模型写出 HTML，figure-spec 用 `path` 指向）** | ❌ bar |
| **纯事实 / 口径 / 状态 / 准备度清单** | **表格或状态块，不强做成图** | ❌ bar/任何图 |
| 少数类目的纯量级对比 | `bar` | — |

> 自检：如果一份报告里 `bar` 超过全部图的 ~30%，几乎可以肯定有"该用 heatmap/sankey/scatter/treemap/地图/表格的内容被错画成了条形"，回头改。

## 报告 HTML 怎么渲染（**必须用 canonical 渲染器 + 渲染前先校验**）

报告 HTML 的图表渲染**统一由 `references/figure-render.js` 这一个 canonical 渲染器负责**，模型只准备数据，不写一行 ECharts option：

1. **写 `figures.json`**（声明式 figure-spec 数组，字段见下表）。
2. **调 `mcp__figures__validate_figures`**（参数 `figures` = figures.json 全量数组）做 SSR 自检。**必须等到 `ok=true` 才能往下**；`failures[]` 里每个 `{id, type, stage, error}` 都要回去把对应 figure 改对（缺字段 / 数据下标越界 / 选错 type 都会在这里现形）。这一步顶替了"生成后人工打开浏览器看有没有崩图"。
   - **`failures[]` 永远是 figures.json 自身的形状问题——只改 `output/figures.json`**。例如 sankey 报 "references a node not in nodes[]"，是因为 `nodes` 写成了纯字符串数组或 link 用了数字下标：照本文「figure-spec 对象形状」把 `nodes` 改成 `[{"name":"X"}]`、`links.source/target` 用节点 `name`，绝不是校验器太严。
   - **`figure-render.js`（渲染器）和 `validate_figures`（校验器）是只读 canonical 资产，绝不为让校验通过去编辑它们、放宽规则或绕过校验**；这类编辑也会被平台拒绝。也绝不把"改渲染器还是改数据"这类内部修复决策抛给用户——按 spec 把 figures.json 改对再重校即可。
3. **写报告 HTML**：① `<head>` 引 ECharts CDN；② **原样内嵌 `references/figure-render.js`**（`<script>…</script>`，别改、别自己另写一套）；③ 把 figures.json 内容注入为 `<script>window.__FIGURES__ = <figures.json 数组>;</script>`；④ 每个图位放一个容器 `<div data-fig-id="fig-3-2" class="chart-box"></div>`（`data-fig-id` 与 figure 的 `id` 精确对应）；⑤ 末尾 `<script>FigureRender.renderAllFigures(window.__FIGURES__);</script>`。
   - 渲染器**每图独立 try/catch**：万一某个图仍渲染失败，只该图位显示一行错误占位，**不会**再把整页其它图带崩。
   - `external_html` 类型不走 ECharts，由渲染器跳过；它的地图由模型用 **`<iframe srcdoc="…完整 HTML 内联…">`** 真嵌入报告（**不是** `src=path`、**不是**占位文字，见下文「external_html 在报告 HTML 里必须真嵌入」）。

> 铁律：**模型禁止逐图手写 `echarts.init` / `setOption` / option 构造代码**——历史 bug（雷达 `indicator` 挂错对象 → `Cannot read properties of undefined (reading 'push')`）就出在手写映射。所有 figure→option 映射只由 canonical 渲染器负责，并由 `validate_figures` 在交付前把关。

## 报告 HTML 必须带固定导航栏（PPT 汇报式阅读）

报告是给甲方决策层单文件审阅的长报告（第 1-9 章 + 附录 A-E），必须能像 PPT 汇报一样**一键跳章、随时知道看到哪了**。所以写报告 HTML 时，除图表渲染外，**统一套用下面这套 canonical 导航壳**（别自己另写一套交互），与图表渲染并存：

1. **每章 / 每附录包成带稳定 id 的 `<section>`**：章用 `id="ch-1"…"ch-9"`，附录用 `id="app-a"…"app-e"`。id 照抄、别改名（导航锚点靠它跳）；每个 section 顶部放 `<h2>` 章标题。
2. **顶部固定导航栏**：`<nav class="report-nav">` 最左放品牌 logo「**悦数洞察 YS Insight**」（中文主名 + 小字英文，固定不随导航滚动），其后按顺序列**全部**章 + 附录的锚点链接（`<a href="#ch-1">1 摘要</a>` …），`position:sticky;top:0`，横向排列、窄屏可横向滚动，点击平滑滚动到对应 section。
3. **滚动高亮当前章（scrollspy）**：用 `IntersectionObserver` 监听各 section，进入视口时给对应导航链接加 `.active` 高亮。
4. **顶部细进度条**：随滚动反映阅读进度，增强"汇报进度感"。
5. 锚点跳转必须留出固定栏高度：`section{scroll-margin-top:64px}`，否则章标题被导航栏盖住。

**结构是铁律，配色不是**：下面骨架里的颜色（`#0f172a` / `#2563eb` 等）只是占位示例——真正必须照搬的是**结构与交互**（sticky `<nav>`、`<section>` 稳定 id、scrollspy `.active`、进度条、`scroll-margin-top`）。**视觉跟随报告自身主题自适应**：导航栏背景/高亮色、字体、圆角应与报告正文已用的配色协调（深色正文配深色栏、浅色正文配浅色栏；有品牌色就用品牌色）。推荐用 CSS 变量把主题色抽出来，导航壳引用变量而非写死，换主题时只改变量。

canonical 导航壳骨架（结构原样套用、颜色按报告主题替换；导航文字与正文章标题逐字一致；图表容器照常放进各 `<section>` 内）：

```html
<style>
  html{scroll-behavior:smooth}
  .report-nav{position:sticky;top:0;z-index:50;display:flex;align-items:center;gap:.25rem;
    overflow-x:auto;padding:.5rem .75rem;background:#0f172a;border-bottom:1px solid #1e293b}
  .report-brand{flex:0 0 auto;display:flex;align-items:baseline;gap:.4rem;margin-right:.75rem;
    padding-right:.75rem;border-right:1px solid #1e293b;color:#fff;font-weight:600;white-space:nowrap}
  .report-brand .en{font-size:.7rem;font-weight:400;opacity:.7;letter-spacing:.04em}
  .report-nav a{flex:0 0 auto;color:#cbd5e1;text-decoration:none;padding:.35rem .6rem;
    border-radius:6px;font-size:.85rem;white-space:nowrap}
  .report-nav a:hover{background:#1e293b;color:#fff}
  .report-nav a.active{background:#2563eb;color:#fff}
  .report-progress{position:fixed;top:0;left:0;height:3px;width:0;background:#2563eb;z-index:60}
  main{max-width:960px;margin:0 auto;padding:1.5rem}
  section{scroll-margin-top:64px;padding:1.5rem 0;border-bottom:1px solid #eee}
</style>

<div class="report-progress" id="progress"></div>
<nav class="report-nav" id="nav">
  <span class="report-brand">悦数洞察<span class="en">YS Insight</span></span>
  <a href="#ch-1">1 执行摘要</a>
  <a href="#ch-2">2 通勤可达</a>
  <!-- 章 3-9 + 附录 A-E 全列，文字与正文章标题一致 -->
  <a href="#app-e">附录E 交付指引</a>
</nav>

<main>
  <section id="ch-1"><h2>第 1 章 执行摘要</h2> …正文 + <div data-fig-id="…" class="chart-box"></div>… </section>
  <section id="ch-2"><h2>第 2 章 …</h2> … </section>
  <!-- 章 3-9 + 附录 A-E 各一个 section -->
  <section id="app-e"><h2>附录 E 下游 agent 交付指引</h2> … </section>
</main>

<script>
  // scrollspy + 进度条（原样套用，别改）
  const links = [...document.querySelectorAll('.report-nav a')];
  const map = new Map(links.map(a => [a.getAttribute('href').slice(1), a]));
  const io = new IntersectionObserver((es) => es.forEach(e => { if (e.isIntersecting) {
    links.forEach(a => a.classList.remove('active'));
    map.get(e.target.id)?.classList.add('active');
  }}), { rootMargin: '-40% 0px -55% 0px' });
  document.querySelectorAll('main section').forEach(s => io.observe(s));
  addEventListener('scroll', () => {
    const h = document.documentElement;
    document.getElementById('progress').style.width =
      (h.scrollTop / (h.scrollHeight - h.clientHeight) * 100) + '%';
  });
</script>
```

铁律：
- ✅ 必须照搬的是**结构与交互**（sticky 导航栏 + section 稳定 id + scrollspy 高亮 + 进度条 + `scroll-margin-top`）；**配色 / 字体 / 圆角跟随报告自身主题自适应，不写死骨架里的示例色**。
- ✅ 导航栏最左必须有品牌 logo「**悦数洞察 YS Insight**」（文字照此，配色随主题）。
- ✅ 导航栏锚点必须覆盖**全部**章 + 附录，文字与正文章标题一致；`section` id 照抄、与锚点 `href` 一一对应。
- ✅ 这套导航壳与图表渲染（`figure-render.js` + `data-fig-id` 容器 + 末尾 `renderAllFigures`）**并存不冲突**：图表容器照常嵌进各 `<section>`。
- ✅ `external_html`（等时圈地图）的 `<iframe srcdoc>` 照常嵌在所属章的 section 内。
- ❌ **不做全屏翻页 / 幻灯片切片**——会把长报告内容切碎、压缩，与"翔实不精简"冲突。保持单页长报告 + 固定导航，正文一字不删。

## 图表类型 → 渲染方式映射

下游渲染统一走 **ECharts**，由 canonical 渲染器 `figure-render.js` 据 figure-spec 装配 option（模型不手写）；ECharts 原生支持下列全部类型；.md 预览块按下表选择：

| 语义/图表 | `type` | .md 预览块 | figure-spec 数据字段（在 figures.json 里） |
|---|---|---|---|
| 占比 / 构成 | `pie` | mermaid `pie` | `data:[{name,value}]` |
| 条形（少数类目量级对比） | `bar` | 数据表（mermaid `xychart-beta` 可选） | `categories:[]`, `series:[{name,data:[]}]` |
| 堆叠条（构成对比） | `stacked_bar` | 数据表 | `categories`, `series:[{name,data}]` |
| 折线 / 趋势 | `line` | mermaid `xychart-beta` | `categories`, `series:[{name,data}]` |
| 四象限 | `quadrant` | mermaid `quadrantChart` | `xName,yName,xSplit,ySplit,items:[{name,x,y}]` |
| 雷达（适配/评分） | `radar` | 数据表 | `indicators:[{name,max}]`, `series:[{name,data:[]}]` |
| 漏斗（容量推演） | `funnel` | 数据表（递减） | `data:[{name,value}]` |
| 散点（竞品定位/空白带） | `scatter` | 数据表 | `xName,yName,series:[{name,data:[[x,y,size?,label?]]}]` |
| 瀑布（去重/价格情景） | `waterfall` | 数据表 | `categories`, `values:[]`（升降以正负表示，脚本自动累加） |
| **热力 / 矩阵** | `heatmap` | 数据表（行列交叉） | `xCategories:[]`, `yCategories:[]`, `data:[[xIdx,yIdx,value]]`, `min`, `max` |
| **映射 / 流向** | `sankey` | mermaid `flowchart` 或数据表 | `nodes:[{name}]`, `links:[{source,target,value}]` |
| **层级容量** | `treemap` | 数据表 | `data:[{name,value,children?}]` |
| **外部 HTML（等时圈、高德底图、任何非 echarts 渲染）** | `external_html` | 数据表 + 截图（可选） | `path:"output/xxx.html"`（必填，相对 figures.json 的路径） |

说明：

- **真正保证".md 自带可视化"的是数据表 + 预览块；真正保证"下游确定性渲染"的是 figures.json。** Mermaid 只是尽力而为的预览：`pie`/`quadrantChart`/`flowchart` 较稳，`xychart-beta` 是实验特性，部分渲染器可能不显示。真实图由 figures.json → ECharts 出。
- 雷达 / 漏斗 / 散点 / 热力 / 瀑布等，.md 里用**数据表**保证可见，真实图由 figures.json → ECharts 渲染。
- 偶尔用 Unicode 条形点缀单条量级即可：`地缘改善 ████████░░ 38%`，不要当成所有图的统一预览。

## figure-spec 对象形状（写进 figures.json，不写进 .md）

矩阵类一律 `heatmap`，`data` 是 `[x下标, y下标, 值]`（下标对应 `xCategories`/`yCategories`）。

> ⚠️ 字段名**必须**是 `xCategories` / `yCategories`，**不要写成 ECharts 原生的 `xAxis` / `yAxis`**——写错渲染器会出空白图还不报错。

```json
{
  "id": "fig-2-3", "title": "驱动力 × 子类 覆盖强度", "type": "heatmap",
  "data_layer": "inference", "source": "Step 2 驱动力映射",
  "xCategories": ["置换", "通勤", "学缘", "外溢"],
  "yCategories": ["地缘改善", "大厂通勤", "学区刚需"],
  "min": 0, "max": 5,
  "data": [[0,0,5],[1,1,4],[2,2,5],[3,0,3]]
}
```

映射/流向用 `sankey`，`links.source/target` 用 `nodes` 里的 `name`：

```json
{
  "id": "fig-2-4", "title": "驱动力 → 核心客群", "type": "sankey",
  "data_layer": "inference", "source": "Step 2 驱动力映射",
  "nodes": [{"name":"通勤驱动"},{"name":"置换驱动"},{"name":"大厂通勤客"},{"name":"地缘改善客"}],
  "links": [
    {"source":"通勤驱动","target":"大厂通勤客","value":6},
    {"source":"置换驱动","target":"地缘改善客","value":8}
  ]
}
```

等时圈 / 高德底图 / 任何非 echarts 的可视化用 `external_html`，`path` 是相对 `figures.json` 的 HTML 路径，索引页用 iframe 嵌入：

```json
{
  "id": "fig-3-1-isochrone", "title": "等时通勤圈（30/45/60 分钟，自驾+公交）",
  "type": "external_html",
  "path": "output/step1-isochrone.html",
  "data_layer": "fact",
  "source": "高德路径规划 driving + transit · 12 方向 × 5 环采样后线性插值边界",
  "unit": "分钟",
  "caption": "自驾30分钟覆盖CBD边缘，公交需50+分钟，锚定自驾客群"
}
```

- `path` 必填，相对路径（`output/...`），指向已写出的自包含 HTML（如等时圈地图）。
- HTML 由 `mcp__amap__commute_reachability` 取数后模型写出，不走 echarts。
- 自查时校验 `path` 字段；缺 path 视为不合格。

### external_html 在报告 HTML 里**必须真嵌入，不许放占位文字**

报告是**单文件自包含交付物**，客户什么都不懂、不会去"打开另一个文件再截图"。所以渲染报告 HTML 时，每个 `external_html` figure **必须把 `path` 指向的那份 HTML 的完整内容内联进一个隔离 iframe**：

```html
<figure>
  <iframe srcdoc="<!doctype html>…（step1-isochrone.html 的完整内容，把 &quot; 等转义）…"
          style="width:100%;height:520px;border:1px solid #eee;border-radius:6px"
          loading="lazy"></iframe>
  <figcaption>图3-1 等时通勤圈（30/45/60 分钟，自驾+公交）</figcaption>
</figure>
```

铁律：
- ✅ 用 **`<iframe srcdoc="…完整 HTML…">`** 把地图 HTML 内容**内联**进来——报告单文件双击即可看到地图，零依赖、零外部文件。
- ❌ **绝不**写"请在浏览器打开 output/xxx.html 后截图嵌入"这类占位文字（客户做不到，等于没图）。
- ❌ **绝不**用 `<iframe src="output/xxx.html">` 相对路径——报告作为单文件下载 / 经后端按 resource_id 提供时，该相对路径都解析不到，照样空白。
- canonical 渲染器（`figure-render.js`）只管 echarts 图、对 `external_html` 返回 null **跳过**；iframe 的 `srcdoc` 内联由模型在写报告 HTML 时直接产出。
- 截图入 PPT 是**下游 PPT agent**的事（附录 E 指引），与本报告 HTML 的自包含嵌入是两回事，别混。

## 数据层标记规范

- .md 题注用〔事实〕〔推断〕〔假设〕标出该图主体数据来源层。
- figures.json 里用 `"data_layer": "fact|inference|hypothesis"`。
- 渲染时：事实=实色，推断=半透明/斜纹，假设=虚线/浅色（渲染脚本按 data_layer 自动着色）。
- 混合来源的图，在 note 里说明哪部分是推断/假设。

## 落地约束（必须遵守）

- 每个分析步骤（Step 1-6）和报告每一章，.md 里至少有一个"人读三件套 + 图号"，**且对应 figure-spec 已写进 figures.json 并落盘**。
- 图号统一 `图 <章号>-<序号>`，figure-spec 的 `id` 为 `fig-<章号>-<序号>`，.md 引用与 figures.json 注册一一对应。
- **禁止把 figure-spec JSON 内嵌进 .md**（这是本次修订要消除的旧做法——污染人读版）。
- **禁止只在 .md 画了数据表、却没把 spec 落进 figures.json**（下游就没图源，等于图没做）。
- 禁止只在 Step 7 出现"拟用图表"而正文无图。
- 禁止 .md 数据表 / 预览 / figures.json 三者数值对不上。
