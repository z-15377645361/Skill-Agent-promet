# 架构总览

整体架构 + 核心实现的导航图。**协议、API 字段、设计决策、部署、安全、日志的细节不在本文档复述**——直接看引用的源文件 / 既有文档。

定位 / 不做什么 见 @docs/01.index.md。

---

## 1. 分层

```
┌───────────────────────────────────────────────────────────────────────────┐
│  HTTP 边界                                                                  │
│   BearerToken (ASGI)  →  RequestID  →  BodySizeLimit  →  GlobalConcurrency │
│   →  CORS  →  GZip                                                          │
│   @src/api/auth.py  @src/api/middleware.py                                  │
├───────────────────────────────────────────────────────────────────────────┤
│  路由层（领域分包）                                                          │
│   health / skills / sessions / resources / streams                          │
│   @src/api/routes/                                                          │
├───────────────────────────────────────────────────────────────────────────┤
│  编排层 — Runner                                                             │
│   ├─ batch     : run_skill / chat / 单 turn 执行                          │
│   ├─ outputs   : declared outputs gate / retry / block escalation         │
│   ├─ stream    : SSE producer + heartbeat + no-subscriber watchdog         │
│   ├─ pool      : ClaudeSDKClient 缓存（TTL 5min，60s 扫除空闲）            │
│   └─ workspace : 每会话 results/<sid>/workspace 软链/复制 skill 目录       │
│   @src/api/runner/                                                          │
├───────────────────────────────────────────────────────────────────────────┤
│  对话原语 — Chat                                                            │
│   channel / turn (batch) / sse / stream_events / tool_progress / marker /  │
│   summary / heartbeat_labels                                                │
│   @src/api/chat/                                                            │
├───────────────────────────────────────────────────────────────────────────┤
│  Claude Agent SDK 子进程（Node.js claude-code CLI）                         │
│   读 .claude/skills/<skill>/SKILL.md，执行 LLM，吐 AssistantMessage /      │
│   ResultMessage / RateLimitEvent 等                                         │
│   配置见 @src/config.py（ClaudeAgentOptions 工厂） + @src/api/sdk_options.py │
├───────────────────────────────────────────────────────────────────────────┤
│  Workspace（每会话隔离的文件系统）                                            │
│   results/<run_id>/workspace/                                               │
│     ├─ .claude/skills/<skill>/SKILL.md   （软链到 project_sources/）        │
│     ├─ output/<declared-outputs>          （SKILL 必产文件）                │
│     └─ <work-files>                       （SKILL 中间产物）                │
│   @src/api/runner/workspace.py                                              │
└───────────────────────────────────────────────────────────────────────────┘
```

中间件运行顺序 + 安装顺序的关系见 @src/api/app.py:226 注释（FastAPI 是逆序 wrap，**改动这块务必读注释**）。

---

## 1.5 开发时 vs 运行时（两个 Claude，别混）

平台有两处"用到 Claude"，是**完全独立**的两件事——凭证、模型、用途都不同。恰好开发工具和运行引擎都姓 Claude，最容易混：

| | 开发时（dev-time） | 运行时（runtime） |
|---|---|---|
| 谁在用 | 开发者用 **Claude Code（CLI）** 写代码 / 跑测试 / 调试本平台 | 平台**本身是 Claude Agent SDK 应用**，收到请求后 spawn `ClaudeSDKClient` 执行 skill（见 §1 分层的 SDK 子进程层） |
| 凭证来源 | Claude Code 自己的登录（开发者账号 / CLI auth），**与平台进程无关** | 平台进程的环境变量 `ANTHROPIC_AUTH_TOKEN` + `ANTHROPIC_BASE_URL`（+ `ANTHROPIC_MODEL`），@src/config.py 解析 |
| 在不在运行链路 | **不在**——只是开发工具恰好也是 Claude | **在**——没这套凭证 skill 跑不起来 |

> "我本机 Claude Code 登录了" **不等于** "平台能调模型"——平台要它自己的 `ANTHROPIC_AUTH_TOKEN`。

### 两个都叫 `*_AUTH_TOKEN` 的变量，方向相反，最易混

| 变量 | 方向 | 作用 | 本地开发 | 生产 |
|---|---|---|---|---|
| `API_AUTH_TOKEN` | **客户端 → 平台** | 平台自己 HTTP API 的 Bearer 门禁（datavibe-backend 等客户端持它访问平台）。@src/api/auth.py，非空才装配中间件 | **不设**（端点开放，省本地鉴权摩擦；`/health` 永远 bypass） | 必设 + `STRICT_PRODUCTION_CHECK=1` 让缺失即启动报错 |
| `ANTHROPIC_AUTH_TOKEN` | **平台 → 上游 Claude** | Agent SDK 调模型的凭证 | 必设（否则 skill 跑不起来） | 必设 |

本地起平台 auth-off：`API_AUTH_TOKEN= uv run uvicorn src.api.main:app ...`——`load_dotenv(override=False)`（@src/api/app.py:32）让命令行显式空值压过 `.env`。本地启动流程见 @datavibe-backend/docs/debug.md。

---

## 2. 核心模块

### API / HTTP 入口

| 模块 | 文件 | 职责 |
|------|------|------|
| App 工厂 | @src/api/app.py | lifespan（DB init / `generate_projects` diff-sync / SKILL frontmatter 校验 / 周期 cleanup + pool evict）+ middleware 装配 |
| Uvicorn 入口 | @src/api/main.py | `uv run src/api/main.py` 启动壳 |
| Bearer auth | @src/api/auth.py | ASGI 边界鉴权（`API_AUTH_TOKEN` 未设时跳过 + WARNING） |
| 通用 middleware | @src/api/middleware.py | RequestID / BodySizeLimit (1 MiB) / GlobalConcurrency (32) |
| Pydantic 模型 | @src/api/models.py | 请求 / 响应模型；改字段同步 @docs/06.api-integration-guide.md |
| 路由集合 | @src/api/routes/ | 按领域分包；新增端点先看 `routes/__init__.py` |

### 编排 / 执行

| 模块 | 文件 | 职责 |
|------|------|------|
| Runner 门面 | @src/api/runner/__init__.py | re-export `run_skill` / `chat` / `interrupt_turn` / async wrappers |
| 批式执行 | @src/api/runner/batch.py | `run_skill` / `chat` / `_run_turn`：drain 一个 SDK turn → 返回 `_TurnFrame` |
| Outputs retry | @src/api/runner/outputs_retry.py | batch 路径 manifest declared outputs 的一次 corrective nudge |
| SSE 流式 | @src/api/runner/stream.py | facade：`_stream_producer`（续话）/ `_run_skill_stream_producer`（新建 session）两条 producer 主流程；helper 拆为五个兄弟模块（见下）|
| ↳ 终态分类 | @src/api/runner/stream_classify.py | `classify_terminal_reason`：marker → `workflow_complete` / `awaiting_gate` / `awaiting_user` / `auto_continuing` / `invalid_marker` / `ambiguous` |
| ↳ 后台 lifecycle | @src/api/runner/stream_lifecycle.py | `_heartbeat_emitter`（idle quiet-window 心跳）+ `_no_subscriber_watchdog`（全断 grace 后 interrupt） |
| ↳ 终态 publish | @src/api/runner/stream_publish.py | `_publish_done_trailers` / `_publish_resources_mid_turn` / `_publish_terminal_error`：warnings + summary + error 三类终端帧 |
| ↳ 客户端 + drive | @src/api/runner/stream_drive.py | `_acquire_stream_client`（pool hit/miss）+ `_is_orphan_resume_error`（orphan sdk_session_id 自愈）+ `_drive_stream_turn`（drain SDK turn + CSIP 一次 retry） |
| ↳ 流式 outputs retry | @src/api/runner/stream_outputs_retry.py | stream 路径 terminal output miss 的一次 corrective nudge、state republish、block escalation |
| ↳ 流式 turn fold | @src/api/runner/stream_turn_fold.py | 从 `turn_end` event 折叠 done/duration/cost/sdk_session_id；隐藏 event-shape 细节 |
| ↳ 流式 output gate | @src/api/runner/stream_output_gate.py | 在 state event 发布前套用 per-gate / terminal required-output demotion |
| Output contract | @src/api/runner/output_contract.py | required outputs 的 prompt、timeout、block escalation、state demotion 公共策略 |
| Client Pool | @src/api/runner/pool.py | 同 `session_id` 命中复用子进程；`_in_use` 避免长 turn 被扫除 |
| Workspace | @src/api/runner/workspace.py | 软链 + 副本策略，受 hook 校验保护 |
| In-flight 注册表 | @src/api/inflight.py | per-session 单 turn 并发控制（attach / 409） |
| Session 持久化 | @src/api/sessions.py + @src/api/_db.py | SQLite（WAL）；TTL + async_status |
| Resource 注册 | @src/api/storage/registry.py | `sha256(session_id:filename)[:16]` → 磁盘路径；DB 缺失走 fs fallback |
| Resource 清理 | @src/api/storage/cleanup.py | 周期 evict 过期 results |

### CSIP + Chat

| 模块 | 文件 | 职责 |
|------|------|------|
| CSIP frontmatter | @src/api/csip_frontmatter.py | SKILL.md frontmatter schema / stage-output normalization / StageCatalog 构建 |
| CSIP prompt/load | @src/api/csip.py | SKILL.md 读取、strict frontmatter gate、prompt manifest 注入 |
| Marker 解析 | @src/api/chat/marker.py | prose `[STATE: ...]` 主通道解析 + `mcp__platform__report_state` fallback/audit 解析 |
| Marker retry policy | @src/api/chat/marker_retry.py | TD-006 marker 缺失 retry 文案 + timeout policy；batch + stream 共用 |
| SDK block helpers | @src/api/chat/sdk_decode.py | SDK message/content block 的属性提取 helper；batch + stream 共用 |
| Turn collect | @src/api/chat/turn.py | 非流式收集；prose-first state resolve；TD-006 marker 缺失 retry nudge |
| Context usage probe | @src/api/chat/context_usage.py | batch turn 结束后的 SDK context usage 观测；timeout / env 开关 / 百分比格式化集中在一个 module |
| SSE 事件流 | @src/api/chat/stream_events.py | 单 pass SDK stream → SSE events；prose-first state resolve；stream retry 由 `stream_drive.py` 编排 |
| 总结生成 | @src/api/chat/summary.py | 工作流终止时跑 `_SUMMARY_PROMPT` 收尾 |
| Tool progress | @src/api/chat/tool_progress.py | server tool / MCP tool 调用进度广播 |

CSIP 规范本身见 @docs/02.csip-protocol.md，运行时映射见 @docs/05.api-runtime-protocol.md。

### 横切层

| 模块 | 文件 | 职责 |
|------|------|------|
| 配置工厂 | @src/config.py | `ClaudeAgentOptions` 拼装；模型解析；MCP 挂载；hook registry 校验 |
| 系统 prompt anchors | @src/config_prompt.py | `_UNTRUSTED_DATA_ANCHOR` / `_TOOL_DISPATCH_POLICY` / artifact repair / execution environment 拼装 |
| 路径常量 | @src/paths.py | `REPO_ROOT` 单一来源 |
| 路径黑名单 | @src/security/constants.py | 配合 security 用 |
| 安全 hook | @src/security/guard.py | 阻断/观察类 hook 集合（SSRF / Bash / Write / 敏感文件 / 注入检测 / 工具响应扫描） |
| Bash 策略 | @src/security/bash_policy.py | `bashlex` 解析 + 白/黑名单 + workspace 包含校验 |
| Prompt injection policy | @src/security/prompt_injection_policy.py | hook 输入中的 prompt-injection 风险判定与 audit payload 生成 |
| 输出清洗 | @src/security/sanitize.py + @src/security/streaming_sanitizer.py | 路径 / 内部 tool 名 红线化；流式版本带状态机 |
| 输出模式扫描 | @src/security/grounding.py | 11 类 `OUTPUT_PATTERN_HIT` 正则（audit-only） |
| Skill 注册 | @src/security/skill_registry.py | 跟踪每会话挂载的 skill 内容，供 sanitize / scan 引用 |
| Audit logger | @src/security/audit.py | 独立 sink → `logs/agent_audit.log`，不污染应用日志 |
| 结构化日志 | @src/_logging.py | `get_logger()` + `[sid=... req=...]` 上下文注入；`@timed` 阶段计时 |
| 请求计时 | @src/_request_timing.py | `request_timing_scope` → `[request-summary]` 汇总 |
| 请求用量 | @src/_request_usage.py | `[request-usage]` token / cost |

安全分层 / 防线总览见 @docs/92.security.md；日志格式 + grep cookbook 见 @docs/93.logging.md。

### MCP servers（in-process）

| 模块 | 文件 | 用途 |
|------|------|------|
| Online search | @src/mcp_servers/online_search.py | 配置 `DASHSCOPE_API_KEY` 时禁用原生 WebSearch/WebFetch，挂载阿里云百炼代理（工具名 `mcp__online__search`） |
| Knowledge QA | @src/mcp_servers/knowledge_qa.py | YS 基础知识库 MCP；项目通过 `metadata.toml` 的 `mcp_servers` opt-in |
| Amap | @src/mcp_servers/amap.py | 高德 Web Service 代理（通勤路径规划 / 逆地理，工具名 `mcp__amap__*`）；`AMAP_WEBSERVICE_KEY` + `metadata.toml` opt-in 双重门控；key 永不进 skill 沙箱（realestate Step 1 在用） |
| CSIP state | @src/mcp_servers/csip_state.py | `mcp__platform__report_state` 辅助通道（AUXILIARY / audit-only，**非主通道**，见 @docs/91.design-rationale.md §15）；不受 env / opt-in 门控，每个 CSIP skill 都需要，`config._build_options` 无条件挂载 |
| MCP descriptors | @src/mcp_servers/descriptors.py | Gateway / redaction / author-facing catalog 的 tool metadata 单一来源 |

挂载 / 注册流程见 @docs/03.skill-execution-protocol.md §8.1。

---

## 3. 关键数据流

### 3.1 一次 `/tasks/{skill}/run`（同步批式）

```
POST /api/v1/projects/<proj>/tasks/<skill>/run
   │
   ▼ routes/skills.py
runner.run_skill(session_id, skill_name, topic, project_name)
   │ ├─ provision_workspace()           （软链 SKILL.md → workspace）
   │ ├─ pool.get_cached() or 新建 client（ClaudeAgentOptions 拼装 + system prompt）
   │ ├─ csip.build_manifest()           （注入 marker quick reference）
   │ └─ chat.turn.collect_turn(client)
   │      ├─ SDK receive_response() 异步迭代
   │      ├─ AssistantMessage.TextBlock 累积 + sanitize_text
   │      ├─ ToolUseBlock → audit + hook 链（block_ssrf / bash_policy / protect_writes ...）
   │      ├─ ResultMessage → 提取 sdk_session_id / duration_ms / cost_usd
   │      └─ marker prose-first 解析；无状态则 TD-006 retry 一次，tool_use 只作 fallback/audit
   │ ↓
   │ batch 调 runner.outputs_retry，stream 调 stream_outputs_retry；两者共用 output_contract 策略
   │ ↓
   │ storage.registry.collect_declared_outputs() 扫描 output/<declared>
   │ ↓
   └─ 返回 _TurnFrame → API 响应（含 session_state / resources[]）
```

字段映射细节（marker → API JSON）见 @docs/05.api-runtime-protocol.md。

### 3.2 异步 `/execute` + `/continue`

```
POST .../tasks/<skill>/execute → start_async()
   ├─ sessions.new_session_id()
   ├─ TurnStatus.QUEUED
   └─ asyncio.create_task(_async_run_task) → 后台跑
                                  ↓
                          TurnStatus.RUNNING → DONE / ERROR / CANCELLED

GET .../sessions/<sid>            → 查 async_status + 最新 result
POST .../sessions/<sid>/continue  → continue_async(feedback)（必须 DONE 状态）
POST .../sessions/<sid>/interrupt → runner.interrupt_turn(): client.interrupt() + task.cancel()
```

详见 @src/api/runner/__init__.py:69-194（`interrupt_turn` / `start_async` / `continue_async` / `_async_*_task`）。

### 3.3 SSE `/streams/<sid>`

```
GET /api/v1/streams/<sid>  (text/event-stream)
   │
   ▼ routes/streams.py
runner._stream_producer(session_id, channel)
   ├─ channel.subscribe() （多订阅者用 fan-out queue）
   ├─ heartbeat task     （每 N 秒 ping + elapsed_ms）
   ├─ no-subscriber watchdog（订阅者全断 → 提前停 producer）
   └─ stream_drive._drive_stream_turn()
      ├─ chat.stream_events.stream_turn() 单 pass 消费 SDK stream
      ├─ stream_output_gate 套用 required-output demotion
      ├─ marker 缺失时内部 retry 一次（retry events 不重发到 wire）
      └─ stream_turn_fold + stream_classify 决定 terminal_reason
         event: tool_progress / partial_text / state / done / error
```

`channel` 是 stream producer 与 SSE subscribers 之间的事件桥；producer 持有 SDK client，`stream_events.py` 把 tool/marker/text 事件分发出去。

### 3.4 资源（产物）注册

```
SKILL 在 workspace 内写 output/<declared-name>
   │
   ▼ collect_declared_outputs(workspace)  @src/api/storage/scanner.py
declared_outputs = frontmatter.csip.outputs[]
   │
   ▼ registry.upsert(session_id, filename, path)
result_id = sha256(f"{session_id}:{filename}")[:16]
   │
   ▼ 写 SQLite + 返回 ResourceRecord
                       ↓
GET /api/v1/resources/<result_id>      → 流式回 + media_type
GET /api/v1/sessions/<sid>/result      → 列出该 session 全部 resources
```

清理策略：`storage.cleanup.cleanup_expired_results()`，lifespan 启动 + 每小时扫一次。

---

## 4. 横切关注点

| 关注点 | 入口 | 详细文档 |
|--------|------|---------|
| 安全（hook + 系统 prompt + 出口） | @src/security/guard.py + @src/config_prompt.py:_UNTRUSTED_DATA_ANCHOR | @docs/92.security.md（必读）+ @docs/DEPLOY-topology.md（L3 出口） |
| 日志（结构化 + audit） | @src/_logging.py + @src/security/audit.py | @docs/93.logging.md |
| CSIP（协议 + 解析 + prompt 注入） | @src/api/csip.py | @docs/02.csip-protocol.md |
| Prompt 层（系统 / CSIP / 工具描述） | 见 @.claude/prompt-inventory.md（清单是 source of truth） | — |
| 持久化（session / resource） | @src/api/sessions.py + @src/api/storage/registry.py | @docs/05.api-runtime-protocol.md §8 / §6 |
| 并发控制（in-flight / 全局） | @src/api/inflight.py + @src/api/middleware.py:GlobalConcurrencyMiddleware | @docs/06.api-integration-guide.md §7.5 |
| Pool 生命周期 | @src/api/runner/pool.py | 见模块 docstring + @src/api/app.py:_periodic_pool_evict |
| Skill 加载 + 项目生成 | @src/generate_projects.py + @project_sources/metadata.toml | @docs/03.skill-execution-protocol.md §3 / §4 |
| 部署拓扑（squid / 双 network / 防火墙） | @deploy/ | @docs/DEPLOY-topology.md + @docs/DEPLOY.md |

---

## 5. 改某层时同步改哪些文档

权威映射在 @.claude/code-to-doc-map.md。一句话归纳：

- 改 **协议** → @docs/02 → @docs/05 → @docs/06
- 改 **API 字段** → @src/api/models.py + @src/api/main.py + @docs/06 §6
- 改 **runtime 编排 / runner** → @docs/05
- 改 **安全 hook / Bash 策略** → @docs/03 §7 + @docs/92
- 改 **关键设计决策** → @docs/91.design-rationale.md（追加章节）+ cross-link 受影响协议文档

新增 prompt 前必须过 @.claude/prompt-inventory.md 四道门槛。

---

## 6. 入口速查

| 我想理解... | 起点 |
|------------|------|
| 一次请求经过哪些层 | @src/api/app.py（middleware 顺序）→ @src/api/routes/ → @src/api/runner/ |
| Skill 怎么被加载执行 | @docs/03.skill-execution-protocol.md + @src/generate_projects.py |
| 前端 API 怎么对接 | @docs/06.api-integration-guide.md |
| 平台为什么这么设计 | @docs/91.design-rationale.md |
| 本地怎么跑起来 | @docs/DEVELOP.md |
| 怎么部署 / 出口防火墙规则 | @docs/DEPLOY.md + @docs/DEPLOY-topology.md |
