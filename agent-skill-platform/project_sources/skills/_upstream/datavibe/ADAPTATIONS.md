# Datavibe 平台适配清单（ADAPTATIONS）

产品按业务交付原始 skill 到本目录（`_upstream/datavibe/`）；下面是**必须**在适配版上始终保持的平台改造。每次产品重新交付后，逐条对照重新应用——机械部分（persona / schema / body 纪律）可跑 `ysinsight-conversation-skill-audit`，业务特定项按本清单手动处理。

> **真源**：适配后的 skill 在 `project_sources/skills/workflow/`，平台运行时只读这里。
> 本目录只存产品**原样交付**，**不被 `metadata.toml` 注册、不进 `projects/`、不被测试扫描**——改业务流程在 `workflow/` 改，**不在这里改**。

---

## 不变量清单（每次交付逐条核对）

### 1. orchestrator 必须带 `csip` 块
- **为什么**：产品交付的 orchestrator 没有 `csip` frontmatter。缺它平台不把它当 CSIP 工作流——stage / gate / `[STATE:]` marker / outputs 采集全部失效。
- **内容**：`mode: conversation`；9 个 stage（Stage 1 / 2 / 3 / 3.8 / 3.5 / 4 / 4.5 / 5 / 6）；4 个 gate（`gate_summary` / `gate_hypothesis` / `gate_knowledge_fallback` / `gate_report`）；`outputs` = 本次交付 body 实际写盘的产物文件名。
- **⚠ 产物文件名会变**：2026-05-25 交付把产物从 `final_report.md` / `report.html` 改名为 `insight-report.md` / `insight-report.html`。`csip.outputs` 必须跟随 body 实际写的名字，否则产物采集不到。
- **验证**：`SkillFrontmatter.model_validate(frontmatter)` 通过；stage/gate/outputs 与 body 的 Stage/Gate/产物声明一致。

### 2. KB 工具名 = `mcp__knowledge_qa__ask(question, database)`
- **为什么**：产品反复交付 `ys-knowledge-base:knowledge_qa`（含 2026-05-25）——**平台没有这个工具**（`src/config.py` 白名单只有 `mcp__knowledge_qa__ask` / `mcp__knowledge_qa__list_databases`），且常漏掉**必传的 `database` 参数**。原样上线 → 所有 KB 查询直接失败。
- **改**：工具名改回 `mcp__knowledge_qa__ask`；恢复 `database` 参数，并**固定传「public社媒库」**——本流程社媒数据只来自这个库，不选其他库、不调用 `mcp__knowledge_qa__list_databases`（2026-06-01 业务要求，原「默认通用社媒库 + 声明品类时选专项库」已废弃）。涉及 orchestrator Stage 3.5（Step B + 整理格式）+ opportunity-monitor Step 1（主 `datavibe` skill Stage 3.5 Step B 同改，但它平台自写、不在产品重交付范围，不受本清单约束）。
- **验证**：`grep -rn "ys-knowledge-base" workflow/datavibe-*` 全 0；KB 查询点命中 `mcp__knowledge_qa__ask`。

### 3. 去掉 persona 前缀
- **为什么**：平台 prompt 规范要求 declarative，禁止「你是 X」「以 X 身份/双重身份执行」这类角色扮演开场（会让输出风格漂移）。
- **改**：删除 orchestrator + 5 个 workshop 开头的「以 `…顾问` 身份 / 双重身份执行」句。
- **验证**：`grep -rnE "双重身份|以.{2,25}身份(执行|主持)|你是一?[名个]"` 全 0。

### 4. HTML 样式 canonical 在 `_shared/datavibe/`
- **为什么**：平台以 `project_sources/skills/_shared/datavibe/html-style-spec.md` 为唯一真源，`tests/unit/test_skill_shared_assets.py` 校验 6 份 vendored 副本与它字节一致。产品自带一套样式 + 自己的 `scripts/sync-style-spec.sh`（以 orchestrator 为真源）——与平台结构冲突。
- **改**：采纳产品样式**内容**为 `_shared` canonical（改写头部指回 `_shared`）；跑 `_shared/datavibe/sync-style-spec.sh` 同步 6 份；**删除**产品的 `orchestrator/scripts/sync-style-spec.sh`。
- **验证**：`pytest tests/unit/test_skill_shared_assets.py` 绿。

### 5. Stage 7 合并写回声明的产物文件（不另存新文件名）
- **为什么**：历史核心 bug——workshop 赋能产出被另存成 `product_innovation.html` / `concept_directions.html` 等新文件名，导致置顶的最终报告停留在赋能前旧版、赋能内容散落不可见。
- **核对**：Stage 7「合并交付」必须把赋能章节**原地扩展写回** `csip.outputs` 声明的产物（当前 `insight-report.md` / `insight-report.html`），不新建文件名。2026-05-25 交付产品已自带「原地扩展，不新建文件」，核对其文件名与 `csip.outputs` 一致即可。
- **验证**：body 中合并目标文件名 == `csip.outputs` 声明名。

### 6. workshops + opportunity-monitor 保持 csip-less
- 与既往规范一致：只有 orchestrator 是 CSIP 入口工作流。不要给这 6 个硬加 `csip` 块。

### 7. KB 查询遵循 `ask` 的 merge-over-split 契约——不要 fan-out 同主题变体
- **为什么**：`mcp__knowledge_qa__ask` 的工具描述（`_ASK_DESCRIPTION`）明令「把相关子问题合并进一个 call，绝不 fan-out hypothesis × angle」——每次调用慢（1–5 分钟）且**单独计费**（实测 ~$1–5/次）。产品 / 旧版 datavibe Stage 3.5 一直 fan-out（方向 × 角度 = 9 次调用），违反这条 → 实测 ~29 分钟 / ~$17。
- **改**：每个假设方向**打包成 1 句问题**（场景/情绪/决策揉进一句）、按方向各调 1 次；只有「彼此真正不相关」的方向才分开（独立主题 ≤8 个 OK）。Step C 的去重/命中信号从「多问题命中」改成「多方向命中」。涉及 orchestrator Stage 3.5（opportunity-monitor 的监测问题句若是不同议题，属独立主题，分开调用没问题）。
- **2026-05-25 E2E 实测的两个真相**（推翻了「模型不并发」的早期误判）：
  - ① **模型确实会一条 message 发多个 tool_use**（9 个 9 秒内全发出）——并发意图没问题，串行不在模型。
  - ② **但 SDK/CLI 把同一 message 的 in-process MCP 工具调用串行执行**（`kb_peak=1`，结果隔 1.5–6 分钟一个一个回）——`config.py:_TOOL_DISPATCH_POLICY` 注释里「SDK fires them in parallel」的假设**对 in-process MCP 工具不成立**。所以 fan-out 既贵又拿不到并行收益，merge 才是对的。
- **验证**：Stage 3.5 body 中 KB 调用为「每方向 1 次打包问题」，无「方向 × 角度」式 fan-out；`grep -nE "打包问题句|merge-over-split"` 命中。

### 8. Stage 1 需求澄清必须带 `provide_info` 门（否则被自动跳过）
- **为什么**：Stage 1 是交互式逐问澄清,要停下等用户回答。但产品 / 旧版一直**没给它声明 gate** → 模型按「无 gate 形态」发 `user_action=none` → backend `_should_auto_continue`（`status=in_progress` + `gate_id=None` + `user_action=none`）判定"无需用户、自动继续" → **澄清问题被自动跳过、不等用户答就往下跑**。2026-05-25 前端实测复现。
- **改**：Stage 1 加 `gate: { id: gate_clarify, kind: provide_info }`。`provide_info` → marker `status=waiting_for_input, user_action=provide_info` → 不触发自动继续，前端停下出输入框。body 同步:Stage 1 注明「每问一个停下等答」、「全局 4 个确认/选择门」旁注 gate_clarify。
- **通则**:任何"要问用户、等回答"的 stage 都必须带 gate(confirm/choose/provide_info)；只有纯自动分析 stage(如 Stage 3/4/4.5/5)才无 gate。无 gate 的交互 stage = 被静默自动跳过。
- **验证**:`/start` 后首轮 marker 应是 `user_action=provide_info`(非 `none`);前端不再自动继续。

---

## 验收门（每次交付适配完跑）

```bash
# 1) 7 个 frontmatter 校验（orchestrator 有 csip，其余 csip-less 也合法）
.venv/bin/python -m pytest tests/unit/api/test_csip.py tests/unit/test_skill_shared_assets.py -q
# 2) 全套绿
.venv/bin/python -m pytest tests -q
```
