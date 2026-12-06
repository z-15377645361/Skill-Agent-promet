# Datavibe 交付变更日志（CHANGELOG）

记录每次产品交付：**产品改了什么** + **平台适配了什么**。最新在最上。

本目录的 skill 文件是产品**原样交付**的快照（只留当前一版；历史版本查 git）。适配后的运行版在 `project_sources/skills/workflow/`。

---

## 2026-05-25（后续优化，同次交付）

适配落地后的两项跟进，不改产品业务内容：

- **KB 查询串行 → 并发**（见 ADAPTATIONS §7）：orchestrator Stage 3.5 + opportunity-monitor 把产品的「逐问题句调用 + 累计 10 条即停」串行写法，改为「独立查询同 message 并发、并发数交平台配额」；`≤10/方向` 保留为「不过量发起」的 token 上限 + Step C 去重裁剪，只去掉串行机制。与平台 `_TOOL_DISPATCH_POLICY` 对齐。
- **目录结构**：评估过「按 csip 单独建目录」，**否决**——会拆散 datavibe 套件、且 csip-less 不等于不合规。维持按套件放 `workflow/`；csip 与否看 frontmatter（ADAPTATIONS §1/§6 已记），metadata.toml 加注释点明入口 skill。

## 2026-05-25

- **适配 commit**：`e312c5e`（`workflow/` 适配）。本目录 raw 来源：`~/Downloads/datavibe-suite`，原样落盘。
- **范围**：7 个 skill（datavibe-research-orchestrator + 5 × datavibe-workshop-* + datavibe-opportunity-monitor）。`datavibe` 单体版未在本次交付内。

### 产品业务变更（vs 上一版）
- Stage 6 改为「结论先行 / PPT 式」：专家辩论 / 跨界类比 / 多视角收进末尾「推演方法论附录」，正文只放综合后的可靠结论。
- **产物改名**：`final_report.md` / `report.html` → `insight-report.md` / `insight-report.html`（同基名双扩展、内容同源）。
- Stage 7 改为**主动**发起价值确认 + 用法引导（报告一出来就问，不沉默等待）。
- KB 查询**每方向 ≤10 条贴子即停**（初次体验省 token）。
- 新增：`source_family` 来源独立性去重、需求分级、矛盾映射、ODI 机会评分。
- 全新统一 `html-style-spec`（6 份 vendored 一致，约 35% 不同于旧 canonical）+ 自带 `orchestrator/scripts/sync-style-spec.sh`（以 orchestrator 为真源）。
- Stage 7 合并改为「原地扩展 `insight-report.*`，不新建文件」（产品自带，等价于此前平台手加的 merge-pin `e16a60a`，并随新文件名更新）。

### 平台适配（应用到 `workflow/`，见 ADAPTATIONS.md 不变量）
1. orchestrator 重建 `csip` 块（9 stage / 4 gate / outputs = `insight-report.md` + `insight-report.html`）+ `trigger`。
2. 删除 orchestrator + 5 workshop 的 persona 前缀。
3. KB 工具修正 `ys-knowledge-base:knowledge_qa` → `mcp__knowledge_qa__ask`，恢复 `database` 参数 + `list_databases`（orchestrator + opportunity-monitor）。
4. 采纳产品样式为 `_shared` canonical，重写头部指回 `_shared`，同步 6 份 vendored；删除冲突的 `orchestrator/scripts/sync-style-spec.sh`。
5. workshops + opportunity-monitor 保持 csip-less。

### 验收
SkillFrontmatter 校验 7 个全过；`test_skill_shared_assets` 绿；全套 `1075 passed`。
