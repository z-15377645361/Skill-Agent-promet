# PPTX 平台适配清单（ADAPTATIONS）

upstream 原样快照在本目录（`_upstream/pptx/pptx-generator/`）；下面是**必须**在适配版（`workflow/pptx-generator/`）上始终保持的平台改造。每次重新拉 upstream 后逐条对照重应用。

> **真源**：适配后的 skill 在 `project_sources/skills/workflow/pptx-generator/`，平台运行时只读这里。本目录只存原样快照，**不被 `metadata.toml` 注册、不进 `projects/`、不被测试扫描**——改流程在 `workflow/` 改，不在这里改。

---

## 不变量清单（每次同步逐条核对）

### 1. 必带 `csip` 块（单 stage `generate`，无 gate）
- **为什么**：upstream 无 `csip` frontmatter。缺它平台不把它当 CSIP 工作流——stage / `[STATE:]` marker / `outputs` 采集全部失效。无 gate 是刻意的：让一个 turn 跑到 `completed`，契合一次性任务端点。
- **内容**：`mode: conversation`；1 个 stage `generate`；**无 gate**；`outputs` = `presentation.pptx`（`type: application/vnd.openxmlformats-officedocument.presentationml.presentation`，`required: true`）。
- **验证**：`SkillFrontmatter.model_validate(frontmatter)` 通过；无 gate；outputs 含 `presentation.pptx`。

### 2. 输出路径 = `output/presentation.pptx`
- **为什么**：平台只从 `workspace/output/<name>` 采集声明产物（系统 prompt anchor 强制）。upstream 默认写 `slides/output/presentation.pptx`，会采集不到。
- **改**：SKILL.md 生成步骤的 compile.js 写 `./output/presentation.pptx`；产物声明名与 `csip.outputs` 一致。
- **验证**：`grep -n "output/presentation.pptx" workflow/pptx-generator/SKILL.md` 命中；无残留 `slides/output`。

### 3. 不引入 soffice / pdftoppm / markitdown / Task 依赖（Phase 1 安全边界）
- **为什么**：这些在平台 bash 白名单 / allowed_tools 外（Phase 1 不放宽）。SKILL.md 不得指示模型调用它们，否则模型会反复撞策略拒绝。
- **改**：删视觉 QA 闭环、markitdown 读取、XML 编辑、子代理并发段。
- **验证**：`grep -niE "soffice|pdftoppm|markitdown|subagent|Task tool" workflow/pptx-generator/` 仅在「明确说明不可用」语境出现或全 0。

### 4. 无 persona 前缀（若 upstream 引入）
- 平台 prompt 规范要求 declarative，禁「你是 X」。upstream 当前无此问题，重新同步时核对。

### 5. `references/pptxgenjs.md` 必带 SCATTER/BUBBLE 数据形态段
- **为什么**：upstream 的 Charts 段只演示 BAR/LINE/PIE（`{name, labels, values}` 类目型），对 SCATTER/BUBBLE 只在 Quick Reference 列了名、零格式说明。实际生产里模型把 SCATTER 当 BUBBLE 写（X 进 `values`、Y 塞进 `sizes` 的单 series），pptxgenjs 不报错、静默生成只有 X 轴、零数据点的**空白图**（线上 single-site 报告第 16/29 页散点图空白即此因）。
- **改**：`workflow/pptx-generator/references/pptxgenjs.md` 在 Charts 段加「SCATTER & BUBBLE — a different data shape」子节（首 series = 共享 X 轴、后续每 series = 自己的 Y；`sizes` 仅 BUBBLE；附 `[[x,y,size]]` 点阵 → 转置成 series 的指引），并在 Common Pitfalls 加第 9 条。
- **验证**：`grep -niE "SCATTER & BUBBLE|first series.*X|sizes.*BUBBLE" workflow/pptx-generator/references/pptxgenjs.md` 命中。
- **配套硬防线**：`src/mcp_servers/pptx.py` 的 `validate_deck` 对 `<c:ser>`=0 的图报 `empty_chart` FAIL（不依赖 skill 文档，任何空图都拦）。

### 6. `references/pitfalls.md` + `slide-types.md` 必带「会折行的文本框默认 shrink-to-fit」
- **为什么**：upstream 只在「长标题」场景提 `fit:"shrink"`。密集数据卡 / 定位卡的值格放两段式串（如「三居两卫/南北通透/三朝南面宽」）会在窄格里折成 2 行，PowerPoint 不裁剪文本框 → 第二行溢出压住下一行，视觉上文字互相遮住 / 被截（线上 single-site 报告第 34 页即此因）。
- **改**：`pitfalls.md` 把「Prevent text wrapping in titles」扩成「Shrink-to-fit any box whose text can wrap」——凡可能折行的文本框（标题、卡片值格、caption、表格式行）默认加 `fit:"shrink"`，附密集卡片示例 + 值格 `h≥0.33in` 建议；`slide-types.md` 的「Content Volume: Dense」补硬指引：密集卡值格必须开 shrink-to-fit。
- **验证**：`grep -niE "Shrink-to-fit any box|fit: ?\"shrink\".*cell|value cell.*shrink" workflow/pptx-generator/references/` 命中。
- **配套软信号**：`validate_deck` 把 overflow 警告按 autofit 有无拆成 `overflow_no_autofit`（无 shrink-to-fit，真会溢出遮挡，高信号可执行）vs `overflow`（autofit 可能缩放）。两者都不阻断——溢出是无字体度量的模糊估算，提成失败会让 must-fix 循环永不收敛。
