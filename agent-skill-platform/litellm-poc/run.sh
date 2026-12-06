#!/usr/bin/env bash
# 启动 LiteLLM proxy:Anthropic /v1/messages 入口 → Qwen(DashScope OpenAI 兼容)。
# 复用主仓 .env 的 DASHSCOPE_API_KEY 作为上游 key,不落盘、不打印。
set -euo pipefail
cd "$(dirname "$0")"

# base_url + model
source .env

# 主仓根 = git common dir 的父目录(worktree 下也能正确解析)
MAIN_ROOT="$(dirname "$(git rev-parse --git-common-dir)")"
if [ -z "${POC_API_KEY:-}" ]; then
  POC_API_KEY="$(grep -E '^DASHSCOPE_API_KEY=' "$MAIN_ROOT/.env" | head -1 | cut -d= -f2- | tr -d '"'\''[:space:]')"
fi
export POC_API_KEY
[ -n "$POC_API_KEY" ] || { echo "ERROR: 没拿到 DASHSCOPE_API_KEY(主仓 .env 也没有),请在 .env 里设 POC_API_KEY" >&2; exit 1; }

exec .venv/bin/litellm --config config.yaml --port "${POC_PORT:-4000}"
