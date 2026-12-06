# Debug

## 本地快速启动（三服务 + nginx 反向代理）

### 架构

```
浏览器 → nginx(:80) → /fe/ → frontend(:3000)
                       → /be/ → backend(:8001) → platform(:8000)
```

nginx 做反向代理，模拟生产环境的 `/fe/` `/be/` 路径。Vite HMR WebSocket 在 3000，nginx 在 80，端口完全不冲突。

### 前置

- 各项目已 `uv sync` / `npm install`
- `SSO_DEV_FAKE_USER_ID=1001` 已配置在 `datavibe-backend/.env`
- `DATAVIBE_REPORTS_PER_USER=999` `CREDITS_PER_USER=999` `TOKENS_PER_CREDIT=10000000` 本地配额已调大

### 启动顺序

```bash
# 1. 杀掉旧进程
pkill -f "uvicorn src.api.main:app" 2>/dev/null
pkill -f "uvicorn src.main:app" 2>/dev/null
pkill -f "vite" 2>/dev/null
sleep 1

# 2. agent-skill-platform — 8000（本地 auth-off：API_AUTH_TOKEN= 压过 .env，免去本地鉴权摩擦）
cd ~/programming/miao2016/agent-skill-platform
API_AUTH_TOKEN= uv run uvicorn src.api.main:app --host 127.0.0.1 --port 8000 --reload &

# 3. datavibe-backend — 8001
cd ~/programming/miao2016/datavibe/datavibe-backend
TZ=Asia/Shanghai ROOT_PATH=/be uv run uvicorn src.main:app --reload --host 127.0.0.1 --port 8001 &

# 4. datavibe-frontend — 3000
cd ~/programming/miao2016/datavibe/datavibe-frontend
VITE_PUBLIC_BASE=/fe/ VITE_DATAVIBE_API_BASE_URL=/be VITE_HMR_HOST=127.0.0.1 VITE_HMR_CLIENT_PORT=3000 npm run dev &

# 5. nginx 反向代理 — 80（需 sudo）
sudo nginx
```

> **凭证：两个 `*_AUTH_TOKEN` 别混（这是常见坑）**
> - `API_AUTH_TOKEN`（客户端→平台 的 HTTP 门禁）：**本地不设**，上面启动命令用 `API_AUTH_TOKEN=` 压过 `.env` 关掉它，端点开放、省鉴权摩擦。直连平台 8000 时 401 多半就是它没关。
> - `ANTHROPIC_AUTH_TOKEN`（平台→上游 Claude 的模型凭证）：**必须有**，否则 skill 跑不起来。这是平台作为 **Claude Agent SDK 应用**运行时要的，跟你本机 **Claude Code（开发工具）**的登录是两码事。
> - 完整对照（开发时 Claude Code vs 运行时 Agent SDK）见 `agent-skill-platform/docs/ARCHITECTURE.md` §1.5。

### nginx 配置

路径：`/opt/homebrew/etc/nginx/servers/datavibe-dev.conf`

关键路由：
- `/fe/` → `http://127.0.0.1:3000`（前端 Vite dev server）
- `/be/` → `http://127.0.0.1:8001`（后端 FastAPI，ROOT_PATH=/be）

reload 后访问 `http://datavibe.aquria-dev.cn/fe/` 或 `http://localhost/fe/`

### API 命名规范

```
/sso/auth/*               — 公开入口（login、OAuth callback）
/api/<resource>       — 认证资源 API
/api/short/<hash>     — 短链接（8-char base62，不加 /short 前缀）
```

规则：
- `/short/` 不合法，必须用 `/api/short/`
- query 参数用 `hash` 表示分享链接 hash

```bash
sudo nginx          # 启动
sudo nginx -t       # 语法检查
sudo nginx -s reload  # 重载配置
sudo nginx -s stop   # 停止
```

### 验证

```bash
curl http://127.0.0.1:8000/health   # platform → 200
curl http://127.0.0.1:8001/health   # backend  → 200
curl http://127.0.0.1:3000/          # frontend → 200
curl -X POST http://127.0.0.1:8001/sso/auth/refresh  # dev mode → 204
```

## 日志

- platform: `/tmp/platform.log`
- backend: `/tmp/backend.log`
- frontend: `/tmp/frontend.log`

## 常见问题

### WebSocket HMR 连接失败

错误：`WebSocket connection to 'ws://127.0.0.1:8080/fe/?token=...' failed`

原因：前端启动时 `VITE_HMR_CLIENT_PORT` 设成了 8080，但 nginx 不在 8080 上监听。

解决：确认启动命令是 `VITE_HMR_CLIENT_PORT=3000`，和 Vite dev server 同一端口。

### nginx 端口冲突

nginx 配置 `listen 80`，但 `lsof -i :80` 无 LISTEN。

解决：重启 nginx — `sudo nginx -s stop && sudo nginx`。

### 端口被占

```bash
lsof -i :8000 -i :8001 -i :3000 -i :80
```

## 线上查会话

```bash
# 查 sessions 表
python3 -c "import sqlite3; conn = sqlite3.connect('datavibe.db'); [print(row) for row in conn.execute('SELECT id, user_id, created_at FROM sessions ORDER BY created_at DESC LIMIT 20')]"

# 已知 sid 查 platform_session_id
python3 -c "import sqlite3; conn = sqlite3.connect('datavibe.db'); [print(row) for row in conn.execute('SELECT id, platform_session_id FROM sessions LIMIT 20')]"
```

## 日志 grep

```bash
less logs/datavibe.log | grep 'sid=xxx'
```

platform 日志在 `agent-skill-platform/logs/agent.log`。