# Agent Skill Platform

[![Project Health](https://github.com/YS-Insight/agent-skill-platform/actions/workflows/project-health.yml/badge.svg?branch=main)](https://github.com/YS-Insight/agent-skill-platform/actions/workflows/project-health.yml)
[![Docker Release](https://github.com/YS-Insight/agent-skill-platform/actions/workflows/docker-release.yml/badge.svg)](https://github.com/YS-Insight/agent-skill-platform/actions/workflows/docker-release.yml)
[![Coverage](badges/coverage.svg)](https://github.com/YS-Insight/agent-skill-platform/actions/workflows/project-health.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-blue)

AI Agent Skill 服务端运行时平台，支持 Skill 的执行、管理与规范验证。

## 项目定位

本项目是 **Agent Skill 的运行时底座**，核心能力包括：

1. **Skill 执行** — 基于 Claude Agent SDK 实现多轮对话式 Skill 运行
2. **Skill 管理** — 通过 `project_sources/` 元数据驱动，统一管理 Skill 与 CLAUDE 文件
3. **规范验证** — 后续支持 Skill 质量检查（静态规则 + AI 审查）

当前阶段：
- **API 服务** — FastAPI 服务端接口（`src/api/main.py`），同步 / 异步 / SSE 流式调用

## 项目结构

```
agent-skill-platform/
├── project_sources/              # 可复用 skills 和 CLAUDE 文件源库
│   ├── metadata.toml             # 项目元数据
│   ├── skills/                   # 可复用 skills 源
│   │   ├── index.md              # 全套件映射 + 目录角色 + 铁律（新增/改 skill 必同步）
│   │   ├── workflow/             # 流程型 skill（**真源**，运行时只读这里）
│   │   │   ├── conversation-style/
│   │   │   └── datavibe/
│   │   ├── tools/                # 工具型 skill（保留供未来 skill 包装外部脚本/API）
│   │   ├── _upstream/<suite>/    # 外部原样快照（产品/OSS vendored；**永不手改**、不被注册/扫描）
│   │   │                         #   ↑ 看起来像 workflow/ 的双份？是故意的——见 docs/91 §14
│   │   │                         #     每个 suite 带 ADAPTATIONS.md（不变量）+ CHANGELOG.md（交付历史）
│   │   └── _shared/<suite>/      # 跨 skill 共享资产 canonical（vendored 进各 skill；CI 字节比对）
│   └── claude/                   # 场景化 CLAUDE 文件
│       └── conversation.md       # 对话式通用行为约束
├── projects/                     # 自动生成（不 git 管理）
│   └── <project-name>/
│       └── .claude/              # 软链到 project_sources/
├── src/
│   ├── api/                      # FastAPI 服务层
│   │   ├── app.py                # FastAPI app 工厂（lifespan、中间件、路由装配）
│   │   ├── main.py               # Uvicorn 入口
│   │   ├── auth.py               # Bearer token ASGI 中间件
│   │   ├── middleware.py         # 请求 ID、body 限流、并发上限
│   │   ├── models.py             # Pydantic 请求/响应模型
│   │   ├── sessions.py           # 会话持久化（SQLite）
│   │   ├── sdk_options.py        # ClaudeAgentOptions 工厂
│   │   ├── csip.py               # CSIP frontmatter 解析 + prompt 构建
│   │   ├── inflight.py           # 单会话单 turn 并发控制
│   │   ├── _db.py                # SQLite 持久化层
│   │   ├── chat/                 # 多轮对话：channel、SSE、turn、tool_progress
│   │   ├── routes/               # REST 路由：sessions、streams、resources、skills、health
│   │   ├── runner/               # Skill 运行器：pool、stream、batch、workspace
│   │   └── storage/              # 资源/媒体存储：registry、media、scanner、cleanup
│   ├── security/                 # 安全层：审计、bash 策略、CSIP 标记 sanitize
│   ├── mcp_servers/              # In-process MCP server 代理
│   │   └── online_search.py      # 平台在线搜索代理（替代原生 WebSearch）
│   ├── _logging.py               # 结构化日志（带 sid/req 上下文）
│   ├── config.py                 # 共享配置：ClaudeAgentOptions 构建器
│   ├── paths.py                  # 仓库根路径单一来源
│   └── generate_projects.py      # projects/ 生成脚本
├── docs/                         # 协议、集成指南、设计文档
├── tests/                        # api/integration/mcp_servers 测试
├── scripts/                      # 工具脚本（含 git-hooks）
├── logs/                         # 运行日志（agent_audit.log 等，不 git 管理）
├── results/                      # 会话产物（不 git 管理）
└── pyproject.toml
```

## 快速开始

### 安装依赖

```bash
uv sync
```

### 设置环境变量

```bash
cp .env.example .env
# 编辑 .env，填入你的 API Key
```

### 启动 API 服务

```bash
# 启动服务
uv run src/api/main.py

# 或使用 uvicorn 直接启动
uv run uvicorn src.api.main:app --host 0.0.0.0 --port 8000 --reload
```

调用方式见 `docs/06.api-integration-guide.md`。

服务启动后访问 http://localhost:8000/docs 查看交互式 API 文档。

快速示例：

```bash
# 对话式启动
curl -X POST http://localhost:8000/api/v1/projects/agent-skill-demo/conversations/conversation-style/start \
  -d '{"topic": "写一篇关于AI的文章"}'

# 任务式执行
curl -X POST http://localhost:8000/api/v1/projects/agent-skill-demo/tasks/conversation-style/run \
  -d '{"topic": "生成一份周报模板"}'

# 获取结果资源列表
curl http://localhost:8000/api/v1/sessions/{session_id}/result

# 通过资源 ID 流式获取文件（result_id 是 16 位 hex hash）
curl http://localhost:8000/api/v1/resources/{result_id}
```

## 环境变量

```bash
# Official Anthropic API
ANTHROPIC_API_KEY=sk-ant-...

# 或 MiniMax 兼容 API
ANTHROPIC_AUTH_TOKEN=your-token
ANTHROPIC_BASE_URL=https://api.minimaxi.com/anthropic/

# Aliyun Bailian Web Search（使用第三方 API 时替换原生 WebSearch）
# 基于 qwen3.6-plus Responses API web_search tool，挂载为 in-process SDK MCP server
# （工具名 `mcp__online__search`，见 src/mcp_servers/online_search.py）
DASHSCOPE_API_KEY=your-dashscope-api-key
# ONLINE_SEARCH_DEBUG=1            # 可选，开启请求/响应详细日志
# ONLINE_SEARCH_BING_FALLBACK=true # 可选，DashScope 报错时降级走 Bing；仅本地 dev / 应急 triage（默认 false，生产 squid 故意不放白名单，详见 docs/DEPLOY.md §1.1）

# YS 基础知识库 MCP（src/mcp_servers/knowledge_qa.py）—— 项目通过 metadata.toml 的 mcp_servers 字段 opt-in
YSINSIGHT_KNOWLEDGE_QA_URL=https://kb.example.com
YSINSIGHT_KNOWLEDGE_QA_TOKEN=your-mcp-token
```

## 技术要点

- **ClaudeSDKClient** — SDK 原生多轮对话支持
- **Session 管理** — 同一 client 实例内自动保持上下文
- **Resume** — 服务重启后用 session_id 恢复对话
- **Skill 触发** — prompt 匹配 description，自动加载 SKILL.md
- **安全层** — Bash 经 `bashlex` 解析后走可执行白名单（`curl/wget/git/pip/python -c` 等高危命令拒），重定向目标必须在 session workspace 内；Read/Write/Edit 经 hook 限制在 workspace 内（防 `..` 穿越 + symlink 逃逸），并阻断敏感文件；WebFetch 阻断 SSRF；所有工具调用写入 `logs/agent_audit.log`；输出路径清洗（`sanitize_text`）防止 results/ 路径泄露
- **online-search 替换原生 WebSearch** — 当配置了 `DASHSCOPE_API_KEY` 时，自动禁用原生 WebSearch/WebFetch，挂载阿里云百炼 in-process MCP 搜索代理（`mcp__online__search`）

## Skills 库与项目生成

本项目使用 `project_sources/` 管理可复用 skills，通过 `metadata.toml` 元数据自动生成 `projects/` 目录。

### 目录结构说明

- `project_sources/` — 权威 skills 和 CLAUDE 文件源库，人工维护
  - `skills/workflow/<name>/` — 流程型 skill（CSIP stage/gate 多轮对话）**——运行时真源**
  - `skills/tools/<name>/` — 工具型 skill（脚本封装、MCP 客户端等）
  - `skills/_upstream/<suite>/` — 外部 skill 原样快照（产品 / 第三方 OSS）。`_` 前缀使其**不进 `metadata.toml`、不进 `projects/`、不被测试扫描**；每次外部交付时**整体覆盖**，平台改造按 `ADAPTATIONS.md` 重应用到 `workflow/`。**永不手改**——设计哲学见 [`docs/91 §14`](docs/91.design-rationale.md)、操作流程见 [`docs/04 §5.5`](docs/04.skill-integration-guide.md)
  - `skills/_shared/<suite>/` — 跨 skill 共享资产 canonical（vendored 进各 skill，由 `tests/unit/test_skill_shared_assets.py` 字节比对兜底）
  - `skills/index.md` — 全套件 ↔ workflow 映射 + 目录角色铁律 + CSIP 分类
  - `claude/<name>.md` — 场景化 CLAUDE 文件
- `projects/` — 由脚本自动生成，删除后重新运行即可重建
- `src/generate_projects.py` — 项目生成脚本

### 快速开始

```bash
# 1. 编辑元数据（定义项目）
vim project_sources/metadata.toml

# 2. 生成项目目录
python src/generate_projects.py
```

启动 API 服务后通过 `POST /api/v1/projects/{project}/conversations/{skill}/start`
（多轮）或 `POST /api/v1/projects/{project}/tasks/{skill}/run`（一次性）触发 skill；
端点详情见 `docs/06.api-integration-guide.md`。

### 添加新 Skill

**流程型 skill**（多轮 CSIP）：
1. 在 `project_sources/skills/workflow/<skill-name>/` 下创建 `SKILL.md`
2. 在 `project_sources/metadata.toml` 的对应项目 `skills` 数组中添加 `"skills/workflow/<skill-name>"`
3. 重新运行 `python src/generate_projects.py`

**工具型 skill**（脚本封装 / MCP 客户端）：
1. 在 `project_sources/skills/tools/<skill-name>/` 下创建 `SKILL.md`（按需附 `scripts/`）
2. 在 `project_sources/metadata.toml` 的对应项目 `skills` 数组中添加 `"skills/tools/<skill-name>"`
3. 重新运行 `python src/generate_projects.py`

### 添加新 CLAUDE 文件

1. 在 `project_sources/claude/<name>.md` 下创建 CLAUDE 文件
2. 在 `project_sources/metadata.toml` 的对应项目 `claude` 字段指定路径
3. 重新运行 `python src/generate_projects.py`
