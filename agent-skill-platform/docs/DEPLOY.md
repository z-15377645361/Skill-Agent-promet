# 部署操作手册

日常 deploy / 重启 / 改白名单都在这。

- **新机器 / 迁机器 / 升级 podman / 配镜像源** → 见 [`DEPLOY-env.md`](DEPLOY-env.md)（一次性设置，平时不会再翻）
- **为什么是这套设计 / 数据流 / 已知缺口** → 见 [`DEPLOY-topology.md`](DEPLOY-topology.md)

部署链路：

```
本地: scripts/local_build_upload.sh    （buildx + scp）
       │
       ▼
服务器: scripts/server_load_and_run.sh  （podman load + 启 squid + 启 app + 自检）
```

`squid` 是 egress proxy，强制所有出网走白名单——所以**新增 skill 带 HTTP 调用时，必须先更新白名单，否则部署后该调用会被静默拒绝（squid 返回 403）**。

> **两条部署路必须保持对齐（硬约束）**：本地路 `server_load_and_run.sh`（`podman load` tar）和 GHCR 路 `server_deploy.sh`（`podman pull`，见 §4.1）**共用 `scripts/_deploy_common.sh`**——squid / litellm / app `podman run` / VERSION 写入 / health+egress 自检全在那一份里。两个入口脚本只保留"取镜像方式"的差异（`podman load` vs `podman pull` + 镜像引用），其余按相同顺序调用 `dc_*` 函数。**改部署行为只改 `_deploy_common.sh`，不要在入口脚本里加 `podman run` 或新步骤**（历史上 litellm 块、VERSION 写入只加在本地路，导致 GHCR 路会漏起网关）。`tests/unit/test_deploy_scripts_aligned.py` 机械锁死这条：两入口 source 同一公共文件、`dc_*` 调用序列一致、入口无 `podman run`——漂移即 pre-commit 红灯。新增部署步骤后该测试报哪条违反 + 怎么修。`local_build_upload.sh` 必须同时上传 `_deploy_common.sh`（本地路 source 依赖它）。

> 前置：podman ≥ 4.0、`platform` 用户的 `~/.config/containers/containers.conf` 已 pin `network_backend = "netavark"`、`.env` 已经在 `/home/platform/svr/agent-skill-platform/` 上。新机器先走 `DEPLOY-env.md`。

---

## 发布镜像（GHCR）

`.github/workflows/docker-release.yml` 在 workflow 内声明 `permissions: packages: write`，用 `secrets.GITHUB_TOKEN` 登录 GHCR — 不需要额外配 PAT secret。

```bash
# 1. 本地打 tag（语义化版本）
git tag v1.2.3
git push origin v1.2.3

# 2. GitHub Actions 自动构建并推送：
#    ghcr.io/ys-insight/agent-skill-platform:v1.2.3
#    ghcr.io/ys-insight/agent-skill-platform:latest
```

服务器拉取需要先 `podman login ghcr.io`（一次性）—— 用一个**只读** PAT（GitHub → Settings → Developer settings → Personal access tokens → classic，勾 `read:packages`）：

```bash
echo 'ghp_xxxxxxxx' | podman login ghcr.io -u <github-username> --password-stdin
```

凭据存在 `~/.config/containers/auth.json`，PAT 过期前都有效。生产部署用 `scripts/server_deploy.sh`（GHCR pull 路径，见下 §2）；CI/GHCR 失效时退回到 `scripts/local_build_upload.sh`（buildx + scp tar 路径）。

应急手动构建：

```bash
docker buildx build --platform linux/amd64 \
  -t ghcr.io/ys-insight/agent-skill-platform:latest . --push
```

### 查看运行中容器的镜像版本

最快:`cat ${REMOTE_DIR}/VERSION`——`scripts/server_load_and_run.sh` 在加载 image 时从镜像里抽出 `/app/VERSION`(`local_build_upload.sh` 打包前 `git describe` + commit SHA + 时间戳写入)落到项目目录,无需 podman 命令。

```bash
cat /home/platform/svr/agent-skill-platform/VERSION
# 输出三行(自描述):
#   version: v1.2.3-5-g0393174
#   commit:  0393174abc...full SHA
#   built:   2026-05-28T12:45:39Z
```

`version` 字段含义(`git describe` 标准格式):

| 形态 | 含义 |
|---|---|
| `v1.2.3` | 恰好打在 tag 上——干净 release |
| `v1.2.3-5-g0393174` | tag `v1.2.3` 之后第 5 个 commit,SHA 是 `0393174`(`g` = "git" 前缀,标准 `git describe` 输出) |
| `v1.2.3-5-g0393174-dirty` | 打包时本地有未提交改动——**非 reproducible**,排查问题优先怀疑 |
| `0393174` | 仓库无 tag,fallback 到 short SHA |
| `dev` | 打包时 git 不可用的 fallback(不应该在生产看到) |

OCI 标准 label 是同一信息的权威源(podman inspect 读得到),`VERSION` 文件是给操作员的 shortcut:

```bash
# 快看：容器名 + image tag
podman ps --format 'table {{.Names}}\t{{.Image}}'

# 准：从 label 读 git tag / commit / 构建时间
podman inspect agent-skill-platform \
  --format '{{index .Labels "org.opencontainers.image.version"}} {{index .Labels "org.opencontainers.image.revision"}} {{index .Labels "org.opencontainers.image.created"}}'
# 输出: v1.2.3 6ea7dd5... 2026-05-23T03:32:00Z

# image 是 :latest 时，对账 GHCR 上具体哪个 tag —— 取 digest 反查
podman inspect agent-skill-platform --format '{{.ImageDigest}}'
# 输出: sha256:abc123...
# 然后翻 https://github.com/orgs/YS-Insight/packages 找匹配 digest 的 tag
```

本地 dev build 没传 `--build-arg` 时 `version=dev` / `revision=unknown` —— 这就是"是 CI 镜像还是本地手搓"的判据。`local_build_upload.sh` 已自动走 `git describe`,所以本地 ship 出去的也带版本(`-dirty` 后缀标识未 commit 改动)。

---

## 1. 白名单（更新频率最高）

### 1.1 当前清单

| 目标 | 用途 | 来源 |
|---------|------|-----|
| `api.anthropic.com` | 主 LLM | `claude-agent-sdk` bundled CLI |
| `api.minimaxi.com` | 备用摘要模型（`SUMMARY_MODEL=minimax` 时）| `src/api/chat/summary.py` |
| `dashscope.aliyuncs.com` | 阿里百炼联网搜索后端 | `src/mcp_servers/online_search.py` |
| `host.containers.internal:9000` | YS 知识库（同宿主机部署）| `src/mcp_servers/knowledge_qa.py`，`.env: YSINSIGHT_KNOWLEDGE_QA_URL` |
| `restapi.amap.com` | 高德路径规划（通勤圈可达性）+ POI 检索（Step 2 板块 POI 底表）| `src/mcp_servers/amap.py`（`commute_reachability` + `poi_search`），`.env: AMAP_WEBSERVICE_KEY` |

> **注**：`online_search.py` 还实现了 `www.bing.com` 作为 dashscope 失败时的 fallback；当前 `deploy/squid.conf` 中已注释（attack surface trade-off）。需要恢复 fallback resilience → 取消那行注释 + 在本表追加一行。

> **切换 model provider**（改 `ANTHROPIC_BASE_URL` 指向新 host，如 anthropic → kimi / minimax / 自建 gateway）**必须**同步把新 host 加进 `public_whitelist`，否则 SDK 调用会被 squid 静默拒绝，返回的 HTML 错误体会通过 `ResultMessage.result` 走到 client（已有 `security.upstream_errors.classify_upstream_error` 做出口保护，把 squid 签名替换成安全文案 + 进 audit，但**不是修复手段**——根因仍是 squid 没放行）。流程同 §1.2。
>
> `scripts/server_load_and_run.sh` 的 egress 自检会读 `.env` 里 `ANTHROPIC_BASE_URL` 决定探什么 host，所以**忘加白名单 → 部署脚本直接 `exit 1`**，不需要手动再跑别的命令。失败时输出会带 `${URL} unreachable — check deploy/squid.conf` 提示。
>
> **启用 litellm 网关（per-project）时**：被路由到网关的项目，其 LLM 公网出口变成 litellm→上游（`dashscope` 默认，已在白名单）；新增上游时把 `deploy/litellm.config.yaml` 里该上游的 `api_base` host 加进 `public_whitelist`。路由是 per-project 的（不是全局改 `ANTHROPIC_BASE_URL`），详见 §6。

### 1.2 加一个新域名

1. 编辑 `deploy/squid.conf`，在 `public_whitelist` 段追加：

   ```
   acl public_whitelist dstdomain your-new-host.example
   ```

   **必须精确匹配**——别用通配 `.example.com`，typo-squat（`example.com.evil.example`）后缀匹配会命中。

2. 在本文 §1.1 表格追加一行（来源列要指向具体的源文件）。
3. 走 [§2 完整部署](#2-完整部署流程) 即可，conf hash 变化会自动触发 squid 重启。

### 1.3 加一个新的宿主机端口

如果新的宿主机服务监听非 9000 端口：

1. `deploy/squid.conf` 的 `Safe_ports` 加上新端口
2. 把 `acl host_port_9000 port 9000` 改成 `acl host_ports port 9000 NEW`（注意 ACL 名换了的话，下面 `http_access allow host_internal host_ports` 也要同步）

---

## 2. 完整部署流程

```bash
# === 本地 ===
./scripts/local_build_upload.sh
# 这一步会 buildx + scp 镜像 + scp deploy/squid.conf 到服务器

# === 服务器（必须切到 platform 运行时账号；登录账号没配镜像源，squid 拉镜像会 docker.io 超时）===
ssh ${REMOTE_HOST}
sudo -iu platform bash -lc "cd ${REMOTE_DIR} && bash scripts/server_load_and_run.sh"
```

> **账号坑**：运行时三容器（`skill-squid` / `skill-litellm` / `agent-skill-platform`）都在 **`platform`** rootless podman 下。直接以登录账号 `ssh ${REMOTE_HOST}` 跑 `podman ps` 看到的是另一个空存储（像是服务 down 了，其实没有）——查状态 / 部署一律 `sudo -iu platform`。

`server_load_and_run.sh` 自动跑：

1. Squid：`conf hash` 没变就复用；变了才 `rm -f` + 重启
2. App：tear down 旧容器，重启接代理
3. Health check：`/health` 必须 200
4. Egress 自检：
   - `https://api.anthropic.com` 非 000（白名单 CONNECT 通）
   - `http://example.com` 必须 403（非白名单被 squid 拒）

任一失败 → `exit 1`，最后会自动 dump `podman logs --tail 30 skill-squid` 给你排查。

成功标志（末尾输出）：

```
whitelist (https://api.anthropic.com): HTTP 403   (expect non-000)
blocked   (http://example.com):        HTTP 403   (expect 403)
Egress proxy:        PASS
```

> whitelist 那行的具体状态码取决于 anthropic 对未鉴权探针的反应（实测 2026-05 是 403，过去见过 401、404）。任何非 000 都算 PASS——能拿到 HTTP 层响应就说明 CONNECT tunneling 整链路通了。

---

## 3. 自检失败：症状 → 原因 → 排查

| 自检失败现象 | 可能原因 | 排查命令 |
|---|---|---|
| `whitelist HTTP 000` | squid 没起来 / app→squid TCP 不通 / TLS 握手超时（极少；调大 `--max-time`/`timeout` 重试） | `podman ps --filter name=skill-squid` + `podman logs skill-squid` + `podman exec agent-skill-platform getent hosts skill-squid` |
| `blocked HTTP 000` | app 没走 proxy（HTTPS_PROXY 没生效，比如某个 HTTP client 不读 env） | `podman exec agent-skill-platform env \| grep -i proxy`，再看 app 用的 HTTP client 是否尊重 env |
| `blocked HTTP 200` | squid ACL 顺序错了 / 没 `deny all` 兜底 | `podman exec skill-squid cat /etc/squid/squid.conf` |
| 白名单域名应通但拿到 `HTTP 4xx`（且非 401/403） | 域名拼写错了 / squid.conf 没更新 / 上游真的返回 4xx | `podman exec skill-squid grep dstdomain /etc/squid/squid.conf` + `podman logs --tail 5 skill-squid`（看 TCP_DENIED 还是 TCP_TUNNEL）|
| Health check FAIL | app 启动失败 | `podman logs --tail 80 agent-skill-platform` |

---

## 4. 回滚 / 逃生口

两类回滚场景：**版本回滚**（新 tag 上线后行为异常，退回前一个 tag）vs **架构逃生口**（squid 路径本身崩了）。优先用前者。

### 4.1 版本回滚（回上一个 GHCR tag）

```bash
ssh ${REMOTE_HOST}
cd ${REMOTE_DIR}
VERSION=v1.2.2 bash ./scripts/server_deploy.sh
```

`server_deploy.sh` 会 `podman pull ghcr.io/.../agent-skill-platform:v1.2.2` 替换容器，并保留 squid + 现网拓扑（白名单不动）。`.env` 也不动 —— 如果回滚那个版本需要不同 env，先改 `.env` 再跑。

> **优雅停机**：换容器走 `podman stop -t $APP_STOP_TIMEOUT`（默认 30s）发 SIGTERM，给 uvicorn 跑完 ASGI lifespan shutdown（清掉 `claude` CLI 子进程不留孤儿）再 SIGKILL，而非旧版的 `rm -f -t 0` 立即强杀（见 [`docs/91 §16.5`](91.design-rationale.md)）。两个部署脚本（`server_load_and_run.sh` / `server_deploy.sh`）+ `podman run --stop-timeout` 都用同一个 `APP_STOP_TIMEOUT` env，需要更长 drain 预算时覆盖它即可。长任务（datavibe/pptx 单轮可达分钟级）的"在跑轮次"被这个预算截断时**不会丢**：关停 drain 先把在飞 turn 批量标 `interrupted_resumable` 再断连，下次启动 `reconcile_orphaned_turns` + `resume_orphaned_turns` 用 `resume=sdk_session_id` 自动续跑（异步 + 流式都续，业务方继续 poll 即无缝拿结果）——契约见 [`docs/06 §8.5`](06.api-integration-guide.md)，机制见 [`docs/05`](05.api-runtime-protocol.md)。

挑 tag 用 `git tag --sort=-creatordate | head` 看最近的版本，或者翻 GHCR Packages 页 (`https://github.com/orgs/YS-Insight/packages`) 找已发布的 tag。

如果 GHCR pull 慢/不通 → fallback 到 tar 路径：本地 `git checkout v1.2.2 && ./scripts/local_build_upload.sh`，服务器 `bash ./server_load_and_run.sh`。

### 4.2 紧急逃生口（绕过 squid）

如果 squid 路径出问题需要紧急回滚到旧架构：

```bash
SKIP_EGRESS_PROXY=1 bash ./server_load_and_run.sh
```

效果：app 重新挂回 podman 默认网络 + `--add-host`，直接出公网，不经 squid。squid 容器保留不动。

**仅用作紧急回滚**——切回之后 in-band 防御缺位，攻击面回到 squid 上线之前的状态。问题修好后立刻：

```bash
unset SKIP_EGRESS_PROXY
bash ./server_load_and_run.sh
```

---

## 5. 升级 squid 镜像（digest pin）

`server_load_and_run.sh` 把 `SQUID_IMAGE` 固定到了具体的 manifest list digest，**不会被动 follow `:latest`**——这是有意的：CVE / patch 升级时机由 ops 决定，不被 Docker Hub 哪天偷偷换 tag 牵着走。

升级步骤：

```bash
# 1. 本地拉一次 latest，拿到新 digest（任何 arch 都行，manifest list digest 跨平台 portable）
docker pull ubuntu/squid:latest
docker inspect ubuntu/squid:latest --format '{{ index .RepoDigests 0 }}'
# 输出: ubuntu/squid@sha256:NEW_DIGEST

# 2. 编辑 scripts/server_load_and_run.sh 的 SQUID_IMAGE 默认值
#    把旧 sha256:... 替换成新的

# 3. 上传 + 重新部署
./scripts/local_build_upload.sh
ssh ${REMOTE_HOST} bash ${REMOTE_DIR}/server_load_and_run.sh
# 注意：digest 变化等同于 conf hash 变化的效果——squid 容器会被 rm -f 后重启
```

**紧急 CVE 临时绕过**（不修改脚本，单次 override）：

```bash
SQUID_IMAGE='docker.io/ubuntu/squid@sha256:HOTFIX_DIGEST' \
  bash ${REMOTE_DIR}/server_load_and_run.sh
```

事后必须把修复 digest 写回脚本——否则下次部署又回到旧版本。

---

## 6. 手动验证（不依赖 server_load_and_run.sh 的自检）

需要 debug 时直接在服务器跑（全部以 `platform` 用户执行，rootless podman）。app 镜像是 `python:3.12-slim`，**不带 curl/nc/ping**，所有容器内探测都用 `python3` + stdlib：

```bash
# 1. squid 在不在跑
podman ps --filter name=skill-squid

# 2. app 容器的网络挂载（最硬的"是否走代理路径"判据——比 env 强，因为
#    env 是可设但可被代码忽略，network 是 podman 视角的事实）
podman inspect agent-skill-platform --format '{{.NetworkSettings.Networks}}'
# 默认模式期望: map[skill-app-net:0x...]                       ← 只挂 internal 网络
# SKIP_EGRESS_PROXY=1 时期望: map[podman:0x...]                ← 退化到默认 podman 桥接

# 3. app 容器环境变量是否注入
podman exec agent-skill-platform env | grep -iE 'proxy'
# 期望 HTTP_PROXY / HTTPS_PROXY = http://skill-squid:3128

# 4. 白名单 / 非白名单 / 内网兜底（探针用 python urllib，自动读 HTTP_PROXY env）。
#    timeout=8 跟 server_load_and_run.sh 自检对齐——TLS 握手经 squid 偶尔需要
#    5s 以上，timeout=5 会偶发 URLError。
PROBE='import urllib.request, urllib.error, sys
try:
    r = urllib.request.urlopen(sys.argv[1], timeout=8)
    print("HTTP", r.status)
except urllib.error.HTTPError as e:
    print("HTTP", e.code)              # squid 拒绝 HTTP / 上游返回非 2xx 都走这条
except Exception as e:
    print("000", type(e).__name__)     # TCP / CONNECT / TLS / DNS 失败统一映射 000
'
podman exec agent-skill-platform python3 -c "$PROBE" "https://api.anthropic.com/v1/"
# 期望: 非 000（拿到任何 HTTP 状态码都说明 CONNECT tunneling 通了；anthropic 没鉴权
# 时返回 401/403 都正常）

podman exec agent-skill-platform python3 -c "$PROBE" "http://example.com/"
# 期望: HTTP 403（squid in-band 拒绝非白名单 GET）

podman exec agent-skill-platform python3 -c "$PROBE" "http://169.254.169.254/"
# 期望: HTTP 403（云元数据 endpoint。app 走 HTTP_PROXY → squid 收到 GET，
# 不在 public_whitelist → http_access deny all → in-band 403。即便有 SSRF 也
# 出不了 squid 这道关）

# 5. squid log
podman logs --tail 20 skill-squid
# TCP_TUNNEL/200 = 白名单 CONNECT 通；TCP_DENIED/403 = 非白名单被拒；其他 ERR_* = 上游异常

# 6. 内核视角的路由表（终极事实）
podman exec agent-skill-platform python3 -c 'print(open("/proc/net/route").read())'
# 等价于 ip route。十六进制小端 + bitmask 字段——0000590A=10.89.0.0,
# 00FFFFFF=255.255.255.0, Flags 0001=U（本地直连，没 gateway）。netavark 的
# --internal 网络只写一行本地路由，没 default —— 跟 CNI 3.4.4 时代的行为不同。
# 默认模式期望: 只有 10.89.0.0/24 一行
# SKIP_EGRESS_PROXY=1 时: 多一行 default via 10.88.0.1（普通 podman 桥接出外网）

# 7. 容器名解析（netavark + aardvark-dns 提供）
podman exec agent-skill-platform getent hosts skill-squid
# 期望: 10.89.0.x  skill-squid.dns.podman   ← FQDN 是 aardvark 的命名习惯

# 8. 负载快照在跑 + 按 skill 归并是否正确（每 LOAD_SNAPSHOT_INTERVAL_S 秒一行，默认 60s）
podman exec agent-skill-platform sh -c "grep '\[load-snapshot\] ' logs/agent.log | tail -3"
# 期望: 至少一行全局快照（http=/cli_pool=/turns= 等字段齐全）

# 跑过至少一次带 KB/搜索的请求后，确认 per-skill 行的 skill 是真实 id 而非 unknown。
# kb=/search= 的 skill 归并依赖 MCP 工具回调里 current_session() contextvar 能拿到
# 请求的 session——若这里大面积显示 skill=unknown（且确有 KB/搜索流量），说明 contextvar
# 没传播到工具回调，需排查（gauge 仍全局可用，只是 per-skill 维度退化）。
podman exec agent-skill-platform sh -c "grep '\[load-snapshot-skill\]' logs/agent.log | grep -E 'kb=[1-9]|search=[1-9]' | tail -5"
# 期望: skill= 是 datavibe-orchestrator / ysinsight-* 等真实 id，不是 unknown
```

---

## 7. 常见坑

1. **改 `squid.conf` 必须重新走 `local_build_upload.sh`**——它通过 scp 到服务器，再由 `server_load_and_run.sh` 的 hash 比对触发重启。不能在服务器直接改文件——下次部署会被覆盖。
2. **dev / CI 不走 squid**——本地 `uvicorn` 是直连公网；只有 `server_load_and_run.sh` 链路上才有白名单。生产上线前必须在 staging 完整跑一次。
3. **白名单按域名精确匹配**：当前 `dstdomain api.anthropic.com` 不含子域。若上游某天改走 `console.anthropic.com` 类子域，需要显式列子域，或换成 `.anthropic.com` 通配（dstdomain 是后缀匹配，前导点是安全的）。**别用 `anthropic.com` 这种无点形式**——会被 typo-squat。
4. **`SKIP_EGRESS_PROXY=1` 切回去后立刻切回来**——别在生产留着这个 env 不管。

---

## 配置参考

操作员关心的 env 列在这里。完整字段（含调试 / 价格 / 模型 token 等深度调优）见 `.env.example` 与 `src/config.py` / `src/api/middleware.py`。

### 必填（缺会被 `STRICT_PRODUCTION_CHECK=1` 启动期拦下）

| 变量 | 说明 |
|------|------|
| `API_AUTH_TOKEN` | `/api/v1/*` 的 Bearer token；`/health` 不要 |
| `CORS_ALLOWED_ORIGINS` | 逗号分隔；**不接受 `*`** |
| `ANTHROPIC_API_KEY` 或 `ANTHROPIC_AUTH_TOKEN` | LLM 凭据；后者用于自建/兼容 gateway |
| `STRICT_PRODUCTION_CHECK` | `1` 时启动期校验上面两项 + 拒绝多 worker misconfig（见下）；生产强烈建议开 |

### 必避（多 worker 部署会被 `STRICT_PRODUCTION_CHECK=1` 拦下）

Platform **强制单进程**——in-memory 状态（SDK pool / inflight registry / async_status / streaming channels / load metrics）全是 module-level，多 worker 下每个进程各持一份，session 在 worker 1 创建后到 worker 2 续话会**静默**失败成"Session not found"（单 turn 内每个请求看起来都正常，只有跨 turn 才漏）。

| 变量 | 启动期检查 |
|------|------|
| `WEB_CONCURRENCY > 1` | strict mode 下 `raise RuntimeError` |
| `GUNICORN_CMD_ARGS` 含 `-w/--workers > 1` | strict mode 下 `raise RuntimeError` |
| `uvicorn --workers N` CLI flag | **检测不到**（在 worker 进程内拿不到原始 argv）——靠本文档约束 |

水平扩展请起多个独立 uvicorn 进程 + 负载均衡层做 sticky-session 路由（按 `platform_session_id` hash），不要在单进程内开 worker。

### LLM / 模型路由

| 变量 | 默认 | 说明 |
|------|------|------|
| `ANTHROPIC_BASE_URL` | — | 改 host 必须同步加 `deploy/squid.conf` 白名单 |
| `SUMMARY_MODEL` | — | clean summary 模型；空时复用主模型 |
| `SUMMARY_ENABLED` | `true` | 关掉就不跑 clean summary |
| `FALLBACK_MODEL` | — | 主模型失败时降级；空表示不降级 |
| `ENABLE_THINKING` | `adaptive` | `off` / `always` / `adaptive` |
| `ENABLE_THINKING_BUDGET` | `10000` | thinking token 上限 |

### 工具后端

| 变量 | 说明 |
|------|------|
| `DASHSCOPE_API_KEY` | 阿里百炼联网搜索；空则 `online_search` 不可用 |
| `ONLINE_SEARCH_BING_FALLBACK` | `true` 时 dashscope 失败回退 Bing（需 `www.bing.com` 在白名单） |
| `YSINSIGHT_KNOWLEDGE_QA_URL` / `_TOKEN` | YS 知识库 MCP；URL 必须在白名单 |
| `YSINSIGHT_KNOWLEDGE_QA_TIMEOUT` | KB 单次查询超时；默认 600s |

### 并发 / 限流 / 超时

| 变量 | 默认 | 说明 |
|------|------|------|
| `API_GLOBAL_CONCURRENCY` | `64` | 进程内并发上限（跨 session 的请求级）；超过 429 + `Retry-After` |
| `API_MAX_BODY_BYTES` | `1048576` | 请求体上限；超 413 |
| `API_QUEUE_RETRY_AFTER` | `30` | 429 返回的 `Retry-After` 秒数 |
| `RATE_LIMIT_STORAGE_URL` | — | redis URL；空则进程内（重启清零） |
| `MAX_TURNS` | `150` | 单 session 累计 turn 上限；resume 不重置 |
| `TOOL_DISPATCH_MAX_BATCH` | `16` | 单条 message 内并发工具调用的建议上限（prompt 建议值，非硬限）；天花板是 Anthropic 侧 rate limit / 输出 token，不是本后端 |
| `KB_MAX_PARALLEL` | `8` | KB 独立主题并行查询的建议上限（prompt 建议值）；直接压 KB 上游，按后端余量调 |
| `SEARCH_AGENT_THRESHOLD` | `10` | online_search 超过该 query 数改用 Agent 子代理（prompt 建议值） |
| `REQUEST_TIMEOUT_SECONDS` | `1800` | per-message idle timeout |
| `TOOL_RUNTIME_CEILING_SECONDS` | `3600` | 单工具调用最长执行时长 |
| `SESSION_TTL_HOURS` | `24` | session 过期；后台清理 |

### 反代 / 真实客户端 IP

平台用 `slowapi.get_remote_address` 做限流 key，它读 `request.client.host`——nginx 反代后这值永远是 nginx 自己的 IP，per-IP 限流退化为全局限流。修复靠 uvicorn 的 `--proxy-headers` + `--forwarded-allow-ips`：当请求 peer 在可信列表里时 uvicorn 自动用 `X-Forwarded-For` 改写 `scope["client"]`。

| 变量 | 默认 | 说明 |
|------|------|------|
| `FORWARDED_ALLOW_IPS` | `127.0.0.1` | 可信反代 IP/CIDR；`*` 不要写（任意客户端可伪造 IP） |

部署侧 checklist：

- nginx 必须 `proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;`（或者 `X-Real-IP $remote_addr;`，uvicorn 优先认 XFF）
- nginx 和 uvicorn 不在同一台 → 把 nginx 的实际 IP 写进 `FORWARDED_ALLOW_IPS`
- 容器化部署时 `FORWARDED_ALLOW_IPS` 的语义是"哪些 IP 我信"——nginx 容器在另一个 podman 网段就填那个网段的 IP，不是宿主机 IP

### 日志 / 审计

| 变量 | 默认 | 说明 |
|------|------|------|
| `LOG_LEVEL` | `INFO` | root logger 级别 |
| `LOG_DIR` | — | `agent.log` / `agent_audit.log` 输出目录；空则只 stdout |
| `AUDIT_LOG_BACKUP_DAYS` | `365` | audit log 保留天数 |
| `LOAD_SNAPSHOT_INTERVAL_S` | `60` | 周期 `[load-snapshot]` 负载快照间隔；调小抓更细尖峰、日志行更密。容量规划 grep 见 `93.logging.md §5` |
| `UVICORN_RELOAD` | `false` | 生产保持 `false` |

---

## 6. LiteLLM 协议网关（可选，OpenAI 兼容上游）

平台基于 Claude Agent SDK，讲 Anthropic `/v1/messages` 协议。要把 LLM 换成 **OpenAI 协议的上游**（如 qwen via DashScope compatible-mode、DeepSeek、OpenRouter），在中间插一个 **LiteLLM 协议网关**做翻译，**不改平台代码**，只动部署。**路由是 per-project 的**——按 `metadata.toml` 的 `[project.X] upstream` 逐项目决定走不走网关（§6.6），不配 `upstream` 的项目仍走原生 Anthropic；sidecar 由 `deploy/litellm.env` 是否存在自动拉起（`USE_LITELLM=1`/`0` 可强制）。

> ⚠️ LiteLLM **不是** squid 的替代。squid 仍是唯一 egress 防火墙；LiteLLM 只是 app 与上游之间多插的一跳翻译网关。

### 6.1 拓扑

```
app 容器  ──Anthropic /v1/messages──▶  skill-litellm:4000  ──OpenAI /chat/completions──▶  squid  ──▶  上游(dashscope…)
(NO_PROXY 含 skill-litellm,             (sidecar,                (HTTPS_PROXY=squid,                 (public_whitelist
 app→litellm 直连不绕 squid)             不发布端口到宿主机)        出口仍受 squid 白名单约束)            已含 dashscope)
```

关键不变量:**litellm 的上游出口仍过 squid**——OpenAI 协议这条公网出口没绕过 egress 防火墙。`:4000` 不发布到宿主机，只有同网络的 app 能访问。图里只画了"走网关"的项目;未配 `upstream` 的项目仍直连默认 Anthropic（§4.1 风格的 squid 直出），不经 litellm。

### 6.2 文件 + 两个 `.env` 的分工

| 文件 | 作用 |
|------|------|
| `deploy/litellm.config.yaml` | 网关配置：每个 OpenAI 协议上游一条 `model_name`，按请求 model 名路由；含缓存审计回调（§6.7）|
| `deploy/cache_logger.py` | 缓存审计回调（`callbacks: cache_logger.handler`），挂 `/app/cache_logger.py`；每轮打 `[cache-audit]`（§6.7）|
| `deploy/litellm.env`（gitignore；模板 `.example`） | **网关侧**：各上游真实 key（`QWEN_API_KEY` 等），被 config.yaml 的 `os.environ/...` 读 |
| `<app>/.env` | **app 侧**：per-project profile `UPSTREAM_<LABEL>_BASE_URL/_AUTH/_MODEL` |
| `project_sources/metadata.toml` | `[project.X] upstream = "<label>"` 选 profile |
| `scripts/server_load_and_run.sh` | `litellm.env` 存在则拉 sidecar（`USE_LITELLM` 可覆盖）+ 改 app `NO_PROXY` + litellm 健康检查 + egress 自检 litellm→每个上游 |

**两个 `.env` 的 key 分工（最容易混）：**

| profile 类型 | 真实 key 放哪 | app `.env` 的 `_AUTH` |
|---|---|---|
| 经网关（OpenAI 协议，`base_url`=`skill-litellm:4000`） | `deploy/litellm.env`（`QWEN_API_KEY` 等） | `sk-noauth`（占位/网关 auth）；app 不持有真实 key |
| 直连（Anthropic 协议，`base_url` 指上游或留空） | app `.env` 的 `_AUTH` 本身 | 那家上游的真实 key（不经 litellm） |

### 6.3 启用步骤（per-project）

1. **`deploy/litellm.config.yaml`** 给目标上游加一条 `model_name`（仅 OpenAI 协议上游需要；直连 Anthropic 协议的上游跳过此步）。文件由 `local_build_upload.sh` 自动上传。
2. **服务器 `deploy/litellm.env`** 填该上游真实 key（`QWEN_API_KEY=...`）。
3. **app `.env`** 加 profile（label 是不透明 key、由你自取；这里用 realestate 实际用的 `azure`）：
   ```bash
   UPSTREAM_AZURE_BASE_URL=http://skill-litellm:4000
   UPSTREAM_AZURE_AUTH=sk-noauth
   UPSTREAM_AZURE_MODEL=gpt-5    # = litellm model_name
   ```
4. **`metadata.toml`** `[project.realestate] upstream = "azure"`（已配）。label = profile 的 `UPSTREAM_<LABEL>_` 中段（大写、`.`/`-`→`_`）。
5. 新上游 host 进 **`deploy/squid.conf`** 白名单（§1.2）。
6. 部署：`bash ./scripts/server_load_and_run.sh`。**网关启用自动识别**——第 2 步建好 `deploy/litellm.env` 后脚本自动拉 sidecar（无需 flag）；`USE_LITELLM=1`/`0` 可强制开/关。脚本会:① 起 litellm 后**轮询其容器状态 + `/health/liveliness`**(崩了/超时即 dump 日志 `exit 1`)→ ② app `/health` → ③ egress 自检(app→白名单 + 非白名单 403 + **litellm→每个上游经 squid 可达**)。任一不过 `exit 1`。

> 没有全局 `ANTHROPIC_BASE_URL=litellm` 那种"一刀切"——路由是 per-project 的（§6.6）。也没有 `LITELLM_MODEL` / `LITELLM_API_BASE` / `LITELLM_API_KEY`（旧单上游模型，已废）。

### 6.4 已知代价（迁移前必须接受）

- **prompt caching 仍工作（自动隐式），但可观测性需自建**（2026-05-28 实测纠正前述"失效"结论）:OpenAI 兼容上游(qwen/DashScope 等)**自动缓存**逐字节相同的 ≥1024 token 前缀——和 OpenAI 原生缓存同机制,无需 `cache_control`。`drop_params` 丢 `cache_control` 不影响(它本就是 Anthropic 字段,litellm 也不会转发给上游)。唯一抓手是前缀稳定(平台已满足)。**不能拿显式缓存**:实测 litellm 把 `cache_control` 从出向 body 剥掉。注意 **Anthropic `/v1/messages` 响应不回填 `cached_tokens`**,命中只能在 litellm 侧看:`deploy/cache_logger.py` 每轮打 `[cache-audit]`。详见 §6.7。
- **原生 server-side 工具失效**:Anthropic 的 `WebSearch`/`WebFetch` 经代理打到 OpenAI 上游不被执行；改用 in-process MCP（`mcp__online__search` 等，不走本网关，独立 key/出口）。
- **CSIP marker 命中率随复杂度下降**:换非 Claude 模型，`[STATE:]` marker 首发命中会掉、retry 增多（实测见 `worktree litellm-poc` 的 POC 记录）。

### 6.5 镜像 pin

`LITELLM_IMAGE` 默认 `ghcr.io/berriai/litellm:v1.86.1`。**生产应按 digest pin**（同 squid 思路）:`podman pull ghcr.io/berriai/litellm:v1.86.1` 后取 Digest 行替换。

### 6.6 按项目路由(per-project upstream)

`metadata.toml` 的 `[project.X] upstream = "<label>"` 让单个项目走指定上游;不填=全局默认。label 解析自 `.env`(key = label 大写、`.`→`_`,前缀 `UPSTREAM_`,后缀 `_BASE_URL`/`_AUTH`/`_MODEL`):

```bash
UPSTREAM_QWEN_BASE_URL=http://skill-litellm:4000   # 空=直连 SDK 默认
UPSTREAM_QWEN_AUTH=sk-noauth
UPSTREAM_QWEN_MODEL=qwen                            # = litellm model_name
```

- base_url 指 `skill-litellm:4000` → 走网关(litellm 按 `MODEL` 别名 fan-out);指别家 Anthropic 端点或留空 → 直连。
- 灰度:改一行 `upstream` + 重新部署。回滚:改回/删掉。互不影响其它项目。
- 新上游 host 记得进 `deploy/squid.conf` 白名单(§1.2)。
- label 用 `[a-z0-9._-]`(`.` 和 `-` 都映射成 `_` → env key,故 `qwen-max` 与 `qwen.max` 在 env 层同名,别这么取)。请求传了项目 `upstream_options` 外的 label → sync 报 400、stream 发 `invalid_upstream` 终态(都 fail-loud,不静默降级)。
- 设了 `upstream` 时,项目的 `model` 字段被 profile 的 `MODEL` 覆盖(失效);`fallback` 必须留空或与上游兼容,否则 SDK fallback 会把不兼容的模型名发给该上游而报错。

#### 完整示例:2 直连 + 2 网关

app `.env`(直连家 `_AUTH`=真实 key;网关家 `_AUTH`=占位,真实 key 在 litellm.env):
```bash
# 直连(Anthropic 协议端点)
UPSTREAM_CLAUDE_SONNET_BASE_URL=                       # 空=api.anthropic.com
UPSTREAM_CLAUDE_SONNET_AUTH=sk-ant-真实key
UPSTREAM_CLAUDE_SONNET_MODEL=claude-sonnet-4-6
UPSTREAM_MINIMAX_M1_BASE_URL=https://api.minimaxi.com/anthropic
UPSTREAM_MINIMAX_M1_AUTH=minimax-真实token
UPSTREAM_MINIMAX_M1_MODEL=MiniMax-M1
# 经 litellm 网关(OpenAI 协议)
UPSTREAM_QWEN_BASE_URL=http://skill-litellm:4000
UPSTREAM_QWEN_AUTH=sk-noauth
UPSTREAM_QWEN_MODEL=qwen
UPSTREAM_DEEPSEEK_BASE_URL=http://skill-litellm:4000
UPSTREAM_DEEPSEEK_AUTH=sk-noauth
UPSTREAM_DEEPSEEK_MODEL=deepseek
```
`deploy/litellm.env`(只网关家):`QWEN_API_KEY=...` / `DEEPSEEK_API_KEY=...`
`deploy/litellm.config.yaml`(网关两条 `model_name`):`qwen`→dashscope、`deepseek`→api.deepseek.com
`metadata.toml`:四个项目各 `upstream =` 上面四个 label 之一。
`deploy/squid.conf` 白名单:`api.anthropic.com` / `api.minimaxi.com` / `dashscope.aliyuncs.com` / `api.deepseek.com`(直连家 + 网关家的真实上游 host 都要在)。

走向:直连项目 app 直连对应端点(key 在 app .env);经网关项目 app→litellm:4000→(按 model 名)dashscope/deepseek(key 在 litellm.env)。

#### 按请求选模型(VIP 等)

调用方可在 **start 请求**带 `upstream`(干净 label),按用户身份选模型;`/chat` 不带,复用 session 在 start 时定下的 label。

- 项目须声明 `upstream_options`(白名单)——没声明则传 `upstream` 报 400。
- 传的 label 不在白名单 → **400 fail-loud**(不静默降级)。
- 模型在 start 定死、存 session,整个会话不变(与 SDK client pool 一致)。

```bash
# VIP 用 qwen-max,普通用默认(不传)
curl -X POST .../projects/realestate/conversations/<skill>/start \
  -d '{"topic":"…","upstream":"qwen-max"}'
```

### 6.7 Prompt caching + 缓存审计

经网关到 **OpenAI 兼容上游**(qwen/DashScope、DeepSeek、OpenAI)时,prompt caching 是**上游 provider 自动管的**——和 OpenAI 原生缓存一个机制,与 Anthropic 的 `cache_control` 无关:

- **自动、无需配置**:任何**逐字节相同**的前缀(≥1024 token)被自动复用,命中数报在 `usage.prompt_tokens_details.cached_tokens`。平台 ~30k 的 system prompt anchor 正是这种稳定前缀 → 免费命中。
- **唯一抓手 = 前缀稳定**(provider 无关,OpenAI/DeepSeek/qwen 一视同仁):静态内容(system prompt / 工具 / few-shot)在前、变动内容(用户轮)在后。平台已满足:anchor 是静态常量,marker reanchor 追加在 user/tool **尾部**,不破前缀。
- **不要加 `cache_control_injection_points`**(2026-05-28 实测纠正):litellm v1.86.1 在 `openai/` + `dashscope/` provider 前缀、以及 `supports_prompt_caching: true` 三种配置下,**都把 `cache_control` 从发往 dashscope 的出向 body 里剥掉**(抓 `--detailed_debug` 的 `POST Request Sent from LiteLLM` 段确认 body 无 `cache_control`)。它是 Anthropic 协议字段,对 OpenAI 协议上游空操作(被丢)甚至报错(OpenRouter 会 400)。所以经 litellm 这条路**只有自动隐式缓存**,DashScope 文档说的"显式缓存 10% 命中 / 5min 保证"拿不到。

> DashScope 缓存档位参考(隐式命中价 = 标准输入价 20%、不保证、内容 <256 token 不缓存;显式 10% / 5min 保证但**经 litellm 拿不到**)。实测 cached_tokens 随同前缀重发 0→1024/2048,1024 token 一块。

**可观测性缺口**:litellm 翻译回 Anthropic `/v1/messages` 响应时**不带 `cached_tokens`**(只有 `input_tokens`/`output_tokens`),所以平台侧 `[request-usage]` 看不到命中。命中只在 litellm 侧可见:

- **`deploy/cache_logger.py`**(`callbacks: cache_logger.handler`,容器挂 `/app/cache_logger.py`)每次 completion 打 `[cache-audit]`(model / prompt / cached / completion tokens + `cc_blocks`=入站 cache_control 块数,纯信息——litellm 随后会剥)+ `[cache-audit-usage]`(原始 usage)。
- 审查命中:`podman logs skill-litellm | grep cache-audit`,看暖轮 `cached_tokens` >0。
- 切任意 OpenAI 协议上游(DeepSeek/OpenAI 等)缓存都自动、审计 logger 通用,无任何 per-upstream 缓存配置。

> 本地复现/压测:`litellm-poc/`(gitignore,本地脚手架)有同款 `config.yaml` + `cache_logger.py` + `run.sh`,`./run.sh` 起 :4000;README「缓存验证」段有同前缀连发两次看 `cached_tokens` 的脚本。

---

## 7. MCP Gateway（Skill 作者调试用）

MCP Gateway（`src/gateway/`）把平台内置 MCP 工具服务以 streamable-http 暴露，供 skill 作者调用真实工具。接入流程见 [`docs/07.mcp-gateway-authoring-guide.md`](07.mcp-gateway-authoring-guide.md)。

**生产形态 = 挂载复用端口**：gateway 通过 `app.mount("/mcp", ...)` 挂进平台 API app，与平台**同进程同端口**对外，路径前缀 `/mcp/<server>`。无需单独起进程、无需单独开端口。安全模型（独立 gateway token 最小权限 / `/mcp` 绕过平台 auth / 并发隔离 / path 穿越防护）见 [`docs/92 §3.7`](92.security.md)。

### 7.1 启动

gateway **只有挂载这一种形态**(dev 与生产都复用平台端口)——随平台 app 一起启动,无独立命令、无独立端口/进程。只需配 token env：

| 环境变量 | 默认值 | 说明 |
|---------|--------|------|
| `GATEWAY_AUTH_TOKENS_FILE` | — | token 注册文件路径（与平台 API `API_AUTH_TOKENS_FILE` 同格式） |
| `GATEWAY_AUTH_TOKEN` | — | 单 token 模式（`GATEWAY_AUTH_TOKENS_FILE` 未设时生效） |

两个 token env 均未设置时 gateway 以**开放模式**（无鉴权）启动，仅本地 dev。**`/mcp` 绕过平台 API token gate(独立 gateway token 最小权限),所以生产必须设 gateway token**——`STRICT_PRODUCTION_CHECK=1` 时未设即启动报错。

**多作者(file 模式)**：在 `$REMOTE_DIR/gateway-tokens.toml` 放与 `tokens.toml` 同格式的文件(`[default]` / `[clients.*]`,每条 `name`+`token`),`.env` 设 `GATEWAY_AUTH_TOKENS_FILE=/app/gateway-tokens.toml`。`_deploy_common.sh` 检测到该文件即挂载到 `/app/gateway-tokens.toml`。⚠️ **设了 `GATEWAY_AUTH_TOKENS_FILE` 就必须保证该文件存在并被挂载**,否则 `load_gateway_tokens` 启动期 `TokenConfigError` fail-loud、容器起不来。**与 API tokens.toml 用不同文件**(同一文件会让平台 token 也能打 /mcp,破坏最小权限)。

### 7.2 出口（egress）

Gateway 出站流量与平台 app 容器完全相同：**受同一套 L3 出口防火墙约束，通过 squid 走 `public_whitelist`**。下列上游域名已在 §1.1 表格登记；gateway 复用这些条目，无需额外加白名单：

| 上游域名 | 来源服务 | §1.1 对应行 |
|---------|---------|-----------|
| `dashscope.aliyuncs.com` | `online` server（`src/mcp_servers/online_search.py`） | 已登记 |
| `restapi.amap.com` | `amap` server（`src/mcp_servers/amap.py`） | 已登记 |
| `YSINSIGHT_KNOWLEDGE_QA_URL` 所指 host | `knowledge_qa` server（`src/mcp_servers/knowledge_qa.py`） | 已登记 |

`figures` server 无外部 HTTP 出站（纯本地计算）。

### 7.3 入口（ingress）

`/mcp` 复用平台对外端口，可像平台 API 一样对公网暴露——保护靠 **gateway token 鉴权**（独立 token 集，最小权限），不依赖内网隔离。token 必须设（见 §7.1），否则 `/mcp` 裸奔（STRICT 检查会拦）。`/mcp` 已豁免平台全局并发 cap，作者的长连接不会 429 掉 `/api/v1`。dev 与生产同一形态,无独立端口。

**nginx 反代（生产实配，迁机/重建必带）**：本部署平台经 nginx 挂在 `datavibe.aquria.cn` 的 `/agent-platform/` 前缀下（`proxy_pass http://127.0.0.1:8000/;` 尾斜杠剥前缀）。`/mcp` 是 streamable-http（SSE + KB 单次可达 600s），通用 `/agent-platform/`（默认缓冲 + `proxy_read_timeout 60s`）会**掐断 KB 长查询**，故**必须**为 `/mcp` 单加一条更具体的 location（最长前缀优先命中）：

```nginx
# 放进 server { listen 443 ... server_name datavibe.aquria.cn; } 块内
location /agent-platform/mcp/ {
    proxy_pass http://127.0.0.1:8000/mcp/;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto https;
    proxy_set_header Authorization $http_authorization;   # gateway token 透传
    proxy_buffering off;                                   # SSE 不缓冲
    proxy_cache off;
    chunked_transfer_encoding on;
    proxy_connect_timeout 60s;
    proxy_send_timeout 600s;
    proxy_read_timeout 600s;                               # 容 KB 长查询
}
```
改后 `sudo nginx -t` 通过再 `sudo systemctl reload nginx`；验证 `curl -H "Authorization: Bearer <gw-token>" https://datavibe.aquria.cn/agent-platform/mcp/catalog` 返回四件套，且 `/fe/` `/be/` 等原站点不受影响。作者侧 `GATEWAY_URL=https://datavibe.aquria.cn/agent-platform/mcp`。

### 7.4 范围：gateway 四件套 + 本地 studio

gateway 托管四个需要服务端密钥/后端的 server：`online`/`amap`/`knowledge_qa`/`figures`。`html`/`pptx` 校验器无 secret、纯本地计算，已下放作者侧本地 studio（`packages/skill-report-validators`，作者机器上经 stdio 运行，按本地路径校验）——**不经 gateway，无新增 egress**。作者接入见 [`docs/07`](07.mcp-gateway-authoring-guide.md) §6。
