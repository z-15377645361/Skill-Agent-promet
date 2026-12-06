# 旧 Session 跟随 Skill 升级 —— 设计讨论与方案权衡

> 状态：讨论稿（未开工，供未来再起类似需求时复盘，避免重复讨论）
> 日期：2026-06-19
> 作者：brainstorming 协作产出（geo-backend + agent-skill-platform 双仓视角）
> 范围：当 platform 上线新版 skill 后，已存在的 session（尤其续话 / 在途）能否、以及如何用上新 skill。本文记录链路分析、根因诊断、所有候选方案及其权衡，**不含已落地实现**。

---

## 0. 一页纸总览（TL;DR）

**问题**：改了 skill 之后，已存在的 session 续话仍然走旧 skill。诉求是 platform 上线新版后，旧 session 也能吃到新逻辑。

**现状真相**：session 用哪个 skill 版本，**没有任何版本字段决定**，而是由 platform 首轮创建时物理拷贝的 workspace 副本锁定的（详见 §2）。这个锁还不稳定——TTL janitor 清掉 workspace 后会从最新源重拷，导致同一 session 不同 turn 可能跑了不同版本且无人记录（潜在 bug）。

**根因**：把逻辑从代码搬进 SKILL.md 文本，丢掉的不是逻辑本身，而是**逻辑的结构和边界**——版本、状态、迁移、兼容判定四样东西全塌成一团文本，没有接缝可下刀（详见 §3）。

**候选方案**（健壮性互补，不是二选一）：
- 解法 1 platform 热替换 + 提示词：保进度、零对账，但只对兼容改动安全，结构改动会**静默损坏**。
- 解法 2 geo restart-with-history：干净确定，但丢进度，适合结构改动 / 已完成 session 重跑。
- 解法 3 让兼容性可判定 / 彻底分层：用 frontmatter 那条天然缝把"兼容性"从不可判定变回可判定，乃至把控制流抽回代码。

**倾向结论**：**A 打底 + 留 B 的口子**——先 pin 死版本止血、只对已完成 session 提供 restart-with-history；待"在途也必须升级"被证明是真实高频痛点，再用 frontmatter 缝上兼容判定（详见 §6）。

**未拍板的根本问题**：搬到文本本身搬错了（往 C 收），还是搬是对的、只缺版本/兼容配套（A/B）？这决定后续方向（详见 §7）。

---

## 1. 问题陈述

迭代 skill 是常态，但已经创建的 session 续话时仍走旧 skill。期望：

- platform 上线新版 skill 后，旧 session 也能用上新逻辑；
- 理想情况下用户感知不到"切换"这件事。

但"旧 session 用新 skill"不是一个布尔开关——它的可行性和代价，强依赖两个维度（见 §5）。

---

## 2. 现状链路：版本是怎么绑定的

> **结论先行：session 用哪个 skill 版本，没有任何版本字段决定，而是由 platform 首轮创建时物理拷贝的 workspace 副本锁定的，属于事实上的"run 不可变"语义。**

### 2.1 geo-backend 侧

- `sessions.skill_name` 在创建时固化，**只存名字、不存版本**（`geo-backend/src/migrations.py:65`，`skill_name TEXT NOT NULL DEFAULT 'geo'`）。
- 创建时由 `resolve_business()` 把前端 `business` 映射到 `(project_name, skill_name)`（`geo-backend/src/api/sessions.py:129`、`geo-backend/src/config.py:284-297` 的 `BUSINESS_MAP`）。
- **首轮**：`spawn_first_turn(..., skill_name=session.skill_name, ...)`，skill_name 取自已固化的 DB 行（`geo-backend/src/api/messages.py:139-145`）。
- **续话 / auto-continue / recovery**：全部只传 `run_id`，**不再带 skill**（`geo-backend/src/api/messages.py:175-179`、`geo-backend/src/streaming/producers.py:343-354`、`:674`）。
- sessions 表**无任何 version / workflow_version 字段**；`session_state_json` 只存 stage/gate/status 状态机字段（`geo-backend/src/models.py:21-30`），无 skill 版本。

### 2.2 agent-skill-platform 侧

- skill 定义在 `project_sources/skills/<category>/<name>/SKILL.md`；版本指纹是同目录的 `.content_hash`（SHA256，`src/skill_hub_pull.py:160,207-210`）。
- DB `sessions` 表只存 `skill_name`、`project_name`、`workspace_dir`，**不存版本/hash/内容快照**（`src/api/_db.py:28-45`）。
- **首轮**：`provision_workspace()` 把 `projects/<project>/` 整体拷进 `results/<session_id>/workspace/`，SKILL.md 随之物理复制（`src/api/runner/workspace.py:28-61`）；随后 `build_skill_prompt` 读取并 `register_skill_content(session_id, ...)`（`src/api/runner/batch.py:617-629`）。
- **续话（chat 分支）**：`load_catalog(skill_name, workspace)` + `read_skill_raw(skill_name, workspace)`——读的是**这份 per-session workspace 副本**（`src/api/runner/batch.py:770-773`）。
- skill 更新只发生在**启动期 + 后台轮询**的 `skill_hub_pull`（`src/api/app.py:464-470,506`），更新的是源目录，**碰不到已存在 session 的 workspace 副本**。

### 2.3 默认行为与陷阱

- **默认**：新 session 拿新 skill；旧 session 续话拿创建时那份旧 skill。
- **⚠️ 不确定性陷阱**：TTL janitor 清掉 workspace 后，`ensure_workspace()` 发现目录缺失会从最新源 re-provision（`src/api/runner/workspace.py:64-110`），于是旧 session 可能**突然跳到新 skill**；同一 session 不同 turn 因此可能跑了不同版本，且无人记录。**当前这个"版本锁"靠文件副本是否还在，不可控、不可观测——本身就是一个待修的潜在 bug。**

> 注意：在一个正在执行的 turn 内部，使用的是 workspace 物理副本（cwd 锁定，不受并发更新影响）；只有 turn 边界（chat 初始化、重启恢复、re-provision）才有机会换版本。

---

## 3. 根因诊断（讨论里最关键的一层）

把逻辑从代码搬进 SKILL.md 文本，丢掉的不是逻辑本身，而是**逻辑的结构和边界**。代码世界里支撑"安全演进"的四样东西，在纯文本 skill 里全塌成一团：

| 代码里 | 搬进 prompt 后 |
|---|---|
| 版本显式（部署 vN） | 版本糊在文本里，无显式边界 |
| 状态结构化（可序列化/反序列化） | 在途状态 = LLM context 里一坨自然语言 + 散落 CSIP marker + 已产出产物，**没有 `state` 对象可迁移** |
| 迁移显式（亲手写 N→N+1 变换） | 没有结构化状态可迁移，无从写变换 |
| 兼容性可判定（类型/schema/测试） | 判断 v2 兼不兼容 v1 = 在问自然语言，**静态判不出** |

**核心症结**：一份 prompt 同时塞了——控制流（stage 怎么走）、状态契约（gate 怎么判）、IO 契约（报告什么格式）、领域内容（怎么分析）。**没有接缝**，想"只换改进的那部分"无处下刀，只能整份替换；兼容与不兼容的改动**混在一起**，判不出来。

所以后文所有方案各有各的别扭，**不是方案没选对，而是它们都在跟"一个无缝、无结构化状态的文本 artifact"较劲**——这个较劲赢不了。能赢的前提是先给它造出缝（§4 解法 3）。

---

## 4. 候选方案

三条解法的健壮性是**互补**的，不是互斥的。

### 解法 1 — platform 热替换（含"加提示词"变体）

**做法**：续话时让 workspace 拉最新 skill。
- 朴素变体（B）：无脑拉最新文件。
- 加提示词变体：比对 workspace 副本 hash vs 源 hash，旧了就刷新文件 + 注入一段提示"skill 更新了，请改用最新定义继续，不要重做已完成的工作"。

**优点**：
- 实现轻；platform 已经在续话时 re-load catalog（`batch.py:770`），加一步 hash 比对 + 拷文件即可。
- **skill 版本本就是 platform 的域**，geo 完全不用动、不用存版本、不用对账——工程量最小。

**致命点**：它没有消除状态机迁移问题，而是把"新旧 skill 怎么调和"**外包给 LLM 在 context 里自己消化**，非确定。

| 改动类型 | 结果 |
|---|---|
| 兼容/增量（改文案、加说明、修 instruction bug，**不动 stage/gate 结构**） | ✅ 好用，提示词足够 |
| 结构性（stage 重排、gate 语义变、输出格式变） | ❌ 不可靠，且是**静默损坏**——模型可能重做/跳步/对错 gate，却没有任何失败信号，用户拿到微妙错乱的结果还以为对 |

**额外硬伤**：
1. 同一 session 版本变成**移动目标**（turn1-3 跑 v1、turn4+ 跑 v2），早期已产出的产物无法被新 skill 追溯修正，跨 turn 产物内部不一致——等于把 §2.3 的陷阱从 bug 扶正成有意行为。
2. 模型被**自己的旧输出锚定**（prior turns 就在 context 里作为"我做过的事"），一句"请改用新 skill"未必拗得过这份锚定。

### 解法 2 — geo restart-with-history

**做法**：geo 识别 skill 变化，携带历史信息重新发起一个全新 platform run；platform 看是新 session，geo 侧尽量让用户无缝。

**本质**：不是 resume，是 **restart-with-history**——不迁移状态，而是用历史 seed 一个 fresh run 从头跑。**它绕开状态机迁移，是因为根本不迁移。**

**架构上对**：正好踩中 geo `CLAUDE.md §0` 的"geo 是 system of record、platform 是 compute"——geo 手握全部 messages（真理来源），天然有资格重建一个 compute run；platform run 本就不可变、可随时丢。

**"无缝"的边界**：

| session 状态 | 重跑后观感 | 无缝？ |
|---|---|---|
| 已完成（`is_final=True`） | 用原始输入用新 skill 重跑 → 出新报告 → 替换展示，观感是"结果更新了" | ✅ 基本无缝 |
| 在途（停在某 stage/gate） | 新 run 从 Stage 1 重跑 → 用户眼看进度回退 | ❌ 必然露馅（restart 语义的固有代价，优化不掉） |

**真正的工作量不在 platform，在 geo 的对账层**：
- messages：旧 run 消息 + 新 run 消息混排会很怪，要么归档旧的、要么分版本。
- `session_resources`（报告/图）：旧报告 vs 新报告，替换还是并存（`geo-backend/src/results.py`、`session_resources` 表）。
- `platform_session_id`：换成新 run_id（geo 自己控，OK）。
- quota/credit：重跑要再扣额度，用户未必预期。

**两块前置能力**：
- platform 需暴露"当前 skill 的版本/hash"（按 geo memory `feedback_prefer_generic_platform_interface`，做成**通用**的版本查询能力，别为此场景塞 hack）。
- "携带所有历史信息"具体喂什么是保真度命门：
  - 只带原始输入重跑 → 简单，但工作流中途的 gate 会被重新问一遍。
  - 逐轮重放历史 user turns → 新 skill 的 gate 措辞/顺序可能变了，旧罐头答案对不上 → 重放断裂。**无法保证新 skill 从旧输入走到同一点。** 多半需要 platform 提供一个**通用的"导入历史上下文 / seed context"能力**（而非塞进短短的 `topic`）。当前 `start/stream` 入参仅 `skill_name, topic, project_name`（`geo-backend/src/agent/streams.py:165-167`），吃不下一坨历史 transcript。

### 解法 3 — 把缝显式化 / 彻底分层（根因的出路）

**关键观察**：SKILL.md 其实**已经有一条天然接缝**——
- **frontmatter**（stages / gates / outputs）= 结构化的**状态契约**，platform 启动即解析成 catalog（`load_catalog`），`_should_auto_continue` / gate 判定全靠这里的 `stage_id` / `gate_id`。
- **正文散文** = 每个 stage 的**内容**（怎么分析、什么口吻、领域知识）。

冲突恰恰发生在**控制流的"决策"漏进了散文**（结构在 frontmatter，但"这一步做完没、该不该进下一 gate"靠 LLM 读 prose 自己 emit marker）。

**3a：把兼容性重定义为对这条缝的结构化 diff**
- 只动正文 prose、frontmatter 的 stage 图 / gate id / IO 契约没变 → **兼容**，可就地热替换（此时解法 1 是安全的）。
- 动了 frontmatter 结构 → **破坏性**，必须 restart / 迁移。
- **价值不在让迁移变免费**（迁移该难还是难），而在把 §3 那个"兼容性混在一起、判不出"的不可判定问题，**变回可判定**——"该走热替换还是 restart"不再靠人肉拍脑袋 / 人肉打 `breaking` 标记。

**3b：彻底分层（更重的一刀）**
- "现在在哪个 stage、进下一步需满足什么、gate 收哪些字段" = **控制流**，确定性的、该 versionable/testable，本该是代码或结构化 schema。
- "怎么做定位分析、什么算好定位" = **领域推理**，模糊的、表达力要强，该留 prompt。
- 把骨架抽进版本化结构层、每个 stage 的 prompt 只当叶子内容：兼容性 = 结构层 diff（可判定）；叶子随便迭代、就地换；破坏性改动 = 结构层 migration，又能像 DB migration 一样**显式写变换**。
- **代价**：把 skill 往回拉到代码，牺牲"纯文本随便改"的灵活度，工程量大；workflow 还在迭代期，过早固化骨架反而绑手脚。

---

## 5. 两个判断维度（任何方案的适用全看这两点）

1. **session 状态**：已完成 vs 在途。已完成风险低（无在途 state 要迁移）；在途风险高（注定无法对用户真无缝）。
2. **改动性质**：兼容/增量（改文案、加说明，不动结构）vs 结构性（重排 stage、改 gate 语义、改输出格式）。**这单一事实决定热替换够不够。**

三条解法的适配关系：

| 方案 | 保进度 | 确定性 | geo 对账成本 | 适合 |
|---|---|---|---|---|
| 解法 1 热替换+提示 | ✅ | ❌（结构改动静默损坏） | 零 | 兼容改动 / 在途 |
| 解法 2 restart-with-history | ❌（丢进度） | ✅ | 高 | 结构改动 / 已完成重跑 |
| 解法 3 让兼容可判定 | — | — | — | 决定"该走 1 还是 2"，不靠人肉 |

---

## 6. 决策岔路与倾向

**A. 接受"不迁移在途"，把简单做到底。**
- session 创建时 **pin 死 skill 版本**（顺手治掉 §2.3 的不确定性陷阱），在途的用旧版跑完。
- 只对**已完成** session 提供 restart-with-history。
- 理由：一次 workflow run 在途也就分钟到小时级，部署正好砸中途中的窗口又小又罕见，为它建迁移机器很可能是过度设计。**最简单、语义诚实**，契合 geo `CLAUDE.md` 的 simplicity first。

**B. 投资"让兼容性可判定"。**
- 以 frontmatter 结构契约为唯一兼容判定面：结构没变 = 热替换，结构变 = restart/迁移。中等工程量，换来自动分流、不靠人肉标记。

**C. 走彻底分层。**
- 控制流回代码、prompt 只剩叶子。最干净可控，但等于重构 skill 形态，最重。

**倾向：A 打底 + 留 B 的口子。**
先 pin 版本止血 + 对已完成 session 给 restart——这一步无论如何都对、且**立刻消除现状的不确定性**；等"在途也必须升级"被证明是真实高频痛点，再用 frontmatter 那条缝上 B。C 留到 workflow 结构稳定、不再频繁改结构后再算账（现在还在迭代期）。

---

## 7. 未拍板的根本问题

"skill 本质是把逻辑从代码搬到文本"——再起这个需求时，先回答：

> 这个搬迁**本身就搬错了**（倾向往 C 收），还是**搬是对的、只是缺了版本/兼容这套配套**（倾向 A/B）？

这个判断决定整体方向，应在动手前定下。

---

## 8. 关联文件锚点速查

**geo-backend**
- 版本字段缺位：`src/migrations.py:65`、`src/models.py:21-30`
- 创建/首轮：`src/api/sessions.py:129`、`src/api/messages.py:139-145`
- 续话/auto-continue/recovery 不带 skill：`src/api/messages.py:175-179`、`src/streaming/producers.py:343-354,674`
- platform 调用 URL：`src/agent/streams.py:165-167`
- 产物落地：`src/results.py`、`session_resources` 表
- 业务映射：`src/config.py:284-297`（`BUSINESS_MAP`）

**agent-skill-platform**
- skill 文件 + 版本指纹：`project_sources/skills/<category>/<name>/SKILL.md`、同目录 `.content_hash`
- hub 拉取：`src/skill_hub_pull.py:126-204`
- 首轮加载/注册：`src/api/runner/batch.py:617-629`
- 续话加载（读 workspace 副本）：`src/api/runner/batch.py:770-773`
- workspace 拷贝/重建：`src/api/runner/workspace.py:28-61,64-110`
- DB 无版本字段：`src/api/_db.py:28-45`
- 启动注册 + 后台轮询：`src/api/app.py:464-470,506`
- frontmatter→catalog 解析：`src/api/csip_frontmatter.py`（`SkillFrontmatter`、`parse_skill_stages`；`src/api/csip.py` 保留兼容 re-export）

**相关已有文档**
- `docs/2026-06-10-skill-hub-management-platform-design.md`（skill 全生命周期 / 版本化 registry 设计；本文的版本管理诉求长期应收敛到那里）
- `docs/03.skill-execution-protocol.md`、`docs/02.csip-protocol.md`（stage/gate/CSIP marker 契约）
- `docs/ARCHITECTURE.md`
