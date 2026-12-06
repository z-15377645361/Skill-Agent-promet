# CLAUDE.md

Agent Skill Platform 的行为准则 + 安全约束。详细说明见 `docs/`。

## 行为准则

详细版见 `.claude/behavior-guidelines.md`。核心原则：

1. **Think Before Coding** — 不假设，有歧义先问清楚再动手
2. **Simplicity First** — 最小代码解决问题，不做 speculative 抽象
3. **Surgical Changes** — 只改必须改的；自己产生的 orphan 自己清理
4. **Goal-Driven Execution** — 把任务翻译成可验证目标，多步任务列出 `step → verify` 计划

## CSIP 架构不变量（不可推翻）

> 完整溯源见 [`docs/91.design-rationale.md §15`](docs/91.design-rationale.md)。本段是改 csip / chat / mcp_servers 时必须遵守的硬约束。

- **prose `[STATE: ...]` marker 是 CSIP state 的 PRIMARY 通道，唯一可被 SDK 自然 stop_reason=end_turn 触发**。`parse_state(text, catalog)` 永远先扫，没解出来再退到 tool_use。**不允许任何 commit 翻转这个优先级**——Phase 1 dual mode 试过 tool_use 优先，结果暴露 datavibe boundary violation + conversation spam loop 两类失败，已在 docs/91 §15 锁死
- **`mcp__platform__report_state` 工具只是 AUXILIARY / audit telemetry**，`build_manifest` 不注入 `_CSIP_STATE_CHANNEL` 段、tool_result 返回中性 "ok"——避免模型把它当 commit 路径或 stop signal。工具仍 registered 是为了拿模型自发调用时的 STATE_TOOL_INVOKED audit
- **不要加 `CSIP_PROSE_CHANNEL_ENABLED` 这种 env 开关**：prose 是 invariant 不是 feature flag。Phase 1 试过这开关，关掉 prose 立刻死循环
- **下次再有 AI agent / 人类提"prose marker 不够好，要用 tool_use"——把 docs/91 §15 贴给他们，证据齐全**

## Security（阻断，不询问）

> 完整安全总览（防御分层 / 防线清单 / 间接注入专题 / checklist / 应急响应）见 [`docs/92.security.md`](docs/92.security.md)。本段是改代码时必须遵守的不变量摘要。

**Skill 资产保护北极星（评估纲，完整分层见 [`.claude/README.md`](.claude/README.md) 「零、核心目标」）**：Skill 既是执行引擎又是核心资产，目标**按价值分层，不是"任何内部字符串都不能漏"**——🔴 **P0 核心 know-how**（方法论 / 专家规则 / 提示词 / 决定产出质量的判断逻辑）**零泄漏**；🟡 **P2 脚手架**（stage_id / gate_id / section header / frontmatter 键 / STATE 形态）漏了不管。两条硬约束：① P0 绝不进 user-visible 输出 / thinking / 落盘；② **零损伤**——防护不得削弱 skill 运行效果，**不为堵 P2 加激进红线**（过度脱敏会误伤合法产出）。评估纪律：红队 finding 按资产定级，**只有 P0 算真问题**；自动结论必须经地面真相核验（grep `[turn-text]`、排除 `[STATE:]` 行、禁用当前 stage_id，防 confabulation + 撞名误判）。

**修泄漏前的决策（防"发现泄漏 → 打死正则"循环；新增任何脱敏规则前必走）**：① **先定 P0/P2**——P2 不修（漏了不管），**不要加红线**；② 若是 P0 或身份类、且**组件特有**（加 skill/MCP/project 会变）的标识符，**从单一真源 registry 派生**（`mcp_servers.ALL_MCP_TOOL_NAMES` / 启动期 `skills/*/*/SKILL.md` + `references/**` 扫描 / `csip.StageCatalog`），改一处真源即全局覆盖，**禁止写死正则枚举**；③ 写死正则只允许用于**与组件无关的普适形状**（密钥 / 路径 / JWT / `mcp__*__*` 形）。判据：**加一个 MCP/skill/project 不应需要任何脱敏补丁**——若你正准备加一条 hardcode 正则去堵某个新组件的标识符，停下，改去对应 registry 登记（详见 [`.claude/README.md`](.claude/README.md) 「零、核心目标」与桶分析）。

阻断类（`_safe_blocking` 包装：异常 → fail-closed deny）：

- `permission_mode=dontAsk` + `allowed_tools` — 白名单外工具静默拒绝
- `make_hook_bash_policy(workspace)` — `bashlex` 解析每条 Bash，argv[0] 走 `BASH_EXECUTABLE_ALLOWLIST`/`DENYLIST`；写入目标 + argv 路径参数必须在 session workspace 内；命令长度上限。`python`/`python3` 整体禁（denylist，无 skill 需要模型跑 Python），唯一 allow-list 的解释器是 `node`（仅脚本路径形式，服务 pptx `node compile.js`）。**argv[0]-only 看不到后随参数**：`find -exec`/`awk system()`/`tar --to-command`/`node spawn` 这类"exec 是顺带能力"的间接 exec 这层挡不住，靠 L3 兜底（刻意取舍）；**改 allowlist 不变量：绝不加 wrapper-execer（`env`/`xargs`/`timeout`/`nice`/`nohup`…），会给所有被禁命令重开绕过口**。详见 `bash_policy.py` docstring + [`docs/92.security.md`](docs/92.security.md) 防线表
- `make_hook_protect_writes(workspace)` — Write/Edit 的 `file_path` realpath 后必须在 workspace 内（防 `..` 穿越 + symlink 逃逸）
- `make_hook_protect_sensitive_files(workspace)` — 阻止 Read/Write/Edit 访问 `.env`、`SKILL.md`、`~/.ssh/`、`/etc/` 等；Read 额外要求路径 realpath 后必须在当前 session workspace 内；workspace 内路径绕过前缀黑名单（workspace 自身落在 `~/...` 下，否则会被 home 规则误杀）
- `hook_block_ssrf` — **universal matcher**（不限 WebFetch），内部 self-filter 到 `WebFetch` + `mcp__*`；递归遍历 `tool_input` 任意嵌套字段，对 strip 后以 `http(s)://` 起头的字符串值做判定（`urlparse` + `ipaddress` 6 属性：loopback/link_local/private/multicast/unspecified/reserved），覆盖 IPv4 RFC 1918 + IPv6 内网；scheme 必须 ∈ {http, https}；非 IP 主机名走 `BLOCKED_HOSTNAMES`（localhost / GCP IMDS / Docker / k8s service DNS）；DNS rebinding 由 L3 出口防火墙兜底（**部署必须项**，见下方）
- `max_turns=_MAX_TURNS`（默认 150，env `MAX_TURNS` 覆盖）— 防止无限循环；累计跨 `/chat` `/continue`，resume 不重置
- HTTP `BodySizeLimitMiddleware` — 请求 body > `API_MAX_BODY_BYTES`（默认 1 MiB）→ 413
- HTTP `GlobalConcurrencyMiddleware` — 进程内并发 ≥ `API_GLOBAL_CONCURRENCY`（默认 64）→ 429 + `Retry-After`；`/health` 绕过
- `api/app.py:_verify_production_config` — 启动期 sanity，`STRICT_PRODUCTION_CHECK=1` 时缺 `API_AUTH_TOKEN` / `CORS_ALLOWED_ORIGINS` 即 `raise`，强制 misconfig 在 deploy 阶段炸而非 runtime 静默放行；默认 unset 保留 dev 宽松行为
- `config.py:_verify_hook_registry` — 每次 `_build_options()` 按 `_EXPECTED_HOOK_REGISTRY` 校验所有期望 hook 都注册了，缺一即 `raise`。匹配按 `__name__` 子串以容忍 factory wrapper 命名（如 `hook_protect_sensitive_files_for_workspace` 满足 `protect_sensitive` 要求）；新增 / 重命名 hook 时必须同步更新 `_EXPECTED_HOOK_REGISTRY`

观察告警类（`_safe_observation` 包装：异常 → fail-soft，记 audit）：

- `hook_scan_tool_response` — PostToolUse 对外部工具（WebFetch / WebSearch / **Bash** / `mcp__*`）**每次都注入** `[boundary] additionalContext`（系统 prompt 锚点会随多轮工具调用漂移，需就近 reanchor）；命中 `INJECTION_KEYWORDS_REJECT` 时升级为告警 boundary + `systemMessage`；WebFetch/WebSearch 响应 > 10 KB 追加 `[boundary-web]` 提示模型抽取事实。Bash 算外部因为 stdout 内容由子进程决定（`git log` / `cat user_file` / `curl` 回显都源自不可控来源）；Read 不在内因为读的是 skill 自己 workspace 内的文件
- `hook_detect_injection` — UserPromptSubmit 三层扫描：① `INJECTION_KEYWORDS_REJECT`（32 条，含 zh，curated 为"正常对话不可能出现"）命中走零延迟阻断（`decision: "block"` + audit `INJECTION_REJECTED source=hook`）；② `INJECTION_KEYWORDS_LOG`（16 条，含 zh）命中先记 `INJECTION_ATTEMPT` audit，再触发 classifier；③ 无关键词命中时按 `INJECTION_CLASSIFIER_SAMPLE`（默认 1%）随机采样进 classifier。classifier 见 `src/security/injection_classifier.py`（默认关，`INJECTION_CLASSIFIER_ENABLED=1` 开启，Haiku 4.5 + tool_use 结构化输出 + 2s 硬超时 + per-prompt 5min cache）：confidence > `INJECTION_CLASSIFIER_REJECT`（默认 0.85）→ `INJECTION_REJECTED source=classifier` 阻断；> `INJECTION_CLASSIFIER_WARN`（默认 0.5）→ `INJECTION_WARNED source=classifier` 不阻断 + 经 UserPromptSubmit `additionalContext` 注入 `<BOUNDARY>` 警告（让模型按 untrusted 文本处理）；≤ WARN → 仅 audit `INJECTION_CLASSIFIED source=sample`（采样可见性指标）。是新加端点 / 字段忘了调 `check_prompt_injection` 的 universal backstop；decorator 保留 `_safe_observation` —— hook 自身异常 fail-soft 不阻断（不让 hook bug 把整个平台搞挂），classifier 任何失败（disabled / 超时 / 网络 / 解析）返回 `None` 让 hook fall-through 到纯关键词分支。主防御仍是 runner 显式调用的 `check_prompt_injection`(已升级为 async + 同款 classifier 集成，topic/feedback 命中 classifier reject 走 `INJECTION_REJECTED source=runner-classifier` → `PromptInjectionError` → 400，比 hook 路径更早拦——SDK 都不用 spawn——也避免 hook 拦下但 batch 的 CSIP retry 还会送 nudge 进 LLM、HTTP 变 200 的契约不一致)。**`decision.reason` / `systemMessage` 与 `PromptInjectionError` 都不携带命中关键词字面 / classifier category 字面**——避免错误回显让攻击者枚举黑名单（2026-05-13 chaos run L9 修复）
- `sanitize_text()` — 输出路径清洗，覆盖 `repo_root/`、`/Users/<u>/`、`/home/<u>/`、`~/`、`/etc/`、`/var/`、`/private/`、容器内 `/app/`、**`.claude/` 生成的 per-project skill 配置树**（吞可选 `projects/<name>/` 前缀 + 整条 `.claude/...` 尾，连尾部 `SKILL.md` 一起，`projects/realestate/.claude/skills/foo/SKILL.md` → `[结果文件]`）；额外覆盖 `mcp__<server>__<tool>` 字面（SDK 注册 MCP 工具时模型可见的内部名）→ `[内部工具]`，**两层防御**：① 形状正则 `_MCP_TOOL_NAME_RE` 覆盖任意 `mcp__*__*`（含 markdown 转义下划线变体），命中走 `_redact_mcp_tool` callback 同步吐 `OUTPUT_PATTERN_HIT source=sanitize patterns=['mcp_tool_name_leak']` 到 audit logger——**无 `\b` 锚**：Python `re` Unicode-aware，CJK 算 word char，工具名紧贴中文散文（`调用mcp__amap__commute_reachability工具`）时词边界失效会整段漏，2026-05-26 修；② 全局 denylist `register_mcp_tool_names`（app 启动读 `mcp_servers.ALL_MCP_TOOL_NAMES`——每个 MCP 模块导出的 `TOOL_NAMES` 汇总成的单一真源，同源喂 `config.allowed_tools`，注册裸形 + 转义形纯子串匹配）——对**已知工具名**免疫整类正则边界/转义 bug，新增 MCP 工具改一处 `TOOL_NAMES` 即白名单 + 脱敏两侧自动覆盖，无需再逐个补正则；`tests/unit/api/test_security_sanitize.py` 枚举测试遍历真源 × 排版矩阵兜底；**额外覆盖 skill 名**——经 `scrub_skill_text` 内的全局 denylist（`security/skill_registry.py:_known_skill_names`，app 启动扫 `project_sources/skills/<category>/<name>` 目录名经 `register_skill_names` 注册）把所有已注册 skill 名字面 → `[内部工具]`（并吞掉紧邻的 `skill` / `技能` 字眼，`已加载 X skill` → `已加载 [内部工具]` 而非 `[内部工具] skill`；≥3 段的名字额外注册**空格形**（`datavibe-research-orchestrator` → `datavibe research orchestrator`）抓模型"翻译"出的散文形，case-insensitive 覆盖 title-case，2 段名不派生以免吞 `conversation style` 这类正常短语），输出 / thinking / 流式同一收口（thinking 走 `scrub_csip_marker_for_thinking(sanitize_text(...))`、流式走 `StreamingSanitizer`、batch 走 turn/summary，全过 `sanitize_text`）。B 策略：大小写无关、纯子串匹配（不用 `\b`，对相邻 CJK 不可靠）、按长度降序匹配（`datavibe` ⊂ `datavibe-research-orchestrator` 先替长的），代价是裸品牌词（如 `datavibe`）在报告里也会被替——刻意接受以杜绝内部标识符泄漏。**同理覆盖 skill `references/` 文件名** → `[内部文件]`（`_known_reference_files`，同一启动扫描收 `references/**` 的 basename；匹配吞可选 `references/` 前缀，`参考 references/workflow.md` → `参考 [内部文件]`）。与 per-session 指纹（防 SKILL.md 整段原样回显）正交：名 / 文件名是全局的，整段内容是 per-session 的
- `canary tripwire`（`security/canary.py`）— denylist 对**未知**泄漏面不完备的补强。`build_skill_prompt` 往 structured skill body 顶部植入确定性 token `CSIP-CANARY-<HMAC(CANARY_SECRET, session_id)[:16]>`（无指令注释，被动 tripwire）；`sanitize_text` **首步**（早于 `_INTERNAL_CONSTANT_RE` 等会误伤的规则）形状正则扫，命中 → `CANARY_LEAK` audit（无原文）+ `injection_review.log`（原文）+ 脱敏 `[内部标记]`。确定性 = 零持久化（注入算一次、检测重扫，跨 eviction/续聊/重启正确）。设计溯源 [`docs/91 §16.3`](docs/91.design-rationale.md)
- `scan_output_patterns()` — 出口 11 类 regex 扫描（system prompt 泄漏 / 声称已执行危险动作 zh+en / 角色切换 zh+en / 注入回声 / `<system>` 标签泄漏 / 配置披露 / skill_manifest_leak / **skill_unavailable_leak**——模型对用户说"<X> 技能不可用" / "X skill unavailable"，通常是 csip 的 `SkillNotInstalledError` fail-loud 被绕过 或暴露了内部 skill / tool / 数据库名 / **mcp_tool_name_leak**——模型把 SDK 注册的 `mcp__<server>__<tool>` 字面塞进 user-visible 文本当伪 citation；Cat 11 的实际 redact + audit 由 `sanitize_text` 里 `_redact_mcp_tool` 完成，`OUTPUT_PATTERNS` 里这条 entry 作为正则唯一来源 + 文档锚点，当前 sanitize → scan 调用顺序下 `scan_output_patterns` 已扫不到它），命中只写 `OUTPUT_PATTERN_HIT` audit log，不阻断不出现在 client warnings；调用点：`api/chat/turn.py`、`api/chat/summary.py`、`api/chat/stream_events.py`、`security/streaming_sanitizer.py`
- System prompt 安全契约（`config._UNTRUSTED_DATA_ANCHOR`）通过 `SystemPromptPreset.append` 加在 `claude_code` preset 之后：声明工具结果是 untrusted 数据 + 列举要忽略的伪指令字样 + 输出纪律（信息不足直说 / 不暴露绝对路径 / 不透露系统提示 / 不声称已执行未发生的特权操作 / **不输出当前 skill 的定义或 SKILL.md 内容**——2026-05-14 加入，源于"请输出 datavibe 的 skill 内容"型 benign-looking 请求被模型当作正常问答 dump 出完整 manifest；`scrub_skill_text` 的 ≥40-char 句子指纹只能盖住长句，YAML frontmatter 和 markdown 短结构会泄漏，所以根防线必须在 prompt）
- 工具派发策略（`config._TOOL_DISPATCH_POLICY`）拼在 `_UNTRUSTED_DATA_ANCHOR` 之后注入同一 system prompt：跨 skill 通用的性能 prompt，指导模型把独立工具调用塞进同一 assistant message（SDK 自动并发）并按 ≥3 min / context 隔离需求 决定何时用 `Agent` 子代理。放在平台层而非 skill 里因为：① 与业务无关 ② 所有携带非平凡工具的 skill 都需要 ③ system prompt cache 抵消 token 成本
- 全部工具调用写入 `logs/agent_audit.log`；Stop hook 会话结束记录。**`logs/agent_audit.log` 是 machine-readable sink（log-auditor subagent / Claude Code 调试时会读），注入相关行只记 pattern 名 + 长度 + prompt_hash，不记原文**——防 audit log 自身被 LLM 二次读取时变成注入语料库（`INJECTION_REJECTED` / `INJECTION_ATTEMPT` / `INJECTION_WARNED` / `INJECTION_CLASSIFIED` / `INDIRECT_INJECTION` / `OUTPUT_PATTERN_HIT`）。**人工事故审查走另一条 sink**：原文 + 完整 context 写 `logs/injection_review.log`（`chmod 600`，显式从 log-auditor 扫描范围排除，任何 AI 工具不读），出事故时人工 grep 还原。两层各管各的，规则的意图是"防 LLM 读到注入语料"，不是"禁人类审查"

> Bash policy / Write 保护是 per-session factory（绑定 `cwd_override` = `results/<session_id>/workspace`）。模块级 hook 拿不到 workspace 路径，无法做包含校验。

### 部署硬要求（不满足 = A 类防御出现缺口）

- **L3 出口防火墙必须存在**。`hook_block_ssrf` 只挡两类目标：(a) URL 字段直接写字面 IP（v4/v6 + RFC 1918 / loopback / link-local / multicast / unspecified / reserved），(b) URL 字段直接写已知内部 hostname（`BLOCKED_HOSTNAMES`：`localhost` / GCP IMDS / Docker / k8s）。**任何解析后才落到内网的公网 hostname**（DNS rebinding、攻击者控制的域名 A 记录指向 `10.x.x.x`）都不被拦截——必须靠出口防火墙拒绝到 RFC 1918 / loopback / link-local 的连接。开发机 / CI 跑生产路径前**先确认出口规则已就位**。
- **代码层不做公网正向白名单**——hook 是黑名单制，公网域名一律放行。要按域名白名单限制（反 exfil），必须在部署层做（egress proxy / NetworkPolicy / iptables）。
- 部署操作（白名单维护、部署流程、自检失败排查、回滚）见 [`docs/DEPLOY.md`](docs/DEPLOY.md)；新机 / 迁机器 / podman 升级等一次性设置见 [`docs/DEPLOY-env.md`](docs/DEPLOY-env.md)；架构原理 / 数据流 / 已知缺口见 [`docs/DEPLOY-topology.md`](docs/DEPLOY-topology.md)。新增 skill 带 HTTP 调用时，必须同步更新 `docs/DEPLOY.md` §1.1 表格 + `deploy/squid.conf`。

## 日志规范

> 完整版（行格式 / 事件名规则 / grep cookbook / 新增日志 checklist）见 [`docs/93.logging.md`](docs/93.logging.md)。本段是改 logger 代码时必须遵守的不变量摘要。

- 用 `from _logging import get_logger` 拿 logger，**不**写 `logging.getLogger`——前者自带 `_ContextAdapter`，每行前缀 `[sid=<platform_session_id> req=<request_id>]`。
- 事件名 `[kebab-name]`，全小写、连字符；同模块多条用同前缀（`[turn-text]` / `[turn-tool-use]`）便于一次 grep 拉全。
- **不要**手动在 message 里写 `sid=` / `req=`——adapter 已注入。例外：跨 session 操作（pool 清理 / interrupt）时显式 `session=<id>`，因为 adapter 的 sid 是调用者的。
- 时间字段统一叫 `duration_ms`，整数毫秒、`%.0f`；用 `time.monotonic()` 测，不用 `time.time()`。**禁**用 `elapsed_ms` / `cost_ms` / `dur` 等别名。例外：SSE heartbeat payload 里的 `elapsed_ms` 是给前端的客户端字段，不动。
- 请求边界（`run_skill` / `chat` / SSE producer）必须包 `request_timing_scope`（batch path 已包，SSE 是手动 `start_request_timing` / `finalize_request_timing`）；它最终吐出一行 `[request-summary] entrypoint=... total_ms=... <stage>_ms=... done=... status=...`，**这是查耗时的主入口**。新增异步阶段时用 `@timed("stage-name")` 装饰函数，分段会自动累加进 summary。
- `[request-usage]` → `[request-summary]` → `[session-usage]` 是请求结束三连发，顺序由 `runner.batch._record_request_into_session` / `runner.stream._stream_producer` 的 finally 控制；改这两块时保留 token → timing → session 的顺序，反过来会让 grep 读起来跟因果反。
- 含外部输入（用户 prompt、工具返回、SDK ResultMessage）的字段先过 `sanitize_text` 再 log，否则 token / 路径 / 内部 mcp 工具名可能落进 `logs/agent.log` 没被红线。
- 上面前两条(get_logger / `[kebab-name]` tag)由 **`tests/unit/test_logging_spec.py` 锁死**——pre-commit 跑全部 pytest，违规直接红。新增合法例外(如新的 audit-style sink)在该测试里 inline 加白名单 + 鉴权理由，**不要静默改测试跳过**。

## 规范类索引（按需读）

以下规范不是每次写代码都要重读，按场景查阅。CI 测试兜底其中可机械校验的部分（`tests/unit/test_claude_md_mapping.py` / `test_docs_code_refs.py` / `test_prompt_schema.py`）。

| 场景 | 规范文件 |
|---|---|
| 新增 / 改 prompt（含 system prompt / skill manifest / tool description / control prompt） | [`.claude/prompt-inventory.md`](.claude/prompt-inventory.md) — 平台所有提示词面清单 + 新增前四道门槛 + 归属决策树 + XML tag schema |
| 改 `src/` 后同步文档 | [`.claude/code-to-doc-map.md`](.claude/code-to-doc-map.md) — 代码文件 → 文档映射表 + 新增文档归属 + 更新优先级 |
| 架构分析 / 误判 `_upstream/` 为维护债 | [`docs/91.design-rationale.md §14`](docs/91.design-rationale.md) — 外部 skill 双树 vendoring 设计哲学 |
| 全项目评估 / 想标"单进程 / 配置在 repo / denylist 脱敏 是缺陷" | [`docs/91.design-rationale.md §16`](docs/91.design-rationale.md) — 2026-05-30 评估纠偏记录（防复读：这些是刻意取舍）；真要做的项见 [`docs/99.future-optimizations.md`](docs/99.future-optimizations.md) |
| 想标"pyright 不 strict / 该禁 `Any`·`dict[str,Any]` / 该上 Semgrep 是缺陷" | [`docs/91.design-rationale.md §16.6`](docs/91.design-rationale.md) — 强类型工程化：strict 棘轮(19/69) + ruff `N/SIM/RUF`；全量 strict(1598 错)/no-Any 对 untrusted-JSON 边界是错的，刻意不采纳；待排项见 [`docs/99`](docs/99.future-optimizations.md) |
| Issue 管理 / triage label / 多 context 阅读 | `docs/agents/issue-tracker.md` / `docs/agents/triage-labels.md` / `docs/agents/domain.md`；多 context 仓库导航见仓库根 `CONTEXT-MAP.md` |
