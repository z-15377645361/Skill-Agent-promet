# Agent Skill Platform 模块地图（分析，非改造）

> 基线：分支 `feature/skill-hub-phase0`（含本次 Skill Hub 落地），`src/` 共 **117 个 .py / 24,907 行**。
> 运行面：runtime `:8000`（17 条路径）、Skill Hub `:8100`（11 条路径），两者独立进程。
> 本文所有结论均来自读代码 + 运行中服务的 `/openapi.json`，未修改任何文件。

---

## 1. 一句话

这是一个 **"把 SKILL.md 当可执行单元"的 FastAPI 运行时**：HTTP 收到 `project × skill`，为会话复制一份工作区，拼出 `ClaudeAgentOptions`（模型 / 上游 / MCP / 安全 hook / 系统 prompt），spawn Claude Code CLI 子进程跑一轮，再把模型输出的 `[STATE: ...]` marker、产物文件、token 用量翻译成 API 响应或 SSE 事件。

Skill Hub 是它的**供给侧**：独立服务，存 skill 的不可变版本，按 channel 分发，runtime 启动/轮询时拉取并注册。

---

## 2. 顶层目录

| 目录 | 是什么 | 归哪一侧 |
|---|---|---|
| `src/api/` | HTTP 层 + 编排 + 会话 + 产物（约 9,000 行） | runtime 主体 |
| `src/security/` | 工具调用防线、审计、脱敏（约 4,700 行） | 横切，注入 SDK hook |
| `src/mcp_servers/` | 8 个 in-process MCP server（搜索/高德/知识库/图表/PPT/HTML/CSIP state） | runtime 工具面 |
| `src/gateway/` | 把同一批 MCP server 用 streamable-http 重新托管到 `/mcp` | runtime 出口 |
| `src/hub/` | Skill Hub 服务（registry/硬门/分发） | 独立服务 |
| `src/config.py`、`config_prompt.py` | `ClaudeAgentOptions` 与系统 prompt 的唯一装配点 | runtime |
| `src/generate_projects.py`、`skill_hub_pull.py`、`hub_bindings.py` | skill 落地与注册 | runtime 供给侧 |
| `project_sources/` | skill 真源 + `metadata.toml`（项目定义） | 人工维护 |
| `projects/` | 由 metadata 生成的 `<project>/.claude/`（本机无软链权限→复制） | 生成物，gitignore |
| `results/` | 每会话 workspace、产物、日志快照 | 运行期，gitignore |
| `logs/` | `agent.log`（应用）、`agent_audit.log`（审计）、`injection_review.log` | 运行期 |
| `var/hub/` | Hub 的 SQLite + 内容寻址 artifact | 运行期 |
| `packages/skill-report-validators/` | uv workspace 成员，供 figures/pptx MCP server 校验报告 | 库 |
| `deploy/`、`docs/`、`tests/`、`scripts/` | 部署、文档、测试、工具脚本 | — |

---

## 3. 分层与逐模块职责

### 3.1 入口层

| 模块 | 行 | 职责 |
|---|---|---|
| `api/main.py` | 32 | uvicorn 壳；`/docs` 可用；`UVICORN_RELOAD` |
| `api/app.py` | 684 | app 工厂：middleware 装配、lifespan（DB init → 孤儿 turn 对账 → Hub pull → 生成 projects → 自动续跑 → 注册脱敏词表 → 周期任务）、`/mcp` 挂载、生产配置自检 |
| `api/middleware.py` | 235 | RequestID / BodySizeLimit(1 MiB) / GlobalConcurrency(32) + 指标中间件 |
| `api/auth.py` | 166 | ASGI Bearer 门禁，`API_AUTH_TOKEN(S_FILE)` 未设则跳过并 WARNING |
| `token_config.py` | 91 | 单 token 或多客户端 TOML 注册表（token → caller 名） |

**中间件真实执行顺序**（`add_middleware` 是逆序，见 `app.py:600-633`）：
`HTTPMetrics → RequestID → BodySizeLimit → GlobalConcurrency → CORS(可选) → GZip → 路由`；`BearerTokenMiddleware` 在 ASGI 最外层，`/health` 永远 bypass。

### 3.2 路由层（runtime）

| 模块 | 端点 | 职责 |
|---|---|---|
| `routes/skills.py` | `/projects/{p}/tasks/{s}/run`、`/conversations/{s}/start`、两类 `/execute`、`/conversations/{s}/meta` | 同步/异步启动；校验项目、skill 是否声明、topic 上限 |
| `routes/sessions.py` | `GET/DELETE /sessions`、`GET /sessions/{id}`、`/chat`、`/continue`、`/interrupt` | 会话生命周期与多轮 |
| `routes/streams.py` | `/conversations/{s}/start/stream`、`/sessions/{id}/chat/stream`、`/thinking/stream` | SSE 三种入口 |
| `routes/resources.py` | `/sessions/{id}/resources`、`/resources/{id}` | 产物列表与下载（会话内隔离） |
| `routes/health.py` | `/health`、`/health/llm` | 存活 + 出网探针（不带鉴权头，401 属正常） |
| `routes/_responses.py` | — | 统一错误体与 dict→Pydantic 转换 |

### 3.3 编排层 `api/runner/`（约 4,100 行）

| 模块 | 行 | 职责 |
|---|---|---|
| `runner/__init__.py` | 582 | 门面：`run_skill`/`chat`/`start_async`/`continue_async`/`interrupt_turn`/`resume_orphaned_turns`；丢给异步任务的错误分类 |
| `runner/batch.py` | 624 | 非流式一轮：`run_skill` 新建会话、`chat` 续话、`_run_turn` 排空 SDK 输出、CSIP 一次纠正重试 |
| `runner/stream.py` | 541 | 两个 SSE producer（新建会话 / 续话）+ 心跳 + 无订阅者看门狗 |
| `runner/stream_drive.py` | 515 | 取 SDK client（池命中/新建）、孤儿 `sdk_session_id` 自愈、drain 一轮 |
| `runner/stream_lifecycle.py` | 319 | heartbeat 发射器、订阅者全断后 grace 期 interrupt |
| `runner/stream_publish.py` | 274 | 终端帧：warnings / summary / error / 中途产物 |
| `runner/stream_events.py`（在 chat/） | 647 | 单轮 SDK 流 → SSE 事件 |
| `runner/stream_classify.py` | 61 | marker → `workflow_complete`/`awaiting_gate`/`invalid_marker` 等终态分类 |
| `runner/stream_output_gate.py` / `stream_outputs_retry.py` / `stream_turn_fold.py` | 87/154/42 | 产物门禁降级、流式补产物重试、turn_end 折叠 |
| `runner/output_contract.py` / `outputs_retry.py` / `outputs_probe.py` / `content_validators.py` | 208/155/105/79 | 声明产物（`csip.outputs`）的必须存在/非空/编码校验与重试策略 |
| `runner/pool.py` | 212 | 同 session 复用 CLI 子进程；TTL 300s、每 60s 清空闲、LRU 驱逐、in-use 保护 |
| `runner/workspace.py` | 114 | `results/<sid>/workspace` 复制 `projects/<p>`（解引用软链；`copytree` 避免 BSD/GNU cp 语义差异） |
| `runner/attachments.py` | 91 | 调用方附件落地 workspace 并在 prompt 里列名 |

### 3.4 对话原语 `api/chat/`（约 2,900 行）

| 模块 | 行 | 职责 |
|---|---|---|
| `chat/turn.py` | 667 | 非流式消费一段 SDK 输出：累计文本→sanitize、采集 ToolUse、提取 `ResultMessage`、解析 marker、无 marker 时 retry nudge |
| `chat/stream_events.py` | 647 | 流式版同一职责，额外产出 `tool_progress`/`partial_text` 事件 |
| `chat/marker.py` | 319 | CSIP marker 语法（正文 `[STATE: ...]` 为主通道，`mcp__platform__report_state` 仅审计兜底） |
| `chat/state_resolution.py` | 88 | 两条通道合并成 `session_state` |
| `chat/channel.py` | 127 | 内存 pub/sub：producer 单写、SSE 多订阅者、断线重连重放 backlog |
| `chat/sse.py` / `sse_protocol.py` | 17/37 | SSE 编码与事件名唯一来源 |
| `chat/summary.py` | 165 | `done=true` 后的干净总结生成（另计 token） |
| `chat/tool_progress.py` / `heartbeat_labels.py` | 109/68 | 长工具进度白名单、心跳文案池 |
| `chat/marker_retry.py` / `sdk_decode.py` / `_usage.py` / `context_usage.py` | 43/79/84/53 | 重试策略、SDK block 读取、token 记账、上下文占用探针 |

### 3.5 CSIP 契约层

| 模块 | 行 | 职责 |
|---|---|---|
| `api/csip_frontmatter.py` | 343 | frontmatter schema（`SkillFrontmatter`/`CSIPSection`/`StageDecl`/`OutputSpec`）、严格解析、StageCatalog；**Hub 硬门复用的就是它** |
| `api/csip.py` | 353 | 读 SKILL.md → 拼 CSIP prompt（stage 清单、marker 速查、产物清单） |
| `api/csip_prompt.py` | 184 | prompt 片段渲染 |

### 3.6 状态与产物

| 模块 | 行 | 职责 |
|---|---|---|
| `api/sessions.py` | 509 | 会话统一门面：内存态 + SQLite 落库、TTL、异步任务状态 |
| `api/session_store.py` | 308 | 持久化 SQL 细节（session 行、`sdk_session_id` 映射、turn 生命周期） |
| `api/_db.py` | 162 | SQLite 连接/DDL/WAL，被 sessions 与 storage 共用（同一 `_sessions.db`） |
| `api/inflight.py` | 331 | 同会话单 turn：同 prompt 重试→attach，不同 prompt→**409** |
| `api/storage/registry.py` | 576 | 产物注册：`resource_id = sha256(sid:filename)[:16]`，磁盘路径必须落在 `results/`，DB 丢失时 fs 回退 |
| `api/storage/scanner.py` | 385 | 扫 `workspace/output/`：`collect_declared_outputs`（驱动重试）与 `scan_output_files`（驱动可见列表）两条路径 |
| `api/storage/cleanup.py` / `media.py` | 137/28 | 过期 results 清理、扩展名→MIME |

### 3.7 SDK 装配与安全

| 模块 | 行 | 职责 |
|---|---|---|
| `config.py` | 699 | `ClaudeAgentOptions` 唯一构造点：模型/上游 profile、MCP 挂载、hook 注册、预算、超时、`strict_mcp_config` |
| `config_prompt.py` | 128 | 系统 prompt 锚点：不可信数据、工具调度策略、产物修复 |
| `api/sdk_options.py` / `sdk_stderr.py` | 42/66 | options 工厂薄封装、子进程 stderr 捕获 |
| `security/guard.py` | 769 | 阻断类 hook：Bash 策略、写保护、敏感文件、SSRF、注入检测、工具响应扫描 |
| `security/bash_policy.py` | 827 | `bashlex` 解析 → 可执行白名单 → 重定向/写路径必须落在 workspace |
| `security/ssrf_guard.py` / `prompt_injection_policy.py` / `injection_classifier.py` | 130/135/330 | SSRF、注入策略与小模型分类器 |
| `security/audit.py` | 294 | 独立 sink：`logs/agent_audit.log`，PostToolUse/Stop 钩子 |
| `security/sanitize.py` / `streaming_sanitizer.py` | 420/48 | 出口脱敏（路径/token/JWT/内部工具名）+ 流式滑窗版 |
| `security/skill_registry.py` / `canary.py` / `grounding.py` / `execution_pattern.py` / `upstream_errors.py` / `constants.py` / `hook_registry.py` / `_hook_wrappers.py` | 316/79/59/137/206/552/79/106 | skill 内容登记（脱敏词表）、金丝雀泄漏检测、产物声明与真实文件对账、阶段执行观测、上游错误分类、敏感常量、hook 形状校验、fail-closed/soft 装饰器 |

### 3.8 MCP 与 gateway

| 模块 | 行 | 工具名 |
|---|---|---|
| `mcp_servers/online_search.py` | 460 | `mcp__online__search`（DashScope 代理，配置后禁用原生 WebSearch/WebFetch） |
| `mcp_servers/knowledge_qa.py` | 266 | `mcp__knowledge_qa__*`（YS 知识库，metadata opt-in） |
| `mcp_servers/amap.py` | 850 | `mcp__amap__*`（通勤圈路径规划，key 不进 skill 沙箱） |
| `mcp_servers/figures.py` | 408 | `mcp__figures__validate_figures`（图表 spec SSR 校验） |
| `mcp_servers/pptx.py` | 97 | `mcp__pptx__validate_deck`（越界/重叠/占位符） |
| `mcp_servers/html_check.py` | 109 | `mcp__html__check`（报告整页装配静态检查） |
| `mcp_servers/csip_state.py` | 277 | `mcp__platform__report_state`（marker 辅助通道，无条件挂载） |
| `mcp_servers/descriptors.py` / `_tool_result.py` | 118/37 | 工具元数据唯一来源、统一返回壳 |
| `gateway/app.py` + `gateway/auth.py` | 123/105 | 把同一批 server 托管到 `/mcp`（`/<name>` 前缀），独立 gateway token；无独立进程 |

### 3.9 观测

| 模块 | 行 | 职责 |
|---|---|---|
| `_logging.py` | 424 | 结构化日志 + `[sid= req=]` 上下文 + 大小轮转 |
| `_metrics.py` / `_load_metrics.py` | 122/414 | Prometheus 出口与进程内负载快照（池、412/429、stream 数） |
| `_request_usage.py` / `_request_timing.py` | 254/179 | 单请求 token 记账、阶段耗时汇总 |

### 3.10 Skill 供给与 Hub

| 模块 | 行 | 职责 |
|---|---|---|
| `generate_projects.py` | 254 | `metadata.toml` + 绑定 → `projects/<name>/.claude/{CLAUDE.md,skills/*}`（无软链权限→复制） |
| `skill_hub_pull.py` | 322 | 拉取客户端：resolve → 下载 → hash 校验 → 原子解包 → `.content_hash`；覆盖守卫；写绑定清单 |
| `hub_bindings.py` | 57 | 绑定清单唯一读取方（生成项目 + HTTP 白名单） |
| `hub/` | 约 1,600 | Hub 服务：`artifacts`（确定性打包/内容寻址）、`gate`（硬门）、`store`/`db`（SQLite）、`routes/*`（上传/频道/resolve/下载）、`auth`（读写 token 分离）、`config`、`policy`、`schemas`、`app`、`main` |

---

## 4. 模块之间的关系

### 4.1 依赖方向（AST 实测，包级）

```
                     ┌───────────── src/api/main.py ─────────────┐
                     ▼                                          │
                 api/app.py ──┬── api/auth ──► security           │
                              ├── api/middleware                    │
                              ├── api/routes ──► api/runner ──► api/chat ──► config
                              │        │              │             │
                              │        │              ├── api/storage
                              │        │              └── mcp_servers
                              │        └── api/sessions ──► api/session_store ──► _db
                              └── gateway/app ──► mcp_servers/descriptors
config ──► security (hooks) + mcp_servers (servers) + api/sdk_stderr + hub_bindings
security ──► paths / security.*   （不反向 import api）
mcp_servers/figures ─╌╌► api.runner.outputs_probe（函数内延迟 import，避免环）
hub/gate ──► api.csip_frontmatter + security.sanitize（只读复用）
hub/*     ──► 不 import runtime 其它模块
```

三条硬规则（代码里成立）：

1. **单向**：`routes → runner → chat → (config/SDK)`，下层不 import 上层。
2. **security 是被注入的横切面**，不在调用链上：由 `config.py` 以 hook 形式挂到 SDK 的 `PreToolUse/PostToolUse/UserPromptSubmit/Stop`，`hook_registry.py` 在启动时校验"必备 hook 一个不少"。
3. **Hub 与 runtime 只共享纯模块**（`csip_frontmatter`、`sanitize`），HTTP 契约只有 `resolve` + `artifacts`；`hub_bindings` 是两者唯一的文件级交界面。

### 4.2 谁拥有什么状态

| 状态 | 位置 | 谁写 |
|---|---|---|
| 会话元数据 / turn 状态 / `sdk_session_id` | SQLite `_sessions.db` | `sessions`/`session_store` |
| 产物索引（resource_id → path） | 同一 SQLite 文件 | `storage/registry` |
| 每会话工作区 / 产物 / workspace | `results/<sid>/` | `runner/workspace`、skill 自身 |
| 运行中 turn 表、SDK 子进程池 | 进程内存 | `inflight`、`runner/pool` |
| skill 内容 / 项目定义 | `project_sources/` | 人或 Hub pull |
| skill 版本 / channel 指针 | `var/hub/hub.db` + `var/hub/artifacts` | Hub |

> 进程内状态（池、inflight、SSE channel）是单 worker 假设的一部分，`app.py` 在多 worker 时会直接报错提示改用粘性会话。

---

## 5. 功能上怎么体现（链）

### A. 同步跑一次 skill `POST /projects/{p}/tasks/{s}/run`
`routes/skills.py` → 校验项目/skill/topic → `runner.run_skill` → `workspace.provision_workspace`（复制项目）→ `pool.get_or_create` → `config.build_options`（模型、上游、MCP、hooks、系统 prompt）→ `csip.build_skill_prompt`（读 SKILL.md）→ `chat.turn.collect_turn`（drain SDK，sanitize，marker）→ 缺产物则 `outputs_retry` 一次 → `storage.scanner/registry` → JSON（message/state/resources）。

### B. 长任务异步 `/execute` + 轮询
立即返回 `session_id` → `TurnStatus.QUEUED→RUNNING→DONE/ERROR` 落 SQLite；重启后 `reconcile_orphaned_turns` 把有 `sdk_session_id` 的标可恢复、其余置终态，`resume_orphaned_turns` 用 resume nudge 续跑。**这是"服务重启不丢长任务"的实现位置。**

### C. SSE 流式 `/start/stream`、`/sessions/{id}/chat/stream`
`runner._stream_producer` → `chat.channel`（单 producer 多订阅者，断线重连重放）→ `chat.stream_events` 产出 `tool_progress/partial_text/state/done`；`stream_lifecycle` 每 N 秒心跳、订阅者全断后 grace 期中断；`stream_publish` 发终端 warnings/summary。`/thinking/stream` 是并行的思考侧车。

### D. 多轮续话 `/sessions/{id}/chat`、`/continue`
`inflight.acquire`：同 prompt 的重试 attach 到同一 task；不同 prompt 且正忙 → **409**。`pool` 命中同一 CLI 子进程，上下文天然延续；进程不在则用 `sdk_session_id` resume。

### E. 产物
skill 把文件写进 `workspace/output/` → `scanner` 按 `csip.outputs` 分类（declared=final，其余=intermediate）→ `registry` 复制进 `results/<sid>/results/` 并登记 → `/sessions/{id}/resources` 列表、`/resources/{rid}` 下载。

### F. Skill 分发（Hub）
`:8100` 上传 tar.gz → `hub/gate` 校验（结构、frontmatter、CSIP、名字一致）→ `hub/artifacts` 确定性重打包 + 内容寻址 → `PUT /channels/stable/entries/...` 指针 + `projects` 绑定 → runtime 启动/每 300s `pull` → `hub_bindings.json` → `generate_projects` 生成项目 skill → `config.project_declares_skill` 放行 HTTP。

### G. MCP 工具面
`config.build_options` 按项目 `mcp_servers` opt-in 挂 in-process server（skill 里就是 `mcp__online__search` 这类工具）；同一批对象再由 `gateway/app.py` 托管到 `/mcp/<server>`，供外部 agent 用 gateway token 直接调用。

---

## 6. 三个最容易误解的边界

1. **dev-time 的 Claude ≠ runtime 的 Claude**：开发用的 Claude Code 登录与本进程凭证无关；`setting_sources=["project"]` 使 CLI 不读 `~/.claude/settings.json`，凭证必须进根 `.env`。
2. **`/api/v1` 与 `/mcp` 是两套鉴权**：前者 `API_AUTH_TOKEN`，后者 `GATEWAY_AUTH_TOKEN`；`/mcp` 挂载绕过 API token 门禁。
3. **`metadata.toml` 与 `hub_bindings.json` 是并集**：前者人工真源，后者 Hub 分发；路由白名单两处都看，否则"拉下来调不到"。

---

## 7. 建议阅读顺序

1. `api/app.py`（middleware 顺序 + lifespan 六步）
2. `api/routes/skills.py` → `api/runner/__init__.py` → `runner/batch.py`
3. `config.py`（options 装配）→ `security/hook_registry.py`（防线清单）
4. `chat/turn.py` + `chat/marker.py`（CSIP 状态机落地）
5. `runner/stream.py` + `chat/channel.py`（流式与断线语义）
6. `storage/scanner.py` + `registry.py`（产物）
7. `hub/*`（供给侧，独立读）
