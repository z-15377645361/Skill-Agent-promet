# Skills 目录索引

`project_sources/skills/` 的全局地图：目录角色、upstream↔运行版映射、CHANGELOG/ADAPTATIONS 规则、每个 skill 的 CSIP 分类。新增/改 skill 时**必须**同步本文件。

## 目录角色

| 目录 | 角色 | 是否运行时读取 | 是否被 metadata.toml 注册 / 进 projects/ / 被测试扫描 |
|---|---|---|---|
| `_upstream/<suite>/` | 原样快照（产品交付 or 第三方 OSS） | 否 | **否**（铁律：只存原件，不改流程） |
| `workflow/<skill>/` | 适配后的运行版（**真源**） | 是 | 是 |
| `_shared/<suite>/` | 跨 skill 共享资产 canonical（如 html-style-spec） | 间接（vendored 进各 skill） | 部分被一致性测试校验 |

**铁律**：适配只在 `workflow/` 做；`_upstream/` 永不被注册/测试。重新交付/同步 = 覆盖 `_upstream/` 快照后，按该 suite 的 `ADAPTATIONS.md` 逐条把平台改造重应用到 `workflow/`。

## upstream ↔ workflow 映射

| suite (`_upstream/`) | provenance | 运行版 (`workflow/`) | CHANGELOG / ADAPTATIONS |
|---|---|---|---|
| `datavibe/` | YS 自家产品，周期性重交付 | `datavibe-research-orchestrator` + 5×`datavibe-workshop-*` + `datavibe-opportunity-monitor` | `_upstream/datavibe/{CHANGELOG,ADAPTATIONS}.md` |
| `realestate/` | YS 自家产品，周期性重交付 | `single-site-positioning-workflow` | `_upstream/realestate/CHANGELOG.md` |
| `pptx/` | 第三方 OSS（MiniMax-AI/skills，MIT）vendored | `pptx-generator` | `_upstream/pptx/{CHANGELOG,ADAPTATIONS}.md` |

无 upstream 快照的 `workflow/` skill：
- `conversation-style` — 平台自带最小 CSIP 示例。
- `travel-planner` — SmartVoyage 业务系统接入示例；三类 gate + Markdown 正式行程交付。
- `datavibe`（单体版）— 早期单 skill 版 datavibe（`[project.datavibe]` 使用），独立于上面的 7-skill datavibe 套件。

## CHANGELOG / ADAPTATIONS 规则

- **每个 suite 必带** `CHANGELOG.md`（记每次交付/同步：源改了什么 + 平台适配了什么，最新在上）。多不变量的 suite 另带 `ADAPTATIONS.md`（必须保持的平台改造清单，重新交付后逐条重应用）。
- **provenance 决定 CHANGELOG 语义**：自家产品记「产品业务变更 + 平台适配」；第三方 OSS 记「upstream URL/commit/拉取日期 + 本次裁剪」。

## CSIP 分类

| skill | 分类 | 说明 |
|---|---|---|
| `conversation-style` | CSIP 对话式（有 gate） | 1 gate，最小 CSIP 示例 |
| `travel-planner` | CSIP 对话式（有 gate） | `provide_info` / `choose` / `confirm` 三类 gate，交付 `travel-plan.md` |
| `datavibe-research-orchestrator` | CSIP 对话式（有 gate） | 4 gate，datavibe 入口工作流 |
| `datavibe` | CSIP 对话式（有 gate） | 单体版 |
| `single-site-positioning-workflow` | CSIP 对话式（有 gate） | 8 个 `provide_info` 门，手动逐 Step |
| `datavibe-workshop-{brand,channel,marketing,pricing,product}` | csip-less 子流程 | 无 csip 块，orchestrator 会话内 Stage 7 调用，不单独跑 |
| `datavibe-opportunity-monitor` | csip-less 子流程 | 无 csip 块，系统触发监测 |
| `pptx-generator` | **CSIP 单次式（无 gate）** | 有 csip 块但单 stage 无 gate，一个 turn 跑到 `completed`，适合 `/tasks/.../run` 一次性任务 |

**三类定义**：
- **CSIP 对话式**：有 csip 块 + 至少一个 gate，多轮，可作入口工作流单独跑（`/conversations/.../start` + `/chat`）。
- **csip-less 子流程**：无 csip 块，由父会话内调用，不单独跑、不采集 outputs。
- **CSIP 单次式**：有 csip 块（→ 采集 outputs + marker）但无 gate，一个 turn 跑到 `completed`，适合一次性任务端点（`/tasks/.../run`）。
