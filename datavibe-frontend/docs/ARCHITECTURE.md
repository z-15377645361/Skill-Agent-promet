# datavibe-frontend 架构

React SPA，与 `datavibe-backend` 配合提供分阶段桌面研究工作流。

## 技术栈

- Vite 6 + React 19 + TypeScript
- Tailwind v3 + @tailwindcss/typography
- Framer Motion（动画）
- @react-three/fiber + Three.js（3D 可视化，可选）
- React Markdown + remark-gfm（消息渲染）

## 系统上下文

```
┌─────────────────────┐     HTTPS / cookie
│  Browser (SPA)      │────────────────────────► SSO（外部）
│  datavibe-frontend  │                            登录重定向
└─────────┬───────────┘
          │  /be/api/*  /be/auth/*  SSE
          ▼
┌─────────────────────┐
│  datavibe-backend   │◄─────► agent-skill-platform
│  (FastAPI / uvicorn)│      (compute / LLM / workflow)
└─────────────────────┘
```

## 目录结构

```
.
├── index.html          # SPA shell
├── public/             # 静态资源（favicon 等）
├── src/
│   ├── main.tsx        # 入口：Provider + ErrorBoundary + log shipper
│   ├── App.tsx         # 根组件：三栏布局 + sendMessage 编排
│   ├── index.css       # Tailwind 入口 + 全局样式
│   ├── types.ts        # 前端领域类型
│   ├── components/     # 纯 UI 组件
│   ├── hooks/          # 可复用副作用（auth、sessions、计时器、思考流）
│   └── services/       # API 客户端、SSE、流式状态机
├── tailwind.config.js
├── vite.config.ts      # @/* → src/* 别名
└── docs/
    ├── ARCHITECTURE.md # 本文件
    ├── DEPLOY.md      # 部署指南
    └── DEVELOP.md      # 本地开发
```

## 认证流程

前端无 token 存储。401 → 重定向到 `/be/auth/login`。SSO 完成后 cookie 写 `Path=/be/`。

```typescript
// 关键拦截在 datavibeApi.ts
if (response.status === 401) {
  redirectToLogin()  // window.location.href = /be/auth/login?next=...
}
```

## SSE 连接管理

`useSSEAutoAttach` hook 负责：
- 页面加载时连接 `/api/sessions/{id}/stream`
- 自动重连（exponential backoff）
- 认证状态变化时自动重建
- thinking 流独立订阅 `/thinking`

## 构建配置

| 环境变量 | 用途 | 生产默认值 |
|---|---|---|
| `VITE_PUBLIC_BASE` | 资源路径前缀 | `/fe/` |
| `VITE_DATAVIBE_API_BASE_URL` | API 前缀 | `/be` |
| `VITE_LOG_LEVEL` | 日志级别 | `warn` |
| `VITE_CLIENT_LOG_SHIPPING` | 客户端日志上报 | `1`（生产开） |

开发：`npm run dev`（默认 root 路径，直连 localhost:8001）
生产：CI 构建硬编码前缀，nginx 反代 `/fe/` + `/be/`

## SPA fallback

所有未知路径回 `index.html`（nginx `try_files $uri $uri/ /fe/index.html`）。客户端路由靠 history API 工作。