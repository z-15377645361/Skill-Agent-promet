# YSInsight · 域鉴 DataVibe 市场洞察平台

面向战略研究与市场洞察场景的 **长流程智能体平台**：把一次研究任务拆成可管控的阶段（stage）与门禁（gate），AI 在阶段内自动执行，人在门禁处确认，产物经校验后才推进。

核心是一套自研的 **CSIP**（Collaborative Skill Interaction Protocol，协同技能交互协议）：统一智能体 ↔ 运行时 ↔ 前端的交互与状态契约，支撑分阶段流转、人机协同、断点续跑与产物校验。

本仓库为**源码 + 文档快照**，便于查看整体实现与设计文档。

---

## 目录结构

| 目录 | 内容 |
|---|---|
| `agent-skill-platform/` | 平台核心：Python / FastAPI 运行时、Skill 执行与 CSIP 编排、MCP 接入、Hub、测试与设计文档 |
| `datavibe-backend/` | DataVibe 业务后端（FastAPI） |
| `datavibe-frontend/` | 前端（React 19 + three.js + framer-motion） |
| `项目文档/` | 平台包装方案、面试问题集与口述稿等对外材料 |

## 技术栈

- **后端**：Python、FastAPI、Pydantic v2、SQLite（WAL）
- **智能体运行时**：Claude Agent SDK、MCP、Agent Skill（YAML 元数据 + 执行逻辑）
- **前端**：React 19、three.js / react-three-fiber、framer-motion、react-markdown
- **工程**：uv、pytest、ruff、pyright、Docker

## 文档入口

- `agent-skill-platform/docs/` —— 平台设计文档：CSIP 协议规范、运行时与 API 契约、安全、部署、设计取舍（ADR）
- `agent-skill-platform/README.md`、`CLAUDE.md`、`CONTEXT-MAP.md` —— 架构概览与不变量
- `datavibe-backend/README.md`、`docs/` —— 业务后端说明
- `项目文档/` —— 平台包装方案、面试问题集（含设计视角与追问链）

## 仓库说明

- 本仓库不含依赖目录（`node_modules/`、`.venv/`）、运行时数据（`logs/`、`var/`、`results/`、`*.db`）与本地密钥（`.env`，仅保留 `.env.example`）。
- 各子项目原有 Git 历史未包含在本仓库中，这里是一次统一快照。
- 启动与部署方式以各子项目的 `README.md`、`Dockerfile`、`deploy/` 为准。
