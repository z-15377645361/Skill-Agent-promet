# datavibe-backend Deployment

Podman 容器化，单 worker 单 replica。线上 `https://datavibe.aquria.cn/be/`。架构性内容（数据所有权、为什么单 worker、SQLite 选择）见 [`ARCHITECTURE.md`](ARCHITECTURE.md)。

## 发布镜像（GHCR）

`.github/workflows/docker-release.yml` 在 workflow 内声明 `permissions: packages: write`，用 `secrets.GITHUB_TOKEN` 登录 GHCR — 不需要额外配 PAT secret。

```bash
# 1. 本地打 tag（语义化版本）
git tag v1.2.3
git push origin v1.2.3

# 2. GitHub Actions 自动构建并推送：
#    ghcr.io/ys-insight/datavibe-backend:v1.2.3
#    ghcr.io/ys-insight/datavibe-backend:latest
```

服务器首次拉取需要先 `podman login ghcr.io`，用一个**只读** PAT（GitHub → Settings → Developer settings → Personal access tokens → classic，勾 `read:packages`）：

```bash
echo 'ghp_xxxxxxxx' | podman login ghcr.io -u <github-username> --password-stdin
```

凭据存在 `~/.config/containers/auth.json`，PAT 过期前都有效。CI/GHCR 失效时退回到 `scripts/local_build_upload.sh`（buildx + scp tar 路径）。

### 查看运行中容器的镜像版本

镜像由 CI 注入 OCI 标准 label（`Dockerfile` 的 `ARG VERSION/REVISION/CREATED` + workflow 的 `--build-arg`），读出来即可：

```bash
# 快看：容器名 + image tag
podman ps --format 'table {{.Names}}\t{{.Image}}'

# 准：从 label 读 git tag / commit / 构建时间
podman inspect datavibe-backend \
  --format '{{index .Labels "org.opencontainers.image.version"}} {{index .Labels "org.opencontainers.image.revision"}} {{index .Labels "org.opencontainers.image.created"}}'
# 输出: v1.2.3 6ea7dd5... 2026-05-23T03:32:00Z

# image 是 :latest 时，对账 GHCR 上具体哪个 tag —— 取 digest 反查
podman inspect datavibe-backend --format '{{.ImageDigest}}'
# 输出: sha256:abc123...
# 然后翻 https://github.com/orgs/YS-Insight/packages 找匹配 digest 的 tag
```

本地 dev build 没传 `--build-arg` 时 `version=dev` / `revision=unknown` —— 这就是"是 CI 镜像还是本地手搓"的判据。

## 部署命令

> **运行时账号坑**：线上 `datavibe-backend` 容器跑在 **`datavibe`** 用户的 rootless podman 下。`datavibe` 这个 ssh alias 登录进去是 **root**——直接 `ssh datavibe bash .../server_load_and_run.sh` 会把镜像 load 进 **root 的空存储**、起第二个容器，真容器仍跑旧镜像（看起来"部署成功"实则没换）。所有**服务器侧**命令必须 `sudo -iu datavibe`。查状态同理：`ssh datavibe 'sudo -iu datavibe podman ps'`，直接 `podman ps` 看到的是 root 的空 podman。

```bash
# === 本地（构建 + 上传 tar，会自动 scp server_load_and_run.sh）===
bash scripts/local_build_upload.sh

# === 服务器侧：本地构建路径，必须切到 datavibe 运行时账号 ===
ssh datavibe 'sudo -iu datavibe bash -lc "cd /home/datavibe/svr/datavibe-backend && bash scripts/server_load_and_run.sh"'

# === 服务器侧：GHCR 镜像路径（推荐，tag release）===
ssh datavibe 'sudo -iu datavibe bash -lc "cd /home/datavibe/svr/datavibe-backend && VERSION=v1.2.3 bash scripts/server_deploy.sh"'
```

容器名、端口、挂载、健康检查、`--env-file` 注入都在脚本里——改细节直接读脚本。SDK 也在 build 阶段由 `scripts/install_private.sh` 按 `private-packages.txt` 锁版本装好。

## `.env` 配置

下面是操作员**必须自己填**的（缺/错会拒启动）。完整变量参考 `.env.example`。

| Env | 值 |
|---|---|
| `AGENT_PLATFORM_URL` | 平台 http(s) URL |
| `DATAVIBE_DB` | `/app/data/datavibe.db` |
| `CORS_ALLOWED_ORIGINS` | `https://datavibe.aquria.cn` |
| `ROOT_PATH` | `/be` |
| `SSO_BASE_URL` / `SSO_CLIENT_ID` / `SSO_CLIENT_SECRET` / `SSO_AUTHORIZATION_ENDPOINT` | SSO 管理员下发 |
| `SSO_REDIRECT_URI` | `https://datavibe.aquria.cn/be/sso/auth/callback`（与 SSO 注册一致） |
| `SSO_POST_LOGIN_URL` | `https://datavibe.aquria.cn/fe/` 或具体前端落地 URL |
| `SSO_COOKIE_SECURE` | `true` |

`SSO_DEV_FAKE_USER_ID` 必须为 `0` 或不设——非零会整体绕过鉴权。

**可选 — 账号白名单**：`ACCESS_WHITELIST_USER_IDS` 不设/留空时功能关闭（所有已登录用户可用，默认行为）。设为逗号分隔的 SSO `user_id`（如 `1001,1002`）后，只有名单内账号能用功能接口（`/api/sessions`、`/messages`、resources、share、SSE stream），其余返回 403；`/sso/auth/me` 不受限（非白名单用户仍能登录、看到自己身份）。填了非整数会拒启动（防止拼错导致名单变空、退化成全放行）。

## SSO 管理员协调（每个环境一次）

向 SSO 管理员申请：

- `client_id` / `client_secret`
- 注册 `redirect_uri` —— 精确 `https://datavibe.aquria.cn/be/sso/auth/callback`
- 级联登出场景：注册 `https://datavibe.aquria.cn/be/sso/auth/logout-all/callback`

## 反向代理（nginx）

前端 `/fe/`、后端 `/be/` 同域。SSE 必须关 buffering。

```nginx
location /be/ {
    proxy_pass http://datavibe-backend/;     # 末尾斜杠剥掉 /be
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header X-Forwarded-Host $host;
    proxy_set_header X-Forwarded-Prefix /be;
    proxy_cookie_path / /be/;                # cookie 限定到 /be/

    proxy_buffering off;
    proxy_cache off;
    chunked_transfer_encoding on;
    proxy_read_timeout 3600s;                # 单 turn 最长可达 ~20 分钟
}
location = /be { return 301 /be/; }
```

## Smoke test

```bash
curl -fsS https://datavibe.aquria.cn/be/health           # {"status":"ok"}
curl -fsS https://datavibe.aquria.cn/be/ready            # sqlite ok
curl -fsS -o /dev/null -w '%{http_code}\n' \
    https://datavibe.aquria.cn/be/api/sessions           # 401（无 cookie）
```

浏览器：访问 `https://datavibe.aquria.cn/be/sso/auth/login` → 完成 SSO → 落到 `SSO_POST_LOGIN_URL`，cookie 已设；之后 `GET /be/api/sessions` 返回 `{"sessions":[],"next_cursor":null}`。

**常见失败**：

- SSO 报"无效 redirect_uri" → 注册的 URL 与 `SSO_REDIRECT_URI` 不一致
- 容器启动即退 `Datavibe backend cannot start — configuration errors:` → env 缺漏，日志会列所有缺失项
- SSE 连得上但收不到事件 → 跑了多 worker / 多 replica，或反向代理 buffering 没关
- 重启后会话不见 → DB 或 WAL 旁路在 tmpfs / 临时盘

## 运行时排查

```bash
podman logs --tail 100 -f datavibe-backend

# env（容器内才是真理）
podman exec datavibe-backend printenv | grep -E '^(DATAVIBE|SSO|AGENT|CORS|ROOT_PATH)'

# 从容器视角测上游可达性
podman exec -i datavibe-backend python3 - <<'PY'
import os, urllib.request
url = os.environ['AGENT_PLATFORM_URL'].rstrip('/') + '/'
try:
    r = urllib.request.urlopen(url, timeout=3)
    print('OK', r.status, url)
except Exception as e:
    print('FAIL', type(e).__name__, e, url)
PY

# 磁盘
podman exec datavibe-backend ls -la /app/data /app/data/results
```

## 回滚

回上一个 GHCR tag：

```bash
ssh ${REMOTE_HOST}
cd ${REMOTE_DIR}
VERSION=v1.2.2 bash ./scripts/server_deploy.sh
```

`server_deploy.sh` 会 `podman pull ghcr.io/.../datavibe-backend:v1.2.2` 替换容器；`datavibe.db` / `logs/` / `results/` 是宿主机挂载，**不会被覆盖**。`.env` 也不动 —— 如果回滚那个版本需要不同 env，先改 `.env` 再跑。

挑 tag 用 `git tag --sort=-creatordate | head` 或翻 GHCR Packages 页 (`https://github.com/orgs/YS-Insight/packages`)。

如果 GHCR pull 不通 → fallback 到 tar：本地 `git checkout v1.2.2 && bash scripts/local_build_upload.sh`，服务器 `ssh datavibe 'sudo -iu datavibe bash -lc "cd /home/datavibe/svr/datavibe-backend && bash scripts/server_load_and_run.sh"'`（运行时账号见上「部署命令」开头的坑）。

## 配置参考

操作员关心的 env 列在这里。完整字段（含调试 / 内部超时等）见 `.env.example`。

### 必填（缺/错会拒启动）

| 变量 | 值 / 说明 |
|------|----------|
| `AGENT_PLATFORM_URL` | 平台 http(s) URL |
| `DATAVIBE_DB` | `/app/datavibe.db`（容器内路径；宿主机挂载在 `${REMOTE_DIR}/datavibe.db`） |
| `DATAVIBE_RESULTS_DIR` | `results` 或绝对路径；必须与 DB 同生命周期 |
| `CORS_ALLOWED_ORIGINS` | `https://datavibe.aquria.cn` 等；逗号分隔 |
| `ROOT_PATH` | `/be`（path-prefixed 部署）；root mount 留空 |
| `SSO_BASE_URL` / `SSO_CLIENT_ID` / `SSO_CLIENT_SECRET` | SSO 管理员下发 |
| `SSO_AUTHORIZATION_ENDPOINT` | 例：`https://<sso-host>/oauth2/authorize` |
| `SSO_REDIRECT_URI` | 必须**精确**匹配 SSO 注册（如 `https://datavibe.aquria.cn/be/sso/auth/callback`） |
| `SSO_POST_LOGIN_URL` | 登录完成后落地 URL（前端入口） |
| `SSO_COOKIE_SECURE` | 生产 `true`；HTTP localhost dev 可 `false` |

`SSO_DEV_FAKE_USER_ID` 必须 `0` 或不设 —— 非零会整体绕过鉴权。

### 可选

| 变量 | 默认 | 说明 |
|------|------|------|
| `DATAVIBE_PORT` | `8001` | 容器内监听端口 |
| `AGENT_PLATFORM_API_KEY` | — | 平台启用 auth 时必填 |
| `CSRF_ALLOWED_ORIGINS` | `CORS_ALLOWED_ORIGINS` | 仅在读/写规则不同时显式区分 |
| `SSO_LOGOUT_ALL_CALLBACK_URL` | — | 级联登出场景才需要 |
| `SSO_PERMS_KEY` | `perms` | introspection payload 中的权限字段名 |
| `SSO_HTTP_TIMEOUT` | `30` | SSO 上游 HTTP 超时（秒）|
| `SSO_DEFAULT_TENANT_ID` | — | 多租户硬编码时用；真实 SSO 流程从 inspect_token 取 |
| `DATAVIBE_RATE_LIMIT_PER_MIN` | `10` | `POST /api/sessions/{id}/messages` 60s 滑窗；`0` 关闭（footgun） |
| `DATAVIBE_LOG_FORMAT` | `text` | 生产改 `json` 便于 Loki / CloudWatch 索引 |
| `DATAVIBE_LOG_LEVEL` | `INFO` | 调试时 `DEBUG`；第三方 logger 仍固定 WARNING |
| `DATAVIBE_LOG_DIR` | `logs` | 留空 = 仅 stdout（适合容器化日志收集） |
