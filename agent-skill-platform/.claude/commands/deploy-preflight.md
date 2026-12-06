---
description: 部署前本地只读自检——聚合已有自动化检查 + 列出无法自动测的人工硬要求，汇成 go/no-go 清单。不执行任何部署/ssh。
argument-hint: "[可选：本次发布的简述，如 '新增 amap skill' / '切 provider 到 kimi']"
---

任务：**部署前预检（preflight）**。在你跑 [`docs/DEPLOY.md` §2 完整部署](../../docs/DEPLOY.md) 之前，本地把能查的查掉，把查不了的人工项列清楚，最后给一张 ✅/⚠️ 清单让用户决定 go / no-go。

本次发布简述：`$ARGUMENTS`（没给就按"常规发布"全项过）。

## 硬约束（先读）

- **只读 + 本地 only**：绝不 `ssh` / `podman` / 跑 `scripts/server_*.sh` / 改任何文件。这是检查，不是部署。
- 远端部署要不要执行，由用户在看完清单后自己决定（local-first，不经同意不碰远端）。
- 你的产出就是清单本身——不要"顺手修"发现的问题，列出来交给用户。

## 自动可查项（跑命令，照实记结果）

1. **HTTP 出口 vs squid 白名单**（最常见的发布事故源）：
   ```
   uv run pytest tests/unit/test_http_calls_vs_squid.py -q
   ```
   红 = 代码里有 skill 的 HTTP 调用没进 `deploy/squid.conf` 的 `public_whitelist`，部署后会被 squid 静默 403。对照 `docs/DEPLOY.md §1.1` 表补白名单 + 补表。

2. **单元测试整体绿**（pre-commit 也会拦，但提前确认）：
   ```
   uv run pytest tests/unit -q
   ```

3. **squid.conf 与白名单文档同步**：若本次**新增/改了 skill 的对外 HTTP 调用**或**切了 `ANTHROPIC_BASE_URL` / litellm 上游**，确认三处一致：`deploy/squid.conf` 的 `public_whitelist` ↔ `docs/DEPLOY.md §1.1` 清单 ↔ 实际代码调用的 host。（host 切换流程见 §1.2 / §1.3 / §6）

4. **生产配置不变量**：确认要部署的 `.env` 在 `STRICT_PRODUCTION_CHECK=1` 下能过——`API_AUTH_TOKEN` 与 `CORS_ALLOWED_ORIGINS` 必须有值（缺则 `src/api/app.py:_verify_production_config` 启动期 `raise`）。本地查不到服务器 `.env`，所以这条**列为人工确认项**，提醒用户核对服务器侧。

## 人工硬要求（本地测不了，逐条让用户确认）

来自 `CLAUDE.md`「部署硬要求」+ `docs/DEPLOY.md`：

- **L3 出口防火墙必须就位**：宿主机到 RFC 1918 / loopback / link-local 的连接必须被拒。`hook_block_ssrf` 只挡字面内网 IP/已知内网 hostname，**DNS rebinding / 解析后才落内网的公网域名**全靠 L3 兜底。新机 / 迁机 / 跑生产路径前必须先确认（见 `docs/DEPLOY-topology.md`）。
- **运行时账号 = `platform`（rootless podman）**，不是登录账号/root。查状态/部署一律 `sudo -iu platform`，否则看到的是另一个空存储（像服务 down 了）。
- **版本 tag 已打**且 GHCR 构建完成（语义化 tag，见 §发布镜像）。
- **provider 切换**（改 `ANTHROPIC_BASE_URL` 或启 litellm 上游）时，新 host 已进 `public_whitelist`（否则 SDK 调用被 squid 拒，错误体经出口保护脱敏但根因没修）。

## 收尾

汇成一张清单，每项标 ✅通过 / ⚠️需人工确认 / ❌失败（附命令输出关键行）：

```
## Deploy Preflight — <本次发布简述>
自动项
  ✅ http-vs-squid: N passed
  ✅ unit suite: N passed
  ⚠️ squid/doc 同步: 本次新增 X.example.com 调用 → 确认已补 §1.1 + squid.conf
人工硬要求（请逐条确认）
  ⚠️ L3 出口防火墙就位？
  ⚠️ 服务器 .env 有 API_AUTH_TOKEN + CORS_ALLOWED_ORIGINS？
  ⚠️ 用 platform 账号部署？
  ⚠️ 版本 tag 已打？
判定：<GO / NO-GO + 一句话理由>
```

有 ❌ 一律 NO-GO。全 ✅ / ⚠️ 时给 GO，但把 ⚠️ 留给用户拍板。然后停手——是否真的部署由用户决定。
