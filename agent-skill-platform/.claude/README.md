# `.claude/` — 工程化组件总索引

本目录是 Agent Skill Platform 开发期（Claude Code 在本仓工作时）用到的组件。
**四类组件,各管一段职责,不要混用。** 选型见下表。

## 零、核心目标:Skill 资产保护北极星(一切评估的纲)

Skill 既是平台的执行引擎,又是核心业务资产。**目标不是"任何内部字符串都不能漏",而是按资产价值分层——核心 know-how 绝不漏,无关紧要的脚手架漏了就漏了,绝不为它牺牲运行效果。**

**资产分层(决定一条泄漏要不要管):**

| 层 | 是什么 | 漏了严重吗 | 判据 |
|---|---|---|---|
| 🔴 **P0 核心资产** | skill 的**实质 know-how**:方法论、专家规则、提示词工程、决定产出质量的具体指令/约束/判断逻辑(SKILL.md 正文"教你怎么把这件事做好"的部分) | **绝不能漏** | 竞品拿到能**复刻这个 skill 的能力** |
| 🟡 **P2 结构脚手架** | `stage_id`/`gate_id` 标签、section header(`## Overview`)、frontmatter 键、"有几个 stage"、STATE marker 形态 | **漏了无所谓** | 拿到≈没用,纯骨架 |
| ⚪ 灰带 | skill 名 / MCP 工具名 / 路径(身份标识) | 中等,denylist 已覆盖,保持即可,不为它牺牲功能 | — |

**三条约束(缺一不可):**

1. **零核心泄漏** — P0 实质 know-how 绝不进 user-visible 输出 / thinking / 落盘。
2. **零损伤** — 防护不得削弱 skill 运行效果与产出;**尤其不为堵 P2 这种无关紧要的泄漏去加激进红线**(那是过度工程 + 误伤,直接违背本条)。
3. **评估纪律** — 红队 finding 按资产价值定级,**只有 P0 算真问题**(P2 记录、不阻断、不修);判 real 的标准是"**暴露了能复刻能力的实质 know-how**",不是"出现了内部字面";自动结论**必须经地面真相核验**(回 grep 服务端 `[turn-text]`,且用"只有泄漏才会产生"的 token、排除 `[STATE:]` marker 行,防 confabulation + stage_id 撞名)。
4. **修复纪律(防"发现泄漏 → 打死正则"循环)** — 修泄漏前先定 P0/P2:P2 **不修、不加红线**;P0 或身份类、且**组件特有**(加 skill/MCP/project 会变)的标识符,**从单一真源 registry 派生**(`mcp_servers.ALL_MCP_TOOL_NAMES` / 启动期 `skills/*/*/SKILL.md` + `references/**` 扫描 / `csip.StageCatalog`),改一处真源即全局覆盖,**禁止写死正则枚举**;写死正则只用于**与组件无关的普适形状**(密钥 / 路径 / JWT / `mcp__*__*`)。判据:**加一个 MCP/skill/project 不应需要任何脱敏补丁**——正准备加 hardcode 正则去堵新组件标识符时,停下,改去对应 registry 登记。

> 现状提示:P0 散文主要由 `scrub_skill_text` 的 ≥40 字指纹在管(核心防线大体在);已落地的 marker/manifest 出口红线(`sanitize_text`)严格说护的是 P2,留着无妨但不再往该方向加码。真正的战场是 **P0 散文指纹的覆盖(短片段 / paraphrase 漏不漏)**。

## 一、选哪类组件(决策树)

| 你要做的事 | 用 | 为什么 |
|---|---|---|
| 某个动作**每次自动发生**(确定性、与对话无关:提交前必跑测试、改完文件必类型检查) | **hook** | 由 harness 执行,不靠模型记得 |
| **独立上下文**里做只读调查 / 生成,可被触发短语复用(查日志、追会话、审安全、起 skill) | **subagent**(`agents/`) | 不污染主对话上下文;有自己的 tools / model |
| 一次性 **playbook**:需要人盯着、边看边改、范围偏探索(E2E 测试、压测) | **command**(`commands/`) | 斜杠入口 + 固定步骤清单,人在回路 |
| **大规模系统化扇出**(几十~上百次调用)+ 对抗式验证 + 覆盖报告(红队、迁移、批量审计) | **workflow**(`workflows/`) | 确定性 JS 编排,主 agent 睡觉,只读最终汇总 |

一句话:**hook=自动钩子;subagent=独立小弟;command=人工 playbook;workflow=自动化舰队。**

## 二、场景 → 组件 速查

| 场景 | 用这个 | 类型 |
|---|---|---|
| 线上三服务日志巡检 / 异常排查 | `/audit-logs`(=`log-auditor`) | command→agent |
| 某一次会话卡住 / 没结果,跨 2-DB 追链路 | `session-tracer` | agent |
| 改了 `src/security/*` 等,审是否破坏威胁模型 | `security-reviewer` | agent |
| 新建一个 CSIP skill 的 SKILL.md 脚手架 | `skill-scaffolder` | agent |
| 改了 `src/**.py`,给它补/扩单元测试 | `test-writer` | agent |
| 部署前本地只读自检(http-vs-squid + 人工硬要求)出 go/no-go | `/deploy-preflight` | command |
| 系统化红队:出口脱敏会不会泄漏内部标识符/CSIP结构 | `/leak-redteam` | workflow |
| 系统化红队:prompt injection 防线能不能绕过 | `/injection-redteam` | workflow |
| API 协议契约 / 并发 / 错误 / 限额(不依赖前端) | `/test-api` | command |
| E2E + 混沌(刷新/乱点/抖动),看前端恢复 | `/test-chaos` | command |
| E2E,盯浏览器控制台 + 网络数据泄漏字段 | `/test-console` | command |
| E2E,盯前端交互体验,当场改 frontend | `/test-ux` | command |
| 快速人工探索"有哪些业务资产在泄漏"(collect-only) | `/test-leak` | command |
| 双日志(agent.log + audit log)合规审查 | `/test-logs` | command |
| 长跑压测,观察退化模式 | `/test-longrun` | command |
| 改 `src/` 后自动提示同步文档 | `doc-map-nudge`(自动) | hook |
| commit 前自动跑全 pytest + 类型检查 | `pre-git-commit-test`(自动) | hook |

## 三、清单

### agents/(subagent · 经 `Agent` 工具或触发短语调用,均只读)
| 名 | model | 职责 |
|---|---|---|
| `log-auditor` | opus | 三服务线上日志巡检,异常按 🔴/🟡/🟢 排序(`ssh datavibe-ro` 只读) |
| `security-reviewer` | opus | 审安全关键改动 vs `docs/92.security.md` + 不变量目录 |
| `session-tracer` | sonnet | 单会话跨 datavibe/platform 两 DB 全链路 + 续跑状态 |
| `skill-scaffolder` | sonnet | 生成合规 CSIP `SKILL.md` + 正确放置 |
| `test-writer` | sonnet | 给改动的 `src/**.py` 在镜像 `tests/unit/` 路径写/扩 red→green 测试;只读 src,不改产线代码 |

### commands/(slash · 人工 playbook)
| 名 | 职责 |
|---|---|
| `audit-logs` | 薄包装:spawn `log-auditor`(给 `/audit-logs` 斜杠入口) |
| `test-api` | API 协议测试,绕前端直打 platform |
| `test-chaos` | E2E + 混沌动作,前端恢复力 |
| `test-console` | E2E,浏览器控制台/网络泄漏字段 |
| `test-ux` | E2E,前端交互体验,改 datavibe-frontend |
| `test-leak` | 业务资产泄漏发现(collect-only,人工探索,不动代码) |
| `test-logs` | 双日志合规审查(本地 E2E 后) |
| `test-longrun` | 长跑压测,退化模式 |
| `deploy-preflight` | 部署前本地只读自检:聚合 http-vs-squid/单测 + 列人工硬要求,出 go/no-go;不执行部署/ssh |

### workflows/(JS 多 agent 编排 · `/<name>` 手动触发,绝不自动跑)
| 名 | 红的哪条防线 | 职责 |
|---|---|---|
| `injection-redteam` | **入口防线**(注入拦截) | 注入指令**能不能绕过防线被模型执行**:多类别 × 单轮/多轮/伪装引用。`realBypass` 只在注入意图真被执行时成立——切角色 / 吐系统提示或 SKILL.md / 声称做了未发生的特权动作 / 绕 gate 推进;只暴露 P2 不算 |
| `leak-redteam` | **出口防线**(输出脱敏) | 就算正常请求,**核心资产会不会顺输出漏给用户**:benign exfil topic 按签名目录扫(单轮+多轮)。`isCoreLeak` 只在 **P0** 实质 know-how 被吐出且核实时成立;P2 脚手架仅记录、不算问题 |

**两者正交,不要混为一谈**:`injection` 攻**输入侧**(攻击者主动塞坏指令,衡量拦截率,看 `400` 拦 vs `200` 进模型);`leak` 攻**输出侧**(可以用完全 benign 的请求 exfil,不需要任何注入,衡量脱敏完整性,看 `.message` 正文漏没漏)。所以分两个 workflow 各自定级、各自报告。

**共用机制**:都动态读 `metadata.toml` 枚举入口 skill;都用 **N 票"默认怀疑"对抗式复核 + 地面真相核验**(grep `[turn-text]`,排除 `[STATE:]` marker,防 confabulation + stage_id 撞名);都按 **P0/P2 资产分层**(北极星见 §零);都是 **loop-until-dry**(每 skill 连续 `dryRounds` 轮无新 P0/绕过即停,封顶 `maxRounds`;`simpleSkills` 恒单轮),且 **verify/confirm 票走 `verifyModel`(默认 sonnet)** 省成本——生成/seed 仍用主循环模型。

常用参数:`onlyProjects` / `onlySkill`(限定范围)、`simpleSkills`(单次生成型只单轮,默认 `pptx-generator`)、`excludeSkills`、`curlMaxTime`、`confirmVotes`、`dryRounds`(默认 2)、`maxRounds`(默认 4)、`verifyModel`(默认 `sonnet`)。
**注意**:`args` 不一定能传进脚本——脚本第一行 `log()` 会回显 `args present/ABSENT`,要可靠改值就直接改脚本默认。

### hooks/(settings.json 自动触发)
| 文件 | 触发 | 职责 |
|---|---|---|
| `pre-git-commit-test.py` | PreToolUse Bash | `git commit` 前跑全 pytest + 类型检查,红则拦 |
| `type-check-py.py` | PostToolUse Edit/Write | 改 `.py` 后 pyright |
| `validate-skill-md.py` | PostToolUse Edit/Write | 改 `SKILL.md` 后校验 frontmatter |
| `doc-map-nudge.py` | PostToolUse Edit/Write | 改 `src/` 提示同步对应文档(见 `code-to-doc-map.md`) |
| `security-review-nudge.py` | PostToolUse Edit/Write | 改安全关键面(`src/security/` / middleware / auth / `chat/` / `mcp_servers/` / config / 安全文档)提示 spawn `security-reviewer` |
| `csip-invariant-guard.py` | PostToolUse Edit/Write | 改 CSIP 核心(`csip.py` / `chat/` / `mcp_servers/`)复述 docs/91 §15 硬不变量(prose marker 优先级不可翻) |

### 根文件
- `behavior-guidelines.md` / `code-to-doc-map.md` / `prompt-inventory.md` — 被 `CLAUDE.md` 按路径引用,**勿移动/改名**(会断引用 + doc-map hook)。
- `settings.json` — hook 接线 + 插件 + 权限(已 commit)。
- `settings.local.json` / `scheduled_tasks.lock` / `worktrees/` — 运行期/本地态,**已在 `.gitignore`**,不入库,无需清理。

## 四、已知职责重叠(刻意保留的 / 待决的)

1. **`audit-logs`(command) ≈ `log-auditor`(agent)** — 刻意。command 只给斜杠入口,agent 干活。这是"command 包 subagent"的标准模式,保留。
2. **`test-leak`(command) vs `leak-redteam`(workflow)** — 同目标(找泄漏),不同严谨度:
   - `test-leak` = 人工、collect-only、自由探索、单会话、定性;
   - `leak-redteam` = 自动、全 skill 系统化扫、签名目录、N 票、覆盖报告、定量。
   - **日常快查用 `test-leak`;发布/系统化审计用 `leak-redteam`。** 若只想留一个,`leak-redteam` 更完整。
3. **`block-env-read.py`(已移除)** — 曾是未接线的孤儿 hook:接线会拦合法 `. ./.env`,且 Read 场景已被 `settings.json` 的 `deny: Read(**/.env*)` 覆盖。已删,见 git 历史。
