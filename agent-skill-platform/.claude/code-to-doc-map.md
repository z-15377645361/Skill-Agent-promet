# 代码文件 → 文档映射表

> 主 CLAUDE.md 的"代码文件 → 文档映射表"章节迁出至此，避免主文件被规范类内容稀释。改 `src/` 后同步文档时必读；改 prompt / 安全 hook / 日志 spec 时不需要每次都读。

**修改 `src/` 文件后，必须同步更新以下内容（无需用户提醒）。** 校验由 `tests/unit/test_claude_md_mapping.py`（验证左列路径存在）+ `tests/unit/test_docs_code_refs.py`（验证 @-path 引用解析）兜底。

历史的 `07.architecture.md` 和 `08.implementation-reference.md` 已于 2026-05 下线（见 `docs/01.index.md` v1.1）。架构与实现细节相关条目重定向到 05/03 或源码自身的 docstring。

## 映射表

| 代码文件 | 必读文档 | 更新触发条件 |
|----------|----------|-------------|
| `src/api/app.py` / `src/api/main.py` | `docs/06.api-integration-guide.md`（§5 启动 / §8 部署边界）、`docs/92.security.md`（§3.0 启动期检查） | lifespan / 中间件装配顺序 / `_verify_production_config` / CORS 行为变化 |
| `src/api/routes/*.py`（`health.py` / `skills.py` / `sessions.py` / `resources.py` / `streams.py`） | `docs/06.api-integration-guide.md`（§6 端点速查、§7 端点签名、§7.6 流式端点） | 新增 / 删除 / 重命名端点；rate limit 调整；SSE 行为 |
| `src/api/runner/__init__.py` / `runner/batch.py` / `runner/stream.py` / `runner/pool.py` / `runner/workspace.py` | `docs/05.api-runtime-protocol.md`（§8.2 SDK Client 生命周期、§13 流式协议）、`docs/06.api-integration-guide.md` | CSIP 行为变化；资源注册逻辑；session 生命周期；client 池策略；SSE producer / no-subscriber watchdog |
| `src/api/inflight.py` / `src/api/routes/sessions.py` / `src/api/routes/streams.py` | `docs/06.api-integration-guide.md`（§7.5 并发请求、§7.6 流式端点） | per-session in-flight 注册表语义；`/chat` / `/continue` / `/chat/stream` 并发处理（attach / 409 conflict） |
| `src/api/middleware.py` / `src/api/auth.py` | `docs/06.api-integration-guide.md`（§2.4 错误处理、§8 部署边界）、`docs/92.security.md`（§3.1 输入侧） | BodySize / GlobalConcurrency / RequestID / Bearer 中间件变化 |
| `src/api/models.py` | `docs/06.api-integration-guide.md`（§1.2 响应模型） | 新增/修改字段；字段语义变化 |
| `src/api/chat/turn.py` / `chat/marker_retry.py` / `chat/context_usage.py` / `chat/summary.py` / `chat/stream_events.py` / `chat/marker.py` / `chat/channel.py` | `docs/05.api-runtime-protocol.md`（§3 marker 解析、§5 clean summary、§13 流式 sanitize）、`docs/02.csip-protocol.md`（§4.2 retry 实装） | collect_turn / marker retry policy / context usage probe / clean_summary / marker 解析逻辑；流式 sanitize 拓扑；channel fan-out |
| `src/api/csip.py` / `src/api/csip_frontmatter.py` | `docs/02.csip-protocol.md`、`docs/05.api-runtime-protocol.md` | CSIP 工具注册；状态验证规则；status/gate 枚举；frontmatter schema（`SkillFrontmatter`）；注入层常量（`_MARKER_REFERENCE_HEADER` / `_GATE_REFERENCE_HEADER` / `_COMPLETION_REFERENCE` / `_OUTPUTS_BLOCK_HEADER` / `_NO_GATES_NOTE`）改名 → 同步外部审计员 skill（已迁至 `ysinsight-skills` 仓库 `ysinsight-conversation-skill-audit`，由其 `scripts/check-drift.sh` 跨仓兜底；详见 `docs/04 §5`） |
| `src/api/sessions.py` / `src/api/_db.py` | `docs/05.api-runtime-protocol.md`（§8 Session 生命周期、§12.2 清理） | session 存储逻辑；TTL 策略；SQLite schema |
| `src/api/storage/registry.py` / `storage/scanner.py` / `storage/media.py` / `storage/cleanup.py` / `src/api/routes/resources.py` | `docs/05.api-runtime-protocol.md`（§6 资源注册、§12.2 清理策略）、`docs/03.skill-execution-protocol.md`（§7.6 manifest 采集） | manifest 采集 / 格式校验；registry 持久化；media_type 推断；RESULTS_DIR 清理 |
| `src/config.py` / `src/config_prompt.py` | `docs/03.skill-execution-protocol.md`（§7.1 白名单 / §4.2 模型解析 / §7.4 system prompt） | 工具白名单变化；MCP server 挂载变化；模型解析优先级变化；注入层常量（`_UNTRUSTED_DATA_ANCHOR` / `_TOOL_DISPATCH_POLICY`）改名 → 同步外部审计员 skill（已迁至 `ysinsight-skills` 仓库 `ysinsight-conversation-skill-audit`，由其 `scripts/check-drift.sh` 跨仓兜底；详见 `docs/04 §5`） |
| `src/security/constants.py` | 源码 docstring（路径安全策略不再单独成文） | 路径安全策略变化 |
| `src/security/guard.py` / `src/security/bash_policy.py` / `src/security/constants.py` / `src/security/sanitize.py` | `docs/03.skill-execution-protocol.md`（§7.1 工具白名单 + §7.2 hook 列表 + §7.3 失败语义） | 新增 hook；可执行白名单/黑名单变化；workspace 校验逻辑变化；sanitize 前缀变化 |
| `src/security/upstream_errors.py` | `docs/92.security.md`（§3.4 模型输出层）+ `docs/93.logging.md`（`UPSTREAM_ERROR_CLASSIFIED` 行） | squid / 网络层签名集变化；user-safe 文案变化；新增上游错误类别 |
| `src/security/execution_pattern.py` | `docs/92.security.md`（§3.6 审计层 `STAGE_EXECUTION_PATTERN` 行）+ `docs/93.logging.md`（fan-out 漂移核查段） | 新增追踪类别；stage 切换语义变化；audit 行格式变化 |
| `src/mcp_servers/*.py` | `docs/03.skill-execution-protocol.md`（§8.1 MCP 注册） | 新增 MCP server |
| `src/generate_projects.py` | `docs/03.skill-execution-protocol.md`（§3 / §4） | 项目生成逻辑变化；metadata.toml 解析变化 |
| `project_sources/metadata.toml` | `docs/04.skill-integration-guide.md` | 项目注册变化；extra_prompt 行为变化 |
| `project_sources/skills/workflow/` | `docs/04.skill-integration-guide.md`、`docs/02.csip-protocol.md` | 新增 skill；stage/gate 结构变化 |
## 新增文档归属规则

| 新增类型 | 归属位置 |
|----------|----------|
| 面向 Skill 作者的规范/教程 | `docs/04.skill-integration-guide.md` 扩展 或 新建 `docs/04.skill-*.md` |
| 面向前端/客户端的 API 说明 | `docs/06.api-integration-guide.md` |
| 面向平台内部实现的机制说明 | `docs/05.api-runtime-protocol.md`（运行时协议） 或 `docs/03.skill-execution-protocol.md`（skill 加载/安全） |
| 协议规范（跨 Skill 的约定） | `docs/02.csip-protocol.md` |
| 关键设计决策溯源 | `docs/91.design-rationale.md`（追加新章节） |

**禁止在文档中写绝对路径**，使用相对路径或环境变量占位符（如 `$RESULTS_DIR`）。

## 文档更新优先级

修改代码后，按以下顺序检查相关文档是否需要同步：

1. **协议层**（02.csip-protocol.md）变更 → 同步 05.api-runtime-protocol.md → 06.api-integration-guide.md
2. **工具机制**（03.skill-execution-protocol.md）变更 → 同步 04.skill-integration-guide.md
3. **API 模型**（models.py / main.py 端点）变更 → 同步 06.api-integration-guide.md 第 6 节端点速查
4. **运行时机制 / 模块协作**（runner_adapter / chat / resource / pool）变更 → 同步 05.api-runtime-protocol.md
5. **关键设计决策**（generate_projects 流程、session 命名、状态存储等）变更 → 追加章节到 91.design-rationale.md，并 cross-link 到受影响的协议文档
