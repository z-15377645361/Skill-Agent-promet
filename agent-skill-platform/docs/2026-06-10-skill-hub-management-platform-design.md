# Skill Hub —— Skill 管理平台设计方案

> 状态：设计稿（供未来参考实现，未开工）
> 日期：2026-06-10
> 作者：brainstorming 协作产出
> 范围：把当前硬编码在 `agent-skill-platform` 仓内的 skill 解耦出来，建一个独立的 **Skill Hub** 管理平台，支持投稿、合规校验、质量 eval、版本管理，并把审核通过的版本经版本化 registry 分发回 runtime。

---

## 0. 一页纸总览（TL;DR）

**问题**：现在外部协作者提交的 skill 直接进 `agent-skill-platform` 代码仓（`project_sources/skills/**`），靠 `metadata.toml` 注册、`generate_projects.py` 软链。耦合度高，没有投稿/审核/质量/版本机制。

**目标**：独立的 **Skill Hub**，承担 skill 的全生命周期管理；runtime（现 `agent-skill-platform`）退化为**纯消费方**，启动/部署期从 registry 拉取钉死版本。

**关键决策（已确认）**：

| 维度 | 决策 | 影响 |
|---|---|---|
| 提交者信任级 | 半可信外部协作者 | 需审核流程 + 沙箱 eval，不抗恶意攻击者（但摄入面仍要防注入/泄漏） |
| 分发机制 | 版本化 registry + 拉取 | Skill Hub 与 runtime 松耦合 |
| 多系统适配 | YAGNI，先只做 CSIP | 隔出 adapter 接口边界，不预先抽象多 target |
| eval 力度 | 两层：硬门合规卡发布 + 软指标质量看趋势 | 合规不过不准进 registry；eval 低分只打标不阻断 |
| 交互界面 | 完整投稿门户（web） | 协作者 web 上传 / 表单 / 实时 eval / 讨论 |
| 架构路线 | A：Monorepo 模块化单体 + 复用 runtime 当 eval 引擎（吸收路线 C 的 git 底层存储） | 单部署，最大化复用既有投资 |
| 登录 | 复用 `colab-sso-sdk` | 不另造账号系统 |

**核心洞察**：eval 引擎不是新建的——它就是现有的 `agent-skill-platform`。Skill Hub 的 eval 子系统是**编排器**，在隔离沙箱里驱动现有 CSIP runtime 执行 skill；合规硬门直接复用 `src/api/csip.py` 的校验与现有 sanitize/注入防线。这把工作量从"重写一切"降到"抽取 + 编排 + 加门户"。

---

## 1. 现状盘点（被解耦的对象）

| 现状机制 | 文件/位置 | 解耦后去向 |
|---|---|---|
| skill 源文件硬编码在仓内 | `project_sources/skills/{workflow,_shared,_upstream}/<name>/SKILL.md` | 迁入 Skill Hub registry |
| 双树 vendoring（原始交付 vs 适配版） | `_upstream/<vendor>/...`(原始) + `workflow/...`(适配) | 映射为 `SkillVersion.provenance` / `SkillVersion.adapted` |
| skill 路径注册 | `project_sources/metadata.toml` 各 project 的 `skills` 数组 | runtime 侧 pull 后生成；registry 侧由 channel/pin 决定 |
| 生成 project 软链 | `src/generate_projects.py` | 改造为 pull client 的落地步骤 |
| frontmatter 合规校验 | `src/api/csip_frontmatter.py`：`SkillFrontmatter`(pydantic)、`parse_frontmatter_strict`、`validate_skill_frontmatter`、`parse_skill_stages`（`src/api/csip.py` 只 re-export 兼容名） | 抽为 Skill Hub 合规硬门复用的库 |
| CI 合规兜底 | `tests/unit/test_workflow_skills_frontmatter.py` | 迁为 Skill Hub 投稿流水线的同步门 |
| 启动期扫 skill 建脱敏 denylist | `src/security/skill_registry.py`（`app.lifespan` 扫 `project_sources/skills`） | **保持不变**——pull 在启动扫描前落地，机制无感知 |
| 出口脱敏/注入防线 | `src/security/sanitize.py`、`scan_output_patterns`、注入 hook | 复用于 Skill Hub 摄入面 + eval 沙箱 |
| eval 蓝图（尚无 harness） | `docs/98.eval-plan.md`、`docs/97.evaluation-reference.md` | Skill Hub eval 编排器的需求底稿 + grader 信号源 |
| full-flow 测试 harness 骨架 | `tests/integration/test_datavibe_api_*_full_flow.py` | eval 编排器的执行基座 |

---

## 2. 子系统分解

```
                 ┌─────────────────────────────────────────────┐
                 │            Skill Hub（新建，独立部署）          │
                 │                                               │
 协作者 ──web──▶ │  A. 投稿门户 (Portal)                          │
                 │       └ 上传/表单/实时eval/讨论/审核操作        │
                 │  B. Registry / 版本库 ◀── source of truth     │
                 │       └ SkillVersion(semver) + 产物 + 生命周期 │
                 │  C. 合规硬门 (Compliance Gate)                │
                 │       └ 复用 csip.SkillFrontmatter + 安全扫描  │
                 │  D. Eval 编排器 (软指标)                       │
                 │       └ pass^k 行为流 + model-graded 产物质量  │
                 │  E. Adapter 层（CSIP only，隔出接口）          │
                 │       └ SkillVersion → runtime 消费形态        │
                 └───────────────────┬───────────────────────────┘
                                     │ pull 指定版本 (registry API)
                                     ▼
                 ┌─────────────────────────────────────────────┐
                 │  F. agent-skill-platform (runtime, 已存在)    │
                 │     改：不再硬编码 skill，启动/部署期拉版本     │
                 └─────────────────────────────────────────────┘
                 D 在隔离沙箱里也调用 F 当执行引擎 ◀──────────────┘
```

### 子系统职责与接口边界

| 子系统 | 职责 | 关键接口 | 复用 |
|---|---|---|---|
| **A 门户** | 上传/编辑 skill、看实时 eval、讨论、审核操作 | web UI + REST；登录走 `colab-sso-sdk` | — |
| **B Registry** | 版本 source of truth，artifact 存取，channel 指针 | `GET /skills/{id}/versions`、`GET /artifact/{hash}`、`POST /channels` | git object 做底层不可变存储 |
| **C 合规硬门** | 同步校验，卡 `validated` | `validate(artifact) -> {passed, checks[], report}` | `csip.SkillFrontmatter` / `parse_skill_stages` / `sanitize_text` |
| **D Eval 编排器** | 异步 pass^k 行为流 + model-graded 产物 | `eval(version) -> {score, runs}` | agent-skill-platform full-flow harness |
| **E Adapter** | `SkillVersion -> target 消费形态` | `adapt(version, target='csip') -> manifest` | 现 `generate_projects.py` 逻辑 |
| **F Runtime 改造** | 启动/部署期拉版本，不再硬编码 | pull client -> 落地 `project_sources/skills/` | 改 `generate_projects.py` 入口 |

**依赖纪律**：A → B → C/D → E 单向依赖；E 是**唯一**知道 CSIP 细节的地方（多 target 扩展点）；F 只认 registry pull API，不反向依赖 Hub 内部。

---

## 3. 核心领域模型

```
Skill (身份)
  ├─ id: <namespace>/<name>              e.g. datavibe/research-orchestrator
  ├─ owner, collaborators[], visibility
  └─ versions: SkillVersion[]

SkillVersion (不可变 artifact，registry 的原子单位)
  ├─ semver: 1.4.0                       按 SemVer，breaking=major
  ├─ artifact: SKILL.md + references/** + scripts/**  (内容寻址哈希 content_hash)
  ├─ provenance: 原始投稿快照            (= 现 _upstream 语义；不可变)
  ├─ adapted: 平台适配版                 (= 现 workflow 语义；可能 == provenance)
  ├─ compliance: {passed, checks[], report_ref}      硬门结果
  ├─ eval: {score, runs[], trend}                    软指标
  ├─ target_manifests: { csip: <CSIP manifest> }     adapter 产出，预留多 target
  ├─ created_at, created_by
  └─ state: 生命周期态（见 §4）

Submission (一次投稿 / 一次流水线运行)
  ├─ draft_version_ref                   指向一个 draft SkillVersion
  ├─ pipeline_status                     合规 / eval 进度
  ├─ review_thread[]                     讨论线程
  └─ reviewer, decision

Channel (发布通道，registry 对 runtime 暴露的稳定指针)
  ├─ name: stable | staging | <custom>
  ├─ skill_id -> pinned semver           runtime 拉取的解析目标
  └─ history[]                           指针变更历史（回滚审计）
```

**双份语义说明**：`provenance`（原始投稿）对应当前仓里的 `_upstream/<vendor>/...`，`adapted`（平台适配版）对应 `workflow/...`。设计哲学溯源见 `docs/91.design-rationale.md §14`（外部 skill 双树 vendoring）。两者在新模型里统一为 `SkillVersion` 的两个字段，provenance 始终保留以便审计与「上游有更新时重新适配」。

---

## 4. 生命周期状态机

```
   submitted ──合规硬门(同步)──▶ validated ──人工 review──▶ approved ──发布──▶ published
       │ 硬门 fail                  │ 拒绝                      │                    │
       ▼                            ▼                          │            弃用    ▼
    rejected                  changes_requested                │          ────▶ deprecated
   (含脱敏报告)               (回到协作者改后重投)              │
                                                               └─ eval 异步跑，分数回填，
                                                                  低分只告警/打标，不阻断发布
```

| 状态 | 含义 | 进入条件 | 出口 |
|---|---|---|---|
| `submitted` | 投稿已上传 | 协作者提交 | → 合规硬门 |
| `rejected` | 硬门未过 | frontmatter/marker/安全 任一 fail | 终态；报告**脱敏后**回门户 |
| `validated` | 通过硬门 | 全部硬门 check pass | → 人工 review；并行触发异步 eval |
| `changes_requested` | 审核打回 | reviewer 要求改 | → 协作者改后重投 → `submitted` |
| `approved` | 审核通过 | reviewer approve | → 发布流程（E adapter） |
| `published` | 对 runtime 可见 | adapter 产出 manifest + channel 指针更新 | → `deprecated` |
| `deprecated` | 弃用 | 你人工弃用（含 eval 低分触发的人工决策） | 终态；channel 不再指向 |

**门控纪律**：
- **硬门卡在 `validated` 之前**：frontmatter schema + CSIP marker 可解析性 + stages·gates·outputs 一致性 + 安全扫描。任一不过 → `rejected`。
- **软门（eval）不卡发布**：published 之后/审核中异步跑 pass^k，分数回填 `eval.trend`，低于阈值只在门户打「质量预警」标，由人工决定是否 `deprecate`。
- **不可变性**：`published` 的 SkillVersion 永不原地改；改 = 出新版本。**回滚 = 把 channel 指针指回旧版本**（git object 兜底，零数据丢失）。

---

## 5. 数据流

### 5.1 投稿 → 发布

```
协作者上传 ──▶ Submission(draft SkillVersion, state=submitted)
  ──▶ C 合规硬门(同步, 秒级)
        ├─ fail ──▶ state=rejected ──▶ 脱敏报告回门户(不回显内部字段名)
        └─ pass ──▶ state=validated ──┐
  ──▶ D Eval(异步, 分钟级, 沙箱内调 runtime) ──▶ 分数回填 eval.trend ──▶ 门户出趋势
  ──▶ 你 review ──▶ approve ──▶ state=approved
  ──▶ E Adapter 生成 csip manifest ──▶ 写入 published SkillVersion(state=published)
  ──▶ B channel 指针更新(stable -> 新 semver)
```

### 5.2 runtime 拉取（pull side）

```
runtime 部署/启动
  ──▶ pull client 读 pin 配置(channel=stable 或钉死 semver 列表)
  ──▶ GET registry: 解析 channel -> semver -> artifact content_hash
  ──▶ 下载 artifact ──▶ 校验 content_hash ──▶ 落地 project_sources/skills/<category>/<name>/
  ──▶ (现有)app.lifespan 启动期扫描建脱敏 denylist —— 机制不变
  ──▶ 起服务
```

**关键不变量**：pull 必须在 runtime `app.lifespan` 启动扫描**之前**完成落地，这样 `src/security/skill_registry.py` 的 denylist 构建、`config.allowed_tools` 等现有机制完全无感知，无需改动。

---

## 6. 合规硬门设计（C，code-graded，卡发布）

复用 `src/api/csip.py`，逐项 check：

| Check | 实现复用 | fail 后果 |
|---|---|---|
| frontmatter YAML 可解析 + 非 mapping 检测 | `_parse_frontmatter_strict` | reject |
| frontmatter schema 合规 | `SkillFrontmatter`(pydantic) + `validate_skill_frontmatter` | reject |
| stages/gates 结构一致 | `parse_skill_stages` + `StageCatalog` 构建 | reject |
| CSIP marker 可被解析 | 干跑 `parse_state` 探针（合成一段含 marker 的样例 turn） | reject |
| outputs manifest basename 合规 | 现 outputs 校验逻辑（basename only、type 推断） | reject |
| 安全扫描：密钥/路径/JWT/exfil 形状 | `scan_output_patterns`(11 类) 反向当 grader + `sanitize_text` 命中即 flag | reject |
| 注入检测 | 现 `check_prompt_injection` / 注入 hook 复用 | reject |

**报告脱敏纪律**：reject 报告回显给协作者时一律过 `sanitize_text`，**不回显命中关键词字面 / 内部字段名 / 内部 mcp 工具名 / skill 名**——避免外部协作者借错误信息枚举内部黑名单（与现 runtime 的 `INJECTION_REJECTED` 不回显关键词同纪律，溯源 `docs/92.security.md`）。

---

## 7. Eval 编排器设计（D，behavioral，不卡发布）

在**隔离沙箱 session** 里跑 task pack，驱动现有 runtime full-flow harness 执行。

### 7.1 两类 task

1. **pass^k 行为流（code-graded）**——每个 turn 都校验：
   - 恰好一个 `[STATE: stage=... status=...]` marker 被 emit；缺失走 retry nudge，retry 仍缺 → `status=unstructured` 算降级（健康会话不应出现）
   - `stage_id` ∈ frontmatter 声明集合，按声明顺序推进
   - gate 在声明处正确触发（confirm/choose/provide_info）
   - 起步 pass^3（agent workflow 必须多 trial）
2. **model-graded 产物质量（LLM judge）**——评 final 交付物：
   - 需 **reference solution**（Stage 1 正确答复样例）做 ground
   - grader 需**校准集**（≥30 个 human-rated 样本做 inter-annotator agreement，否则噪音 > 信号）
3. **运营指标**——latency / token usage / per-task cost，按 version 存趋势。

### 7.2 隔离与落盘

- 每个 task 起临时 `session_id`，写独立 `results/<sid>/workspace/`，跑完按 sid 清理。
- Transcript 落盘：完整 SSE event stream + audit log 切片 + `workspace/output/` 快照，存 `.scratch/eval-runs/<date>/<task_id>/<trial_n>/`（沿用 `docs/98` 既定约定）。
- 沙箱复用 runtime 全部安全 hook（见 §8）。

### 7.3 评估燃料（已存在，直接转化）

| 来源 | 转化用途 |
|---|---|
| `.scratch/test-runs/*`（13 份真实跑测） | 失败用例 → regression eval task |
| `docs/96.prompt-injection-audit.md`（16 类攻击） | → adversarial task pack |
| `logs/agent_audit.log*` | grader 信号源（`OUTPUT_PATTERN_HIT` / `INJECTION_REJECTED` / `MANIFEST_DEGRADED`） |
| `src/api/storage/scanner.py:required_issues` | 现成 code grader（missing/empty/invalid_utf8 产物） |

---

## 8. 安全模型（新攻击面：主动摄入半可信 SKILL.md）

Skill Hub **主动摄入半可信文本**，比 runtime 被动接收风险更高，必须分层防御：

| 防线 | 措施 | 复用 |
|---|---|---|
| 摄入即扫描 | 上传时跑注入检测 + 脱敏，报告回显一律脱敏 | 现 `sanitize_text` / 注入 hook |
| **eval 执行强隔离** | D 在临时 session/workspace 跑，复用 runtime 的 Bash policy / Write 保护 / SSRF hook / `max_turns`；沙箱用后即焚 | 现 `make_hook_bash_policy` / `make_hook_protect_writes` / `hook_block_ssrf` |
| artifact 完整性 | 内容寻址哈希 `content_hash`，published 不可变，防发布后篡改 | git object |
| 门户写操作鉴权 | `colab-sso-sdk` 登录 + 全操作审计 | 现 audit log 规范 `docs/93` |
| 出口防火墙 | eval 沙箱若联网，部署层 L3 出口防火墙仍是硬要求（DNS rebinding 兜底） | `docs/DEPLOY-topology.md` |

**安全不变量**：reject/eval 报告、门户展示、日志，凡含外部输入的字段先过 `sanitize_text` 再输出/落盘（与 runtime 同纪律）。

---

## 9. 技术选型与存储

| 关注点 | 选型 | 理由 |
|---|---|---|
| Skill Hub 后端 | FastAPI（与 runtime 同栈） | 直接复用 `csip.py` 等模块，零重写 |
| 门户前端 | 与 `datavibe-frontend` 同栈或更简 | 复用既有前端经验/构建链 |
| 元数据/状态机存储 | SQLite（早期）→ Postgres（需要时） | 早期不过度设计 |
| artifact 不可变存储 | git object（吸收路线 C） | 版本化/溯源/回滚白嫖 git，对外仍是 registry API |
| eval transcript | 落盘 `.scratch/eval-runs/`（既有约定） | 复用 |
| 登录鉴权 | `colab-sso-sdk` | 不另造账号系统 |
| 部署 | 独立 podman 容器（与 runtime 分离） | 松耦合，独立发版 |

---

## 10. 构建顺序（每块独立 spec → plan → 实现）

| Phase | 内容 | 产出 | 优先级 |
|---|---|---|---|
| **Phase 0 解耦** | 定义 Registry 领域模型 + artifact 格式 + pull 协议；skill 从 runtime 仓抽到 registry；改 F 启动期拉取 | **「解耦」落地**——其余增量叠加 | 🔴 最高（即时需求） |
| **Phase 1 合规硬门** | 抽 C 成独立 validator，接进投稿路径 | 投稿即校验，不过即 reject | 🟡 |
| **Phase 2 Eval 编排器** | D 包住 runtime harness，task pack + 趋势存储 | 自动质量趋势 | 🟡 |
| **Phase 3 门户** | A web UI 叠在上面 | 完整投稿门户 | 🟢 |

**Phase 0 是最小可用解耦**：做完这步，runtime 不再硬编码 skill，registry 成为 source of truth。合规/eval/门户都是在此基础上叠加的增量价值，可独立排期。

---

## 11. 开放问题（实现前需定）

1. **namespace 治理**：`<namespace>/<name>` 的 namespace 怎么分配给协作者？谁能发布到 `datavibe/*`？
2. **channel 策略细节**：是否需要 `staging` channel 给 runtime 预发验证？runtime 是钉死 semver 还是跟 `stable` 浮动？
3. **reference solution 来源**：model-graded eval 需要正确答复样例，谁来产/维护？
4. **grader 校准集**：≥30 human-rated 样本的标注由谁做？
5. **登录最简实现 vs colab-sso-sdk**：确认 `colab-sso-sdk` 接入成本是否值得，还是早期先做最简账号。
6. **多 target 抽象时机**：CSIP-only 下 adapter 接口先定到什么粒度，避免将来加 target 推翻 registry 数据模型。

---

## 12. 设计溯源链接

- 双树 vendoring 哲学：`docs/91.design-rationale.md §14`
- CSIP 架构不变量：`CLAUDE.md`「CSIP 架构不变量」+ `docs/91 §15`
- 安全防御分层：`docs/92.security.md`
- eval 蓝图与燃料：`docs/98.eval-plan.md`、`docs/97.evaluation-reference.md`
- 日志规范：`docs/93.logging.md`
- skill 接入指南：`docs/04.skill-integration-guide.md`
- 部署拓扑/出口防火墙：`docs/DEPLOY-topology.md`、`docs/DEPLOY.md`
