# Realestate 交付变更日志（CHANGELOG）

记录每次产品交付：**产品交付了什么** + **平台适配了什么**。最新在最上。

本目录的 skill 文件是产品**原样交付**的快照（只留当前一版；历史版本查 git）。适配后的运行版在 `project_sources/skills/workflow/single-site-positioning-workflow/`，平台运行时只读那里；本目录不被 `metadata.toml` 注册、不进 `projects/`、不被测试扫描。

---

## 2026-06-17（产品引入「每步落盘成果文件 + figures.json 机读图源分离」机制 + 新增 3 个脚本；平台按 Path A 重适配）

产品把报告生产从「最后一步凭记忆组装」改成「每步落盘 `stepN.md` → 母版读文件确定性组装」，并把 figure-spec 从内嵌 .md 拆出到独立 `figures.json`（机读唯一图源、升为必需交付物），新增 3 个 bundled 脚本。平台按 Path A 吸收全部业务方法论，剥离脚本机械层，保留既有不变量。

**产品交付了什么（`_upstream/` 工作树新交付）：**

- **每步落盘成果文件机制**：每个 Step 跑完用 Write 写 `outputs/steps/stepN.md`（唯一事实源、经 gate 定稿）；母版由 Step 6「读 step0-6 文件再确定性组装」，不靠记忆复述；用户改稿 = 回该步重跑覆盖 `stepN.md` 重过 gate。修掉「最终报告没整合全」。各 gate label + `output-schema.md` + `report-figure-spec.zh-CN.md` 同步。
- **图表机器/人读分离**：`.md` 只放"人读三件套"（题注 + 数据表 + Mermaid/Unicode 预览 + 图号），**figure-spec JSON 不再内嵌 .md**，全部追加进 `figures.json`（升为**必需交付物**，靠 figure id 绑定）。`report-figure-spec.zh-CN.md` 大幅重构。
- **母版咨询级呈现规范 + 翔实不精简**：结论先行 / 论点-论据-结论链（禁裸表）/ 决策导向；翔实保证数据一条不少（读某章 ≈ 读对应 stepN.md）。`report-skeleton.md` 新增「咨询级呈现规范」节。
- **联网底数用户确认与替换**：人口/存量/就业/收入/价格/去化/释放率/漏斗系数等列「数值｜来源｜证据层｜as_of｜置信度」确认表，gate 引导用户用内部数据替换、登记为 Locked Input。`evidence-rules.md` / `workflow.md` Step 3 同步。
- **板块 / 竞品穷尽枚举**：板块装箱穷尽候选全集（锚点≠板块全集）；竞品三类各按"全集网"穷尽 + 列剔除项自检 + 产品维度逐个 dossier（不只汇总表）。`workflow.md` Step 2/5 同步。
- **新增 3 个 bundled 脚本**：`collect_pois.py`（逐板块×类目高德 POI 检索）、`assign_boards_to_bands.py`（point-in-polygon 板块装箱穷尽性）、`render_report_html.py`（Step 7 母版 .md + figures.json → 单文件 HTML 官方渲染器）；`build_isochrones.py` 对齐高德路径规划 v5。

**平台适配了什么（运行版 `workflow/`，`_upstream/` 不动）：**

- **保留全部既有不变量**：stage/gate id 不变（`step0_initialize…step7_decks` / `gate_step0…gate_step7`、kind 全 `provide_info`）；输出名沿用平台 `positioning-report.md/.html`（非产品 `aquria-geo-positioning-report.*`）；CSIP STATE 纪律 3 段原样；Step 1 通勤走 `mcp__amap__commute_reachability`；runtime 树**零 bundled 脚本**；「收尾+引导」可见回复块；品牌中立。**仅 gate label 文案随产品丰富 + 新增 outputs，非 stage/gate 结构变化，doc-map 无需同步**。
- **吸收每步落盘机制**：路径 `outputs/steps/stepN.md` → 平台 `output/steps/stepN.md`（写进 `output/` 子目录，平台 `iterdir` 非递归故不污染结果面板、作内部审计链）。**step 文件不声明为 frontmatter output**（子目录违反 basename 规则 + 7 个强制 gate 过重），靠 body「没落盘=没完成」强语言约束（与产品同构）。
- **figures.json 升为声明 output 决策（推翻 2026-06-10「不声明」旧态）**：产品把它中心化为必需机读图源，且是模型 Write 的纯数据（非脚本），不破坏任何不变量。故声明为 `required: true` output（`stage=step6_fit`，basename `figures.json`，写 `output/`），享 per-gate 强制 + 资源浮现。同步把 SKILL.md 旧说法「不输出 figures.json / 交给下游生成」全部改正。
- **剥离 3 个新脚本**：① `render_report_html.py` → 模型据 .md 正文 + figures.json 直接渲染（既有「模型直渲 HTML、不跑脚本」不变量）；② `assign_boards_to_bands.py` → 模型把板块中心点对照 Step 1 `output/step1-isochrone.geojson` 做 point-in-polygon，或用 `mcp__amap__commute_reachability` 实测耗时归档；③ `collect_pois.py` → **升为平台工具 `mcp__amap__poi_search`**（见下）。`render_report_figures.py` / `audit_outputs.py` 沿既有适配（模型直渲 / 对照 quality-checklist 自查）。
- **新增平台 MCP 工具 `mcp__amap__poi_search`**（同次落地，比照 2026-05-26 `build_isochrones.py`→MCP 先例）：把 `collect_pois.py` 的高德 `/v5/place/around` 逐板块×类目 POI 检索搬进平台进程（`src/mcp_servers/amap.py`，与 `commute_reachability` 同 server / 同 `AMAP_WEBSERVICE_KEY` / 同 host `restapi.amap.com`，squid 白名单已含、**无需改 squid**）。厚工具：一次传候选板块全集，内部批量 board×类目、按 (POI 名, 板块) 去重、返回结构化 POI 底表 + 分板块类目计数 + 单格失败降级。加进 `amap.TOOL_NAMES`（自动流入 `ALL_MCP_TOOL_NAMES` → `allowed_tools` + 脱敏 denylist，单一真源，config 无需改）。SKILL.md / workflow.md 的 POI 步骤直接调该工具（不再走 `mcp__online__search` 兜底）。测试 `tests/unit/mcp_servers/test_amap.py` 补 7 项（注册/schema/去重汇总/降级/默认类目/handler/校验）；docs/DEPLOY §1.1 + docs/03 §8.1 同步。**密钥不进沙箱、出网走白名单、返回过 PostToolUse 边界扫描**——纯本地脚本拿不到这三条，故升 MCP 而非留脚本。
- **`amap-commute.md` 产品改动不适用**：产品这次只在该文件加了高德双 key（Web 服务 key vs JS API key）说明，针对 `build_isochrones.py` 脚本渲染；平台版用 MCP（key 在进程内）+ Leaflet 零 key 栅格瓦片渲染，故跳过、保持平台版不变。
- 验收：`test_workflow_skills_frontmatter` / `test_csip_frontmatter_strict` / `test_skill_references_resolve` / `test_security_sanitize` 等 237 项全绿；SKILL.md + references 零脚本 / 零产品路径(`outputs/`) / 零品牌(`aquria`)残留（用户项目文件夹模板的 `outputs/stepN/` 与 PPT 负面示例清单除外，属合法保留）。

## 2026-06-10（产品重构 Step 7 → 附录 E + 图表块体系；平台按 Path A 重适配）

产品把报告体系重构为「figure-spec 图表块为中心 + 9 章 + 附录 A-E」，并把 Step 7 从「直接生成 PPT」改成「把下游 agent 交付指引写进母版报告附录 E、产出 .md + .html 双交付」。平台按 Path A 吸收全部业务方法论，但剥离 bundled 脚本机械层、保留既有平台不变量。

**产品交付了什么：**

- **Step 7 不再直接产 PPT**：改为把「PPT 结构规格 + 图表生成要求 + 调性约束 + 对外交付 PPT 写作规范」写进母版报告**附录 E**，PPT 交由下游 agent 凭附录 E 生成；本步同时产出 .md（机器/下游读）+ .html（客户审阅）双交付。
- **报告重构**：第 1-9 章主报告 + 附录 A-D（数据源/公式/figures 清单/研究局限），每章内嵌图表块（数据表 + Mermaid/Unicode 预览 + `figure-spec` JSON）。
- **新增 4 个 reference**：`customer-profile-and-needs.zh-CN.md`（咨询报告型客户画像 + JTBD 需求体系）、`product-positioning.zh-CN.md`（客群→产品定位 + 设计输入型画像）、`report-figure-spec.zh-CN.md`（图表块标准）、`visualization-spec.zh-CN.md`（各模块图表目录）。
- 产品定位升为一级交付物（项目调性 + 分面积段定位卡 + 货值配比 + 改善要素优先级）；客户画像分「咨询报告型 / 设计输入型」两型且都要基于证据。
- upstream 快照新增产品侧脚本 `render_report_figures.py`（figure-spec → ECharts HTML）、`audit_outputs.py`（结构层自查），并保留 `build_isochrones.py` / `validate_step_inputs.py`。

**平台适配了什么（运行版 `workflow/`，`_upstream/` 不动）：**

- **保留平台不变量**：① Step 1 通勤圈走 `mcp__amap__commute_reachability`（非 `build_isochrones.py`）② runtime 树**零 bundled 脚本** ③ CSIP STATE 纪律 3 段（防过早完成 + 强制 `output/positioning-report.md` 落盘，源 commit `0fc6514`）原样保留 ④ stage/gate id 不变（`step0_initialize…step7_decks` / `gate_step0…gate_step7`、kind 全 `provide_info`），仅把 label 换成更丰富的中文——**非 stage/gate 结构变化**，doc-map 无需同步。
- **剥离脚本机械层（~20 行）**：`build_isochrones.py` → MCP 取数后模型写 GeoJSON/CSV/HTML 到 `output/`；`render_report_figures.py` → 模型从正文 figure-spec 块直接渲染自含 ECharts HTML；`audit_outputs.py` → 对照 `quality-checklist.md` 自查；`validate_step_inputs.py` → 模型按 `workflow.md` 的 Required Inputs 自检。涉及 `amap-commute.md` / `workflow.md` / `ppt-step7-spec` / `quality-checklist` / `report-skeleton` / `report-figure-spec` / `visualization-spec`。
- **`figures.json` 作为模型自产数据 manifest 保留**（是数据不是脚本，不违反「零脚本」约束）；不声明为独立 output 文件。
- **输出名沿用平台 `positioning-report.md` / `.html`**（非产品的 `aquria-geo-positioning-report.*`）：STATE 段硬引用此名、减 churn、避免品牌词进路径；`.md` `required: true`（STATE 纪律保证 completed 前已落盘）、`.html` `required: false`。
- figure-spec 示例 `path` 由 `outputs/` 校正为平台 runtime 的 `output/`。
- 验收：`validate_skill_frontmatter` 通过；`test_workflow_skills_frontmatter` / `test_csip_frontmatter_strict` / `test_skill_references_resolve`（14 reference 全 resolve）/ `test_security_sanitize` 全绿。

## 2026-05-26（高德脚本 → MCP tool）

把 Step 1 通勤圈的跨边界能力从「skill 自带 Bash 脚本」迁成「平台 MCP tool」，业务流程不变。

- **新增平台 MCP server** `src/mcp_servers/amap.py`，工具 `mcp__amap__commute_reachability`（厚工具，lift-and-shift 自原 `scripts/build_isochrones.py`）：单 origin 对一组 anchor + 径向采样点，按 driving/transit 算路、分 30/45/60 分钟档、返回每模式可达表。`requests`（同步）→ `httpx`（异步）；采样几何 / 分档 / 汇总等 provider 无关逻辑一并内置。
  - **为什么必须上 MCP，不留脚本**：高德 key（`AMAP_WEBSERVICE_KEY`）只在平台进程内读，不进沙箱（沙箱读不了 `.env`，经 Bash argv 传 key 会落审计日志）；出网走 squid 白名单；返回值过 PostToolUse 边界扫描。纯本地脚本拿不到这三条。
- **接线**：`config.py` 按 `mcp_servers` opt-in 门控 + tool 名进 `allowed_tools` + 挂载；`deploy/squid.conf` + `docs/DEPLOY.md §1.1` 加 `restapi.amap.com`；`docs/03 §8.1` 同步；`metadata.toml` 的 realestate 项 `mcp_servers = ["online", "amap"]`。
- **skill 侧**：`references/amap-commute.md` 的 Step 1 从「跑脚本」改为「调用 `mcp__amap__commute_reachability`，拿回可达表后把 GeoJSON/CSV/HTML 写到 `output/`」。删除 skill bundle 内 `scripts/build_isochrones.py`、`test_build_isochrones.py`、`step1-config.sample.json`（逻辑迁入 tool，测试迁入 `tests/unit/mcp_servers/test_amap.py`，样例数据转测试 fixture）。upstream 快照仍保留这三个原始文件。
- **`scripts/validate_step_inputs.py` 内联进 SKILL.md 并删除**：纯本地、无密钥无网络，不该是脚本也不该是 MCP tool。其 `REQUIREMENTS` 表本就是 `references/workflow.md` 各步 Required Inputs 的机读副本，故不复制字段表；`Workflow Rule` 改成「跑某步前按 workflow.md 的 Required Inputs 自检——前置步产物已存在、必填字段非空，缺则停下列出」，由模型推理完成。删掉 skill bundle 内 `scripts/`（整目录），upstream 快照保留原件。
- 部署要求：`restapi.amap.com` 必须在 squid 白名单 + 提供 `AMAP_WEBSERVICE_KEY`，否则该 server 不挂载（工具不出现），Step 1 通勤圈无法执行。

## 2026-05-25（CSIP 适配）

产品交付的 `single-site-positioning-workflow` 无 `csip` 块，平台不把它当 CSIP 工作流。适配为平台 CSIP 入口工作流。

- **加 `csip` 块**：`mode: conversation`；8 个 stage（`step0_initialize` … `step7_decks`）。
- **每个 stage 带 `provide_info` 门**：这是手动逐 Step 工作流（「不 auto-advance，用户显式选每一步」）。无 gate 的 stage 会被 backend 判定「无需用户、自动继续」而被静默跳过——手动流的每个边界都要停下等用户输入下一步指令 + 任何缺失输入，`provide_info` 是唯一能承载自由文本（「Step N」+ 输入/修改）的门类（`confirm` 按钮承载不了）。
- **`outputs`**：`positioning-report.md` / `positioning-report.html`（均 `required: false`）——手动流可能在 Step 6 前就停，声明 required 会触发误报「缺产物」。每步中间产物（含 Step 1 地图、Step 7 deck）靠平台 `output/` 扫描以 intermediate 资源浮现。
- body 纪律：upstream body 本身干净（declarative、无 persona、无绝对路径、markdown 合规），仅新增 `Deliverables` 段把声明的 outputs 与 report-skeleton 最终报告对齐。
- 注册：`metadata.toml` 新建 `[project.realestate]`（`mcp_servers = ["online"]`）。
