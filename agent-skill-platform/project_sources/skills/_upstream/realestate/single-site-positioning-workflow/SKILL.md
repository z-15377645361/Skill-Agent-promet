---
name: single-site-positioning-workflow
description: 用于单地块（单宗住宅用地或拟选址）前期定位研究的手动分步工作流。当工作需要等时通勤圈分析、板块客群画像、容量推演、竞品压力测试、产品定位与货值配比、可视化图表，并最终产出一份咨询级定位报告（含单份分对象 PPT）时使用。基于案头研究与结构化数据，按 Step 0-7 显式分步推进。
csip:
  mode: conversation
  stages:
    - id: step_0
      label: 初始化研究边界与必需输入
      gate:
        id: gate_step_0_done
        label: Step 0 完成（**本步成果已用 Write 落盘到 `outputs/steps/step0.md`，没落盘 = 没完成**）—— **请重点确认：研究目标与边界、地块坐标（GCJ-02）、初始竞品候选有无遗漏、Locked Inputs 清单是否完整**（拿地价格 / 楼面价 / 容积率 / 内部货值口径 等关键输入是否都已登记，下游 Step 1-6 不再补录）。下游全流程以此为基底，确认后不再回改
        kind: provide_info
    - id: step_1
      label: 等时通勤圈与可达性分析
      gate:
        id: gate_step_1_done
        label: Step 1 完成（**本步成果已用 Write 落盘到 `outputs/steps/step1.md`，等时圈 GeoJSON/HTML 已落盘，没落盘 = 没完成**）—— **请重点确认：30/45/60 分钟等时通勤圈实际边界画得对不对、阈值要不要调**。Step 2 板块装箱将严格按此推进，下游不再调整
        kind: provide_info
    - id: step_2
      label: 板块装箱与客群子类装箱
      gate:
        id: gate_step_2_done
        label: Step 2 完成（**本步成果已用 Write 落盘到 `outputs/steps/step2.md`，没落盘 = 没完成**）—— **请重点确认：板块切分是否漏了关键板块、子类裁剪方向是否对**。Step 3-4 容量与客群基于此板块结构展开，下游不再调整
        kind: provide_info
    - id: step_3
      label: 容量推演（地缘存量 + 业缘就业 + 去重）
      gate:
        id: gate_step_3_done
        label: Step 3 完成（**本步成果已用 Write 落盘到 `outputs/steps/step3.md`，没落盘 = 没完成**）—— **请重点确认：① 容量底数与系数的「数据来源与数值确认表」（人口/存量/就业/收入/释放率/漏斗系数 各自的数值与来源对不对）——如你有更权威/内部数据，现在告知替换，我登记为 Locked Input 下游沿用；② 分板块净有效容量数字是否合理、有无高估低估；③ 系数口径与敏感性区间**。Step 4 客群占比与单价建模基于这个容量基底
        kind: provide_info
    - id: step_4
      label: 核心客群聚类、支付力与需求→产品要素映射
      gate:
        id: gate_step_4_done
        label: Step 4 完成（**本步成果已用 Write 落盘到 `outputs/steps/step4.md`，没落盘 = 没完成**）—— **请重点确认：3-4 个核心客群定义与占比是否对、每个客群是否抽出了触发/否决因素和反例段**。Step 5-6 引用这些字段，下游不再生成新客群
        kind: provide_info
    - id: step_5
      label: 土地约束与竞品压力测试
      gate:
        id: gate_step_5_done
        label: Step 5 完成（**本步成果已用 Write 落盘到 `outputs/steps/step5.md`，没落盘 = 没完成**）—— **请重点确认：竞品集是否需补充 / 剔除 / 修改**（一手近身、跨区平替、二手标杆三类是否齐）**、压力测试关键情景是否合理**。Step 6 产品决策与拿地判断基于此，竞品锁定后下游不再增减
        kind: provide_info
    - id: step_6
      label: 最终适配、决策与母版 MD 报告组装
      gate:
        id: gate_step_6_done
        label: Step 6 完成（**本步成果已落盘 `outputs/steps/step6.md`；母版 MD 已由 `outputs/steps/step0.md`…`step6.md` 读文件再组装、用 Write 落盘到 `outputs/aquria-geo-positioning-report.md`，没落盘 = 没完成**）—— **请重点确认：母版是否完整覆盖了 step0-6 各文件内容无遗漏、拿地 / 不拿地建议方向、定价是否显式基于 Locked Inputs 中的拿地价格（"按拿地 X 元/㎡ 反推"必须可追溯）、产品定位输入包是否完整**。Step 7 附录 E 与对外 PPT 将以此为唯一源
        kind: provide_info
    - id: step_7
      label: 补「附录 E 下游 agent 交付指引」并产出最终 .md + .html 双交付
      gate:
        id: gate_step_7_done
        label: 完整母版报告（.md + .html）已用 Write 工具落盘到 `outputs/` —— **请重点确认：两份文件都真实存在（不是聊天里口述）、.html 双击能打开且图表都渲染了、全文说人话无技术术语**，再输入"确认交付"或指定要重做的 Step
        kind: provide_info
  outputs:
    - name: aquria-geo-positioning-report.md
      type: text/markdown
      required: true
      description: Aquria GEO 单地块定位完整母版报告（机器/下游 agent 读这份）。结构：① 第 1-9 章主报告（按 report-skeleton.md 组装；完整章节 + 事实/推断/假设三层分层 + 每章内嵌"人读三件套"：题注+数据表+Mermaid/Unicode预览+图号；**figure-spec JSON 不内嵌进 .md，在配套 figures.json 里，靠 figure id 绑定**）② 附录 A 数据源日志 / B 公式日志 / C figures 清单 / D 研究局限与置信度 ③ **附录 E 下游 agent 交付指引**（Step 7 产出）—— 含 PPT 结构与每页规格、图表生成要求（受限词表 / 矩阵→heatmap / caption ≤30 字 / 数据时效标注 / 桑基-散点-热力适用场景）、主报告 figure-spec 引用方式、Aquria GEO 调性与产品语言、**对外交付甲方的 PPT 写作规范**（说人话、不出现程序术语 / schema 字段 / 文件路径 / 脚本命令 / 算法细节；事实/推断/假设用业务词不用 `data_layer`，数据时效写"截至 YYYY-MM"不写 `as_of`，图表不命名 heatmap/sankey；底层公式归附录或不展示，业务公式可上）。下游 agent 拿到这一份 MD 就足够生成对外交付级 PPT 与图表
    - name: aquria-geo-positioning-report.html
      type: text/html
      required: true
      description: Aquria GEO 单地块定位完整母版报告的 HTML 版（人类阅读 / 客户审阅 / 单文件转发用，与 .md 同源同内容）。Step 7 产出。渲染方式 = **`.md` 正文（markdown→HTML、mermaid→SVG）+ `figures.json`（按 figure id → 内嵌真实 ECharts 图表，含 caption 与小字脚注）合并**，附录 E 完整保留。该 HTML 自包含（CSS + JS 内嵌或 CDN，单文件可双击直接浏览器打开），与 .md + figures.json 内容**严格一致**，客户不需任何工具就能审阅；附录 E 的 PPT 写作规范在 HTML 里同样体现为"业务语言、无技术术语"。HTML 不再单独出 PPT
    - name: figures.json
      type: application/json
      required: true
      description: 全报告所有图的 `figure-spec` 规格数组（机读唯一图谱源）。每个分析步骤产图时把本步 figure-spec 追加进来并 Write 落盘；母版 .md 只引用其中的 figure id、不内嵌 JSON。是 `render_report_html.py` 渲染最终 .html（及 `render_report_figures.py` 图表预览）的图源，也是 Step 7 PPT 取图的唯一图源（下游只引用已注册 figure id，不临场造图）。`.md` 引用的每个 fig-x-y 必须在此存在
---

# 单地块定位工作流

## 概述

用本 skill 以**手动分步**方式跑一个**单宗住宅地块前期定位研究**。用户必须显式选择 `Step 0` 到 `Step 7`；不自动续跑、不跳过缺失前置、不把未验证假设当事实。

## 工作流规则

- 只接受显式步骤请求，如 `Step 0`、`Step 1`、`Run Step 5`。
- 每步前先读 `references/workflow.md` 和 `references/output-schema.md`。
- 缺失分两类，区别处理，**绝不一律停下报缺失**：
  - **硬前置缺失**（如缺 Step 2 输出就跑 Step 3、缺地块坐标就跑等时圈）：停下，列出阻断项。
  - **数据缺口**：公开可查的（人口/产业/规划/二手房价/板块标准/竞品公开价等）自己联网补；**只有甲方/用户手上才有的**（一手竞品完整去化/库存/认购明细、内部判断、内部货值或价格口径、不公开的精确坐标或控规细节）**主动向用户索要，绝不臆断"查不到"就跳过**。
- 以 `references/report-skeleton.md` 为输出形态基线。
- 把过往报告当作格式范例，不当作本案事实证据。
- 任一前置步骤变更后，继续前先重估下游依赖影响。
- **每步产出必须当步让用户确认，绝不积压到最后才返工**：每个 Step 末尾的 gate 不只是"指定下一步"，必须先主动呈现本步关键产出（图、表、结论、边界异常），引导用户审完再放行。例：`Step 1` 末尾必须让用户确认 30/45/60 分钟等时通勤圈实际边界 + 锚点可达性结论；`Step 4` 末尾必须让用户确认 3-4 核心客群占比/触发否决；`Step 5` 末尾必须让用户确认竞品集与压力测试假设。**上一步未确认就跑下一步 = 错**，发现问题回头返工成本远高于当步确认。
- **下游步骤必须严格沿用上游用户已确认的参数与边界，绝不在下游自行修改**：最关键的一条 —— `Step 2` 板块装箱必须按 `Step 1` 用户**已确认的通勤圈阈值（30/45/60 分钟）和实际等时圈边界**来做：板块归属哪个时间档由 Step 1 决定，**Step 2 绝不重新切分时间档、绝不扩大/缩小通勤圈、绝不把 Step 1 未覆盖的板块硬塞进来**。同理 Step 3-6 均按上游已确认参数推进。需要改动 → 回到对应 Step 重跑并重新让用户确认，不在下游偷偷调。
- **用户锁定输入清单（Locked Inputs）—— 防关键输入在下游被悄悄丢弃的关键机制**：Step 0 起维护一份「用户已提供且全流程必须始终携带的关键输入」清单，每步开始前主动复述本步要用的 locked inputs，每步末尾核对是否被产出真正引用。**典型 locked inputs（业务必关项）**：
  - **拿地价格 / 楼面价 / 总投 / 内部毛利目标** —— Step 6 单价测算与四情景价格压力测试的**底层锚点**，**绝对不能丢**；定价不带它 = 价格脱离商业逻辑
  - 容积率 / 限高 / 退线 / 日照 / 配建要求 —— Step 5 土地硬约束
  - 用户提供的初始竞品候选 —— Step 4 竞品锚定 + Step 5 竞品矩阵的种子
  - 用户特别点名的线路 / 道路 / 学区 / 竞品 —— Step 1/5/6 必须沿用
  - 内部货值口径 / 内部判断 —— Step 6 内部决策（按 evidence-rules 不进对外报告，但内部决策必用）
  - 控规细节 / 学籍学区表达限制 / 不公开的精确坐标 —— Step 5/6 边界

  **执行机制**：① Step 0 末把所有用户已提供项列入 Locked Inputs，每条标"由用户提供 / 数值 / 上次确认时间"；② 每个 Step 开始前先重述清单中与本步相关的 locked inputs；③ 每步末 gate 引导用户复核"locked input 是否准确用进产出"（如 Step 6 必须能回答"定价是基于拿地价格 X 元/㎡ 推算的"）。**漏用 locked input = 该步产出无效，必须返工本步**，绝不用"忘了"或"模型推断"代替。
- **每步产出必须用 Write 工具落盘成「本步成果文件」，该文件是这一步的唯一事实源；母版报告是从这些成果文件「读文件再组装」出来的派生物，绝不靠记忆在最后一步重写**（这是修掉「最终报告没整合全」的根本机制）：
  - **每个 Step 跑完，把本步按 `output-schema.md` 的完整产出用 Write 写入 `outputs/steps/stepN.md`**（`step_0`→`step0.md` … `step_6`→`step6.md`），含该步 9 小节 + 每张图的"人读三件套"（题注 + 数据表 + Mermaid/Unicode 预览 + 图号；figure-spec JSON 进 figures.json，见下条）。该文件经本步 gate 用户确认后即为定稿。
  - **用户中途反复修改 = 回到对应 Step 重跑、覆盖该步的 `outputs/steps/stepN.md`、重新过 gate 确认**，绝不在母版里手工补丁某一节。母版永远是「读各步成果文件再拼」、不是工作面；因此上游一改、重估下游依赖后，只需重新组装，**不存在「来不及更新母版」的问题**。
  - **图表机器/人读分离（每步都适用）**：`outputs/steps/stepN.md` 里只放"人读三件套"（题注 + 数据表 + Mermaid/Unicode 预览 + caption + **图号**），**绝不内嵌 `figure-spec` JSON**；本步每张图的 `figure-spec` 对象**追加进 `outputs/figures.json` 并用 Write 落盘**（figures.json 是机读唯一图谱源、必需交付物）。`.md` 引用的每个 `fig-x-y` 必须在 figures.json 里存在。**只在 .md 画了表、没把 spec 落进 figures.json = 该图没完成**。详见 `references/report-figure-spec.zh-CN.md`。
  - `Step 1` 等时圈：`build_isochrones.py` 脚本自带 `--output-geojson` / `--output-html` 落盘（已支持），其地图交付物与"人读三件套"并入 `step1.md`，等时圈 `external_html` 规格进 `figures.json`。
  - `Step 6` 末：**用 Write 工具**把 `outputs/steps/step0.md`…`step6.md` 里已确认内容按 `report-skeleton.md` **确定性地读文件再组装**（不是凭记忆复述）成母版 MD，写入 `outputs/aquria-geo-positioning-report.md`（含 1-9 章 + 附录 A-D + 每章内嵌"人读三件套"，figure-spec 在 figures.json）。同时把各步 `outputs/figures.json` 合并/校验为最终全量 figures.json。中间件 `outputs/steps/*.md` 保留作附录 A 数据源 / 审计链。
  - `Step 7` 末：**用 Write 工具**先更新 `outputs/aquria-geo-positioning-report.md`（追加附录 E），再跑 `scripts/render_report_html.py`（固定的合并实现：母版 .md 全文 + figures.json → 单文件 HTML）产出 `outputs/aquria-geo-positioning-report.html`。最终交付 = `.md` + `figures.json` + `.html` 三件套。
  - 文件路径用相对路径 `outputs/...`，不写绝对路径或 `~/...`。
  - **任何一步如果只在聊天里口述了内容、没用 Write 落盘 `outputs/steps/stepN.md`（或终步的母版 .md/.html）= 该步没完成 = 必须返工**。这是最常见且最致命的错。

## 全局标准

- 任务开始先读 `references/evidence-rules.md`。
- 凡涉及可联网或时效性事实，必须用当前来源联网核实，不能只靠记忆或推断。
- 强制联网核实类目的**唯一权威清单**在 `references/evidence-rules.md`，此处不另留副本。
- 始终区分：`Verified Facts`、`Inferences`、`Open Hypotheses`。
- 绝不编造：转化率、意愿率、人口数、支付力数字、竞品去化。
- 用当前系统日期，绝不把历史日期写死进流程。
- Step 1 画等时圈时读 `references/amap-commute.md`。
- 客群方法遵循 `references/customer-subtypes.zh-CN.md`：宏观大类 → 细颗粒度子类 → 保留目标子类 → 聚类大类。该文件还提供默认穷尽的 9 大类 × 36 子类覆盖库；先据此穷尽枚举不漏客源，再按城市/地块合并、拆分、新增、剔除。`workflow.md` 中的"九大类/36 子类矩阵"即指这份可调默认库。
- **产品定位是一级交付物，目标是产出"给设计院的产品定位输入包"。** 从 Step 4 起读 `references/product-positioning.zh-CN.md`：进入定位前先做**联网 VOC 取证**（客户需求+产品口碑），结论含**项目调性定位**、**分面积段产品定位卡**、面积段货值配比、档次/总价、改善要素优先级。需求侧在 Step 4、竞品/土地侧在 Step 5、整合在 Step 6，报告独占一章。停留定位层，绝不输出设计参数（尺寸/材料/苗木交设计院）。
- **客户画像分两型、且都必须基于证据。** 客户章（报告 Ch6 / Step 4）= **咨询报告型**画像（理性、表格化、内部评审）+ 客户需求体系（JTBD 三层/场景/优先级/VOC 原声），见 `references/customer-profile-and-needs.zh-CN.md`；产品章（Ch8 / Step 6）= **设计输入型**画像（家庭生活场景 × 空间任务，给设计院），见 `product-positioning.zh-CN.md`。画像只能基于"搜索 + 公开 VOC"做**推断型画像**，每条标证据 + 置信度，**绝不臆想**。
- **报告 MD 与 figures.json 机器/人读分离，但都必须自带可视化。** 每个分析步骤：在 `.md` 当场放图表的"人读三件套"（题注 + 数据表 + Mermaid/Unicode 预览 + 图号），把对应 `figure-spec` JSON 追加进 `figures.json`（机读唯一图谱源、必须落盘）；**figure-spec 不内嵌进 .md**，.md 引用的 figure id 必须在 figures.json 里存在。详见 `references/report-figure-spec.zh-CN.md`；出什么图见 `references/visualization-spec.zh-CN.md`。
- **Step 6 后必须产出母版级完整 MD 报告**（按 `references/report-skeleton.md` 组装的第 1-9 章 + 附录 A-D）：**翔实**（每章承载来源步骤的全部关键结论 + 文字论证 + 证据 + 核心数据表，读母版某章 ≈ 读对应 stepN.md，绝不精简删内容）、保留「事实/推断/假设」三层分层、每章正文有"人读三件套"，对应 figure-spec 已在 figures.json。**组装是整合去重不是压字数，宁长全勿短漏**。
- **母版必须是咨询级报告，不是数据表堆**（见 `references/report-skeleton.md`「咨询级呈现规范」）：**结论先行**（每章首段先给核心判断 + 理由）、**论点—论据—结论链**（每张表/图前点明要回答什么、后给 so-what，禁止"裸表"）、**有判断有立场但标证据层**、**章节承上启下**、**决策导向**（落到"对决策意味着什么"、回答 Step 0 重点问题）。翔实保证"数据一条不少"，本规范保证"每条数据都服务于一个讲清楚的观点"。
- **Step 7 把下游 agent 交付指引写进主报告附录 E，最终交付 = `aquria-geo-positioning-report.md` + `figures.json` + `.html` 三件套，本 skill 不另出 brief、不直接生成 PPT**。附录 E 内含 ① PPT 结构与每页规格（分对象章节、每页结论+数据+证据+图、三层呈现）② 图表生成要求（受限词表、矩阵→heatmap、桑基/散点/热力适用场景、caption ≤30 字、数据时效标注）③ 下游怎么读 figures.json 取图（按 figure id） ④ Aquria GEO 调性与产品语言 ⑤ **对外交付甲方的 PPT 写作规范**（详见 `references/ppt-step7-spec.zh-CN.md` 表达规则节）：PPT 是给甲方决策层看的，**全文说人话**——业务词替代技术词（事实/推断/假设 vs `data_layer`、"数据截至 YYYY-MM" vs `as_of`、图就是图不命名 heatmap/sankey）、不出现 schema 字段 / 文件路径 / 脚本命令 / API 调用 / 内部研究日志，业务公式可上 PPT、底层算法细节（采样方法、插值方式、链路实现）归附录或不展示。**附录 E 必须自洽**：下游 agent 只读这份 MD 就能生成对外交付级 PPT 与图表，不需任何其他文件或额外上下文。
- **Step 0 起就主动引导用户补齐"只有用户有"的关键项**（参考 `references/input-checklist.zh-CN.md`）：只认用户已填的项启动，并把缺口拆成"我去查 / 找你要"两份清单交给用户。
- **联网取得的关键底数/数值必须让用户确认来源与数值、并可替换**（见 `evidence-rules.md`「联网数据的用户确认与替换」）：人口/存量/就业/收入/价格/竞品去化/释放率/漏斗系数等，列「数值｜来源｜证据层｜as_of｜置信度」确认表，gate 主动引导"有更权威/内部数据告知替换"；替换值登记为 Locked Input、下游沿用，附录保留"联网值 vs 用户值"可追溯。**搜了就直接用、不让用户确认 = 不合格**。适用 Step 3 容量、Step 4 单价/支付力、Step 5 竞品价/去化。
- **竞品信息 = 用户已提供竞品 ∪ 我联网穷尽枚举的竞品。** 务必带上用户在 Step 0 提供的竞品，绝不遗漏；Step 4 竞品锚定与 Step 5 竞品矩阵都先纳入用户竞品，再联网补充。**竞品发现必须穷尽、不能搜到几个就收手**：一手近身按本案半径约 3-5 km 内在售/待售/近期开盘同级一手逐个枚举，跨区平替按同总价带枚举，二手标杆按板块内客户必比枚举；末了列"已纳入 + 已知存在但剔除（注明原因）"自检穷尽性（详见 `workflow.md` Step 5）。这与"锚点≠板块全集"是同一类错。

## 步骤职责（与 frontmatter `csip.stages` 对齐，按业务展开）

> **落盘约定（每步通用）**：每个 step 跑完都按上节「落盘机制」把本步成果用 Write 写入 `outputs/steps/stepN.md`（`step_0`→`step0.md` … `step_6`→`step6.md`），经本步 gate 确认后定稿；用户改稿 = 回该步重跑、覆盖该文件、重新确认。下方仅列各步业务职责。

- `step_0` 初始化研究边界、日期、地块身份、证据规则、输出格式、必需输入。
- `step_1` 构建 30/45/60 分钟自驾、地铁、公交等时圈，含城市级与镇区级锚点。
- `step_2` **严格沿用 Step 1 用户已确认的等时通勤圈阈值与边界**（30/45/60 分钟分档由 Step 1 决定，本步不重切、不扩缩），把 POI 装入板块，将宏观大类展开为项目适配子类，含职业构成与驱动力映射。每个板块归属哪个通勤档由 Step 1 等时圈直接判定。**板块装箱必须穷尽**：先枚举 60 分钟圈内候选板块全集，再用 `scripts/assign_boards_to_bands.py`（point-in-polygon）或实测耗时逐个归档——**锚点只是 Step 1 的可达性校验样本，绝不能当板块全集**，否则圈内未列为锚点的板块会被整片漏掉。
- `step_3` 跑地缘存量与业缘就业容量引擎，对核心底数强制联网核实，再做职住去重。
- `step_4` 从子类池筛选保留目标子类，聚成 3-4 核心客群，经支付/竞品/地块素质测算单价，并建客群需求→产品要素映射。
- `step_5` 跑土地约束与竞品压力测试，强制联网核实竞品（含产品维度对标）并显式分析空白带。
- `step_6` 经四维评分、四端建议、四情景价格压力测试得出地客适配判断（**定价必须显式纳入 Step 0 锁定的拿地价格 / 楼面价**作为底层锚点，缺失则不动手），并整合产品定位输入包（项目调性 + 分面积段定位卡 + 货值配比 + 改善要素优先级）给设计院；本步结束前**用 Write 工具**把 `outputs/steps/step0.md`…`step6.md` **读文件再组装**（不是凭记忆复述）成母版级完整 MD 报告，落盘到 `outputs/aquria-geo-positioning-report.md`（含第 1-9 章 + 附录 A-D，每章内嵌"人读三件套"，figure-spec 在 figures.json；附录 A 收录 `outputs/steps/*.md` 作数据源/审计链），并合并/校验全量 `outputs/figures.json`。**组装须达咨询级**（结论先行 + 论点论据结论链 + 决策导向，见 report-skeleton 咨询级呈现规范），**翔实不精简**。**没落盘、或母版漏掉某个 step 文件的内容、或母版做成无观点的数据表堆、或 .md 引用的 figure id 不在 figures.json = 没完成**。
- `step_7` 把下游 agent 交付指引**直接写进主报告的附录 E**（PPT 结构规格 + 图表生成要求 + Aquria GEO 调性约束 + 对外交付 PPT 写作规范），**用 Write 工具产出交付三件套**：① **Write 更新** `outputs/aquria-geo-positioning-report.md`（追加附录 E；机器/下游 agent 读，正文只放人读三件套、不内嵌 figure-spec）② **Write 校验** `outputs/figures.json`（机读图谱源，.md 引用的 figure id 全在此）③ 跑 `scripts/render_report_html.py` 产出 `outputs/aquria-geo-positioning-report.html`（人类阅读 / 客户审阅 / 单文件转发用，由 .md 正文全文 + figures.json 合并渲染：figure id→内嵌真实 ECharts 图表、external_html→iframe）。本 skill **不另出独立 brief 文件、不直接生成 PPT**（PPT 由下游 agent 凭附录 E + figures.json 生成）。

## 必需参考

- `references/workflow.md`　步骤前置与产出
- `references/prompt-templates.md`　各步执行提示词
- `references/report-skeleton.md`　最终报告结构
- `references/report-figure-spec.zh-CN.md`　图表块标准（让 MD 自带可视化、下游稳定渲染）
- `references/visualization-spec.zh-CN.md`　各模块图表目录
- `references/customer-profile-and-needs.zh-CN.md`　咨询报告型客户画像卡 + 客户需求体系（Step 4 / 报告 Ch6）
- `references/product-positioning.zh-CN.md`　客群→产品定位模块，含设计输入型画像（Step 4-6 + 报告章节）
- `references/ppt-step7-spec.zh-CN.md`　Step 7 单份 PPT 重组规则
- `references/evidence-rules.md`　证据处理、置信度规则、唯一权威联网核实清单
- `references/output-schema.md`　每步输出契约
- `references/customer-subtypes.zh-CN.md`　分层客群方法与默认 9×36 覆盖库
- `references/quality-checklist.md`　交付前最终质检

## 脚本

- `scripts/validate_step_inputs.py`
  - 校验某步是否具备必需输入与前置产出
  - 输入包为 JSON 结构时，跑某步前使用
- `scripts/build_isochrones.py`
  - 调高德路径规划（`driving` 自驾 / `transit` 公共交通，含地铁+公交合并）对采样点/锚点计算 Step 1 可达性，产出等时圈点与多边形数据（轨道专属可达性按 `amap-commute.md` 口径单独拆）
  - 配置样例 `scripts/step1-config.sample.json`；测试 `scripts/test_build_isochrones.py`
  - 需高德 Web 服务 Key（`--api-key` 或 `AMAP_WEBSERVICE_KEY`）；支持 `--dry-run`
  - 用于产出 Step 1 的 `GeoJSON`/`CSV` 地图交付物 + 自含 AMap JS 地图 HTML（`--output-geojson` / `--output-html`，输入坐标须 GCJ-02）
  - 已对齐高德 **路径规划 v5**：耗时取 `cost.duration`（不是顶层 `duration`）、`transit` 必带 `city1/city2`（adcode，默认北京 110000，可在 config 用 `transit_city_adcode` 改）、`show_fields=cost`；批量请求带指数退避重试，单个目的地异常不再整批中断
- `scripts/collect_pois.py`（**Step 2 POI 底表，修 A2**）
  - 逐板块×类目（学校/商业/医疗/产业就业/轨交）做高德 POI 检索，建结构化 POI 底表，避免"只拿 Step 1 锚点当 POI 底表"导致板块刻画失真
  - 用法：`AMAP_WEBSERVICE_KEY=... python3 scripts/collect_pois.py --boards inputs/boards.json --output outputs/step2-poi.json`
- `scripts/assign_boards_to_bands.py`（**Step 2 板块装箱穷尽性保障**）
  - 把"候选板块全集"逐个归入 Step 1 等时圈通勤档（point-in-polygon），根治"拿手挑锚点当板块全集、漏掉圈内板块"
  - 用法：`python3 scripts/assign_boards_to_bands.py --boards inputs/boards.json --geojson outputs/step1-isochrone.geojson --mode driving --output outputs/board-bands.json`（`boards.json` = `[{name,lng,lat,sector?}]`，坐标 GCJ-02 与等时圈同系）
  - 输出按 30/45/60/圈外分组，便于人工核对穷尽性
- `scripts/render_report_figures.py`（**组件级**，echarts 图表渲染逻辑在此；只把 figures.json 渲染成"图表画廊"HTML，用于快速预览图）
  - 图源直接是全程维护的 `outputs/figures.json`（不再从 .md 抽取——figure-spec 本就不在 .md 里）。
  - 用法：`python3 scripts/render_report_figures.py outputs/figures.json -o outputs/report-figures.html`
- `scripts/render_report_html.py`（**Step 7 最终客户交付 HTML 的官方渲染器，固定的"合并"实现**）：把母版 .md 全文（标题/段落/数据表/结论，**正文一字不丢**）转 HTML，并在每个 `→ 见 figures.json#fig-x` 引用处就地内嵌对应真实 ECharts 图表（external_html 类型走 iframe），产出单文件、可双击打开的咨询报告。复用 `render_report_figures.py` 的图表逻辑，不分叉。
  - 用法：`python3 scripts/render_report_html.py --report outputs/aquria-geo-positioning-report.md --figures outputs/figures.json -o outputs/aquria-geo-positioning-report.html`
  - 墙内/离线：加 `--echarts <本地 echarts.min.js 路径>` 避免 CDN 白图。
- `scripts/audit_outputs.py`（**可选** —— 同上，本地预审用）
  - 把质检清单里**可机器判定**的部分变成 pass/fail：figure-spec 字段与分类型必填项、data_layer 合法性、bar 占比≤30%、报告每章有图块与三层分层、用户竞品是否漏掉
  - 用法（可选自查）：`python3 scripts/audit_outputs.py --figures figures.json --report 母版.md [--competitors "竞品A,竞品B"]`
  - 主报告 / brief 出完后顺手跑一下自查，**有问题自己改掉再交**；脚本只兜结构层，内容对不对仍要人把关。

## 常见错误

- 在 Step 1、Step 2 产出存在前就跑 `Step 3`
- 前置步骤变更后忘记重跑下游逻辑
- **上一步产出没让用户当步确认就跑下一步**（结果是末步才发现 Step 1 通勤圈就画错了，前 6 步全部返工——成本极高）
- **Step 2 没按 Step 1 用户确认的通勤圈阈值/边界做板块装箱**（如在 Step 2 自行把通勤圈拉大、自行新增 60 分钟外的板块、自行重切时间档），导致 Step 3-6 全部建在错的基底上
- **把 Step 1 锚点当 Step 2 的 POI 底表**：板块的学校/商业/医疗/产业/轨交只取那十几个手挑锚点，板块刻画失真。POI 底表必须用 `scripts/collect_pois.py` 逐板块×类目检索（修 A2）
- **把 Step 1 手挑锚点当板块全集**：只拿被列为锚点的几个板块去做 Step 2 装箱，漏掉落在 30/45/60 等时圈内、却没被列为锚点的板块（天通苑、立水桥、霍营、沙河、生命科学园、马连洼、唐家岭、来广营…）。板块装箱必须**穷尽枚举候选板块全集**，用 `scripts/assign_boards_to_bands.py`（point-in-polygon）或实测耗时逐个归档；锚点只是可达性校验样本。漏板块 = Step 3 容量与 Step 4 客群直接缺口
- 把样例报告当作可复用的事实库
- 把案头推断与官方数据混成一个不分层的结论
- 把"理论买得起"当作"现在愿意买"
- 跳过"宏观大类 → 细子类 → 保留目标子类 → 聚类大类"的顺序
- 每步结尾忘记重述置信度与未决假设
- 把"只有用户手上才有的数据"（一手竞品完整去化/库存、内部判断、内部货值口径等）当成"查不到"直接跳过，而不主动向用户索要
- 因清单里大量空项就一律停下报缺失，而不是从已填项启动、把缺口分"我去查/找你要"两类
- Step 4 竞品锚定或 Step 5 竞品矩阵遗漏了用户在 Step 0 已提供的竞品
- **联网底数"搜了就用"、不让用户确认来源与数值、不给替换机会**：人口/存量/就业/收入/价格/竞品去化/释放率/漏斗系数等直接代入算容量算定价，没出「数值｜来源｜证据层｜as_of」确认表、没在 gate 引导用户用自有/内部数据替换。正确：先列来源确认表 → 用户确认或替换（替换值登记 Locked Input、下游沿用）→ 再推进（见 `evidence-rules.md`）
- **竞品发现不穷尽**：只联网搜到几个就收手，漏掉本案半径 3-5 km 内在售/待售的同级一手（与"把锚点当板块全集"同类错）。竞品集须按三类各自的"全集网"穷尽枚举 + 列剔除项自检
- 把产品定位当成一句话附带，而不把需求→要素映射和面积段货值配比当一级产出
- 越过定位/设计边界，输出设计参数（户型尺寸、立面、园林苗木）而非停留定位层
- 给出面积段或货值配比却没有明确容量与支付力支撑
- **报告只有文字、缺图**：.md 章节没有"人读三件套"（题注+数据表+预览+图号），或图画了但 figure-spec 没落进 `figures.json`（下游就没确定性图源）。把图推迟到 Step 7 也是错
- **把 figure-spec JSON 内嵌进 .md**（旧做法，已废止）：污染人读版、与 figures.json 重复。正确是 .md 只放人读三件套 + 图号，spec 进 figures.json
- **一律用条形图**：把矩阵/交叉表错画成 bar（应 `heatmap`）、把映射错画成 bar（应 `sankey`）、把等时圈错画成 bar（应用地图交付物）、把事实/口径清单硬做成图（应用表格）。bar 只用于少数类目量级对比，不是兜底默认；选型见 `report-figure-spec.zh-CN.md`
- Step 7 附录 E 引用了主报告里不存在的 figure-spec id，或主报告外的事实/数字
- Step 7 在本 skill 内直接生成 **PPT**（PPT 交下游 agent 凭附录 E + figures.json 生成）。注意：`figures.json` 是本 skill **必须产出**的机读图源，不是"交给下游生成"——别再按旧说法跳过它
- Step 7 把附录 E 单独存成另一个文件，而不是并入主报告（应**一份 MD 全交付**，下游 agent 不需翻多份文件）
- Step 7 只产出 .md 不产出 .html（**双交付**：.md 给机器/下游 agent，.html 给人类客户审阅；缺一不可）
- Step 7 的 .html 不是「.md + figures.json」的同源渲染（如 .html 缺图、figures.json 里的图未渲染为真实 ECharts、内容与 .md/figures.json 不一致），导致客户看到的不是完整可视化版本
- **把报告内容在聊天里口述完事，没用 Write 工具落盘到 `outputs/aquria-geo-positioning-report.md` / `.html`**（这是测试中最高频且最致命的错——前 7 步全做完，文件根本没生成；CSIP 平台会自动注入 Write 约束、Claude Code 不会，所以正文必须显式说"用 Write 工具落盘"）
- **每步只在聊天里输出、没落盘 `outputs/steps/stepN.md`**：导致 Step 6 只能凭上下文记忆"复述"前几步，越长越丢内容，最终母版残缺不全（"最终报告没把各步整合进去"的根因就在这）。每步必须落 step 文件，母版才能读文件确定性组装
- **在母版里手工改某一节、而不是回到对应 Step 重跑覆盖 `stepN.md`**：用户改稿时直接编辑大母版文件易漏改/串节，且与 step 文件不一致。正确做法：改 = 回该步重跑 → 覆盖该步 `stepN.md` → 重新过 gate → 重新组装母版（母版永远是派生物，不是工作面）
- **Step 6 组装母版时漏掉某个 `stepN.md` 的内容、或没把 `outputs/steps/*.md` 收进附录 A 审计链**
- **把母版组装成精简摘要**：每章只写三五行结论、丢掉来源步骤的数据表/证据/论证。母版要**翔实**——读某章 ≈ 读对应 stepN.md（数据表与结论一条不少，只做去重+连贯化），宁长全勿短漏。`.html` 同源同样翔实
- **竞品/客户画像"只给一张汇总表、不逐个展开分析过程"**：竞品只列"项目/均价/面积/状态"五列表，不做每个竞品的逐个深档——尤其**产品维度全清单 dossier**（总图排布/逐户型点评/得房率/精装单价+品牌清单/景观园林风格+树种+设计单位/样板间场景设定/会所配套/公区大堂地库/车位/智能化/立面材质/物业口碑/特有卖点+差评 VOC），见 `product-positioning.zh-CN.md` 第七节；也漏市场维度（去化/库存/推售/拦截关系）。客户只给聚类占比表，不做每个核心客群的咨询报告型画像卡（基本盘+支付决策+触发抗性，带证据列）+ 客户需求体系（JTBD 三层×场景×优先级×VOC），见 `output-schema.md` Step 4 与 `customer-profile-and-needs.zh-CN.md`。**只有结果没有过程 = 不合格**——竞品逐个（先产品 dossier 逐维搜全、再汇总对比）、画像逐个，是一级产出不是附带
- **把母版做成"数据表堆"、没观点（裸表）**：甩一张表却不解读、每章没有"结论先行"的判断、读完只"知道了什么"不知道"该怎么做"。翔实 ≠ 数据堆——每张表前点明要回答什么、后给 so-what，每章首段先给判断，全报告回答 Step 0 重点问题（见 `report-skeleton.md`「咨询级呈现规范」）
- **漏用 Step 0 的 Locked Inputs**：用户告诉你拿地价格 5 万/㎡、楼面价 X 元/㎡、内部货值口径、点名某个竞品，下游 Step 4-6 居然没纳入定价或决策（典型 case：Step 6 定价压力测试不包含拿地价格，定出来的总价脱离商业逻辑；Step 5 竞品矩阵漏掉用户在 Step 0 点名的"必须对标"项）。**每个 Step 开始前必须先复述本步要用的 Locked Inputs**，绝不用"模型推断"代替"用户已提供"
- Step 6 定价测算没有显式回答"拿地价格 X 元/㎡ 对最终定价 / 利润压力测试的影响是 Y"，导致拿地决策没有锚定底层成本
- Step 7 附录 E 写得不自洽：缺 PPT 结构 / 缺图表硬规则（受限词表、矩阵→heatmap、caption、数据时效）/ 缺 Aquria GEO 调性 / 缺对外交付 PPT 写作规范，导致下游 agent 还要回问
- Step 7 附录 E 没把"对外交付甲方的 PPT 写作规范"写进去，导致下游 agent 生成的 PPT 出现程序术语（`figure-spec` / `data_layer` / `as_of` / `heatmap` / `csip.outputs` / 脚本命令 / 文件路径），客户看不懂、像技术 review 而不像咨询交付
- Step 7 附录 E 没明确区分"业务公式可上 PPT / 算法细节归附录"，下游 agent 把底层采样方法、插值算法、KANO 划分逻辑直接放进 PPT 正文，挤掉决策结论
