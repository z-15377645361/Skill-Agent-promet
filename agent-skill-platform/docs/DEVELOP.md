# 本地开发

## 前置

- Python ≥ 3.12
- [uv](https://github.com/astral-sh/uv)

## 初始化

```bash
uv sync
cp .env.example .env                          # 至少填 ANTHROPIC_API_KEY
uv run python src/generate_projects.py        # 生成 projects/
bash scripts/install-git-hooks.sh             # pre-commit
```

## 启动

```bash
uv run uvicorn src.api.main:app --host 0.0.0.0 --port 8000 --reload
```

- 健康检查：<http://127.0.0.1:8000/health>
- API 文档：<http://127.0.0.1:8000/docs>

## 测试

```bash
uv run pytest                       # 默认跳过 integration
uv run pytest -m integration        # 需外部凭证
```

## 进一步

- 架构 / 模块导航：@docs/ARCHITECTURE.md
- API 对接：@docs/06.api-integration-guide.md
- 改代码同步哪些文档：@.claude/code-to-doc-map.md
- 三端 E2E + 日志 grep：@docs/94.debug.md
