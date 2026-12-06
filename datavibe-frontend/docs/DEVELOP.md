# datavibe-frontend 本地开发

## 前置

- Node ≥ 22.6
- `npm install`

## 快速启动

```bash
npm run dev          # http://localhost:3000，默认连 localhost:8001
npm run lint          # tsc --noEmit
npm run build         # 输出 dist/
npm run preview       # 本地预览生产构建
```

## 配合后端

后端在 `localhost:8001`：
```bash
cd datavibe-backend
uv run uvicorn src.main:app --reload --port 8001
```

## nginx 开发反代

本机 `http://datavibe.aquria-dev.cn/` 走 nginx 反代到本地：

| 路径 | 目标 | 说明 |
|---|---|---|
| `/fe/` | `127.0.0.1:3000` | 前端 Vite dev server |
| `/be/` | `127.0.0.1:8001` | 后端 uvicorn |

配置文件：`/opt/homebrew/etc/nginx/servers/datavibe-dev.conf`

nginx 监听 `80`，配合 `/etc/hosts`：
```
127.0.0.1 datavibe.aquria-dev.cn
```

**启动命令：**

前端：
```bash
npm run dev:proxy   # = VITE_PUBLIC_BASE=/fe/ + /be 后端 + HMR 经 127.0.0.1:3000
```

后端：
```bash
ROOT_PATH=/be uv run uvicorn src.main:app --reload --host 127.0.0.1 --port 8001
```

nginx 配置重载：
```bash
brew services start nginx   # 启动（仅需一次）
nginx -t && nginx -s reload  # 重载
```

**注意**：nginx 目前未作为 service 运行，首次需 `brew services start nginx`。之后每次改配置用 `nginx -s reload`。

## 测试

```bash
npm test                      # vitest 全跑
npm run test:components       # 组件测试
npm run test:e2e              # Playwright E2E（需先 `npx playwright install`）
```

## 环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `VITE_DATAVIBE_API_BASE_URL` | `http://localhost:8001` | API 地址 |
| `VITE_LOG_LEVEL` | `debug` | 日志级别 |
| `VITE_PUBLIC_BASE` | `/` | 资源路径前缀 |

构建时变量内联到产物，无法运行时覆盖。