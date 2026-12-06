# datavibe-frontend

[![Project Health](https://github.com/YS-Insight/datavibe-frontend/actions/workflows/project-health.yml/badge.svg)](https://github.com/YS-Insight/datavibe-frontend/actions/workflows/project-health.yml)
[![Semgrep](https://github.com/YS-Insight/datavibe-frontend/actions/workflows/semgrep.yml/badge.svg)](https://github.com/YS-Insight/datavibe-frontend/actions/workflows/semgrep.yml)
[![Release](https://github.com/YS-Insight/datavibe-frontend/actions/workflows/release.yml/badge.svg)](https://github.com/YS-Insight/datavibe-frontend/actions/workflows/release.yml)
[![Coverage](badges/coverage.svg)](https://github.com/YS-Insight/datavibe-frontend/blob/main/badges/coverage.svg)

YS Insight 前端 SPA — 与 `datavibe-backend` 配合的分阶段桌面研究工作流。

技术栈：Vite 6 + React 19 + TypeScript + Tailwind v3。后端通过 SSE 推送流式响应 + 资源；认证走 SSO cookie，无前端 token 管理。

## 本地运行

依赖：Node ≥ 22.6（`npm test` 用了原生 `--experimental-strip-types`）。

```bash
npm install
npm run dev          # http://localhost:3000，默认连 http://localhost:8001 后端
npm run lint         # tsc --noEmit
npm test             # node --test 跑 services 下的单测
npm run build        # 输出 dist/
npm run preview      # 本地预览生产构建
```

后端地址通过 `VITE_DATAVIBE_API_BASE_URL` 覆盖（build 时 inline）。日志级别通过 `VITE_LOG_LEVEL` 调整（`debug` / `info` / `warn` / `error`）。

## 部署

见 [docs/DEPLOY.md](./docs/DEPLOY.md)。要点：

- 推荐**同源部署**（前端 + 后端在同一域名下，反向代理 `/api/*` `/auth/*` 到后端），避免跨域 cookie 的麻烦
- 静态产物在 `dist/`，需要 SPA fallback（所有未知路径都回 `index.html`）
- 长缓存 `/assets/*`，`index.html` 必须 `no-store`

## 目录

```
.
├── index.html          # SPA shell；引用 /src/main.tsx
├── public/             # 静态资源（favicon 等）
├── src/
│   ├── main.tsx        # 入口：挂载 Provider + ErrorBoundary
│   ├── App.tsx         # 根组件：composition + sendMessage 编排 + 三栏布局
│   ├── index.css       # Tailwind 入口 + 全局样式 + 打印样式
│   ├── types.ts        # 前端领域类型
│   ├── components/     # 纯 UI 组件
│   ├── hooks/          # 可复用副作用（auth、sessions store、计时器、思考流、资源补水）
│   └── services/       # API 客户端、SSE 派发、流式状态机、格式化与单测
├── docs/DEPLOY.md      # 部署指南
├── tailwind.config.js
├── postcss.config.js
├── vite.config.ts
└── tsconfig.json
```

`@/*` 别名指向 `src/*`（已在 `tsconfig.json` + `vite.config.ts` 配置一致）。
