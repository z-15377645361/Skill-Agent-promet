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

绑定机制：**.md 里引用的每个 `fig-x-y` 必须在 `figures.json` 里存在**（`audit_outputs.py` 做 cross-check，兜住"臆造图号"）。这样 .md 干净可读、figures.json 给机器确定性渲染、两者不重复、HTML 两边合并。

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

- **落盘约定**：每个分析步骤产出图时，把本步的 figure-spec **追加进 `figures.json` 并用 Write 落盘**（与 `outputs/steps/stepN.md` 同步产出）。figures.json 是必需交付物，**只在 .md 里画了表、没把 spec 落进 figures.json = 该图没完成**。
- 用途一：`scripts/render_report_figures.py figures.json -o report-figures.html` 把全部图渲染成自包含 HTML（ECharts），是稳定的可视化交付基底。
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
| **地理可达（等时圈、通勤圈、底图）** | **`external_html`（由 `build_isochrones.py` 等专用脚本直出 HTML，figure-spec 用 `path`）** | ❌ bar |
| **纯事实 / 口径 / 状态 / 准备度清单** | **表格或状态块，不强做成图** | ❌ bar/任何图 |
| 少数类目的纯量级对比 | `bar` | — |

> 自检：如果一份报告里 `bar` 超过全部图的 ~30%，几乎可以肯定有"该用 heatmap/sankey/scatter/treemap/地图/表格的内容被错画成了条形"，回头改。

## 图表类型 → 渲染方式映射

下游渲染统一走 **ECharts**（`scripts/render_report_figures.py`），ECharts 原生支持下列全部类型；.md 预览块按下表选择：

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
| **外部 HTML（等时圈、高德底图、任何非 echarts 渲染）** | `external_html` | 数据表 + 截图（可选） | `path:"outputs/xxx.html"`（必填，相对 figures.json 的路径） |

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
  "path": "outputs/step1-isochrone.html",
  "data_layer": "fact",
  "source": "高德路径规划 driving + transit · 12 方向 × 5 环采样后线性插值边界",
  "unit": "分钟",
  "caption": "自驾30分钟覆盖CBD边缘，公交需50+分钟，锚定自驾客群"
}
```

- `path` 必填，相对路径（`outputs/...`），渲染索引页用 iframe 嵌入。
- HTML 由专用脚本产出（如 `build_isochrones.py --output-html`），不走 echarts。
- audit_outputs.py 会校验 `path` 字段；缺 path 直接 FAIL。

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
