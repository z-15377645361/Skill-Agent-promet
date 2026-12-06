# Skill Hub 运维手册（Phase 0）

> 设计：`docs/2026-11-09-skill-hub-phase0-registry-design.md`
> 代码：`src/hub/`　部署：`Dockerfile.hub`、`deploy/skill-hub.compose.yml`
> 作用：把 `project_sources/skills/workflow/*` 变成可版本化分发的 registry；runtime 启动/轮询时按 `stable` 通道拉取。

---

## 1. 拓扑

| 组件 | 端口 | 说明 |
|---|---|---|
| Skill Hub | 8100 | 独立进程/容器；SQLite + 内容寻址 artifact |
| runtime（agent-skill-platform） | 8000 | 消费者；`SKILL_HUB_URL` 指向 Hub |

数据落盘：

```
var/hub/hub.db                      # skills / versions / channels / history / submissions / audit
var/hub/artifacts/<sha256>.tar.gz   # 不可变 artifact，只写不改
project_sources/skills/workflow/<name>/   # runtime 拉取落地处
project_sources/hub_bindings.json         # runtime 拉取后生成：skill → projects
```

---

## 2. 本地启动

```bash
# 1) 生成一次本地 token（写进 var/hub/hub.env）
mkdir -p var/hub
python -c "import secrets; print('HUB_READ_TOKEN=' + secrets.token_urlsafe(24)); print('HUB_WRITE_TOKEN=' + secrets.token_urlsafe(24))" > var/hub/hub.env
cat >> var/hub/hub.env <<'EOF'
HUB_PUBLIC_URL=http://127.0.0.1:8100
HUB_ALLOWED_CHANNELS=stable,staging
EOF

# 2) 启动
.venv/Scripts/python.exe scripts/start_hub.py
# → http://127.0.0.1:8100/health   http://127.0.0.1:8100/docs
```

`var/hub/` 与 `project_sources/hub_bindings.json` 已在 `.gitignore` 中。

容器方式：

```bash
docker build -f Dockerfile.hub -t skill-hub:0.1.0 .
HUB_PUBLIC_URL=http://127.0.0.1:8100 HUB_READ_TOKEN=... HUB_WRITE_TOKEN=... \
  docker compose -f deploy/skill-hub.compose.yml up -d
```

---

## 2.5 管理页 `/ui`

`http://127.0.0.1:8100/ui` 是一个自包含单文件页面（无构建、无 CDN、无外部请求），能力全部打到真实接口：

页面左侧是固定导航（概览 / 技能库 / 通道 / 上传版本 / 变更历史 / 连接设置），桌面端常驻，窄屏可抽屉式展开。

| 区域 | 操作 | 对应接口 |
|---|---|---|
| 连接设置 | 填 read/write token → 保存并连接（localStorage） | — |
| 概览 | 技能总数、通道指针、最近变更、项目覆盖 | 下方各 GET 接口 |
| 技能库 | 搜索 / namespace 筛选；点行打开版本抽屉 | `GET /api/v1/skills`、`/versions` |
| 版本抽屉 | 看状态、硬门结果、hash；发布 / 弃用 | `GET .../versions`、`POST .../deprecate` |
| 发布 | 选 channel + semver + projects → 设置指针 | `PUT /api/v1/channels/{ch}/entries/{ns}/{name}` |
| 通道 | 切换 stable/staging、看当前指针；「下线」 | `GET/DELETE /api/v1/channels/...` |
| 历史 | 指针变更、actor、reason | `GET /api/v1/channels/{ch}/history` |
| 上传 | tar.gz + semver + changelog → 硬门明细 | `POST /api/v1/skills/.../versions` |

### 本机免填 token（可选）

在 `var/hub/hub.env` 加一行：

```bash
HUB_UI_LOCAL_AUTOLOGIN=rw     # 0/空=关；r=只自动给 read；rw 或 1=read+write
```

重启 Hub 后，本机浏览器打开 `/ui` 会自动登录，右上角状态直接变「已连接」。

- 只对 **127.0.0.1 / ::1** 生效；页面运行时同源取一次 `GET /ui/session`（`Cache-Control: no-store`），token 不写进 HTML、不进访问日志。
- 语义是「本机浏览器免鉴权使用管理台」。本机进程本来就能读 `var/hub/hub.env`，所以不算实质扩权，但它确实降低了本机防护等级——非本机访问、或反代暴露到 0.0.0.0 时必须保持关闭。
- 关闭后，已经自动登录过的浏览器 localStorage 里仍有旧 token；清一下站点数据，或在「连接设置」里清除本地令牌即可。
- 已存 token 时不会覆盖用户手填的值（自动登录只在没有 token 时触发）。

打开方式（手动或脚本）：

```bash
.venv/Scripts/python.exe scripts/open_hub_ui.py
# token 从 var/hub/hub.env 读取，经 URL fragment 传入，页面读完立即从地址栏移除；
# fragment 不会进入 HTTP 请求或 Hub 访问日志。--print 会打印含 token 的完整链接（慎用）。
```

手动打开则需在左侧「连接设置」粘贴 `HUB_READ_TOKEN`（发布再填 `HUB_WRITE_TOKEN`）并点「保存并连接」；
未填时顶部状态、侧栏状态和概览引导条都会提示未连接，而不是空白表格。

要点：
- 页面本身**不含数据也不含 token**，所以 `GET /ui` 不需要鉴权；401 只可能出现在它发的 API 调用上。
- token 存在浏览器 `localStorage`（key `hub.read` / `hub.write`），换浏览器/隐私窗口需重填。
- 上传后是 `validated`，还需点「设置指针」才对外可见（两步是故意的：硬门与发布分离）。

## 3. 发布一个版本

```bash
HUB=http://127.0.0.1:8100
WT=$(.venv/Scripts/python.exe -c "print(open('var/hub/hub.env').read().split('HUB_WRITE_TOKEN=')[1].splitlines()[0])")

# 3.1 上传（失败会返回 422 + 脱敏的 check 报告）
curl -X POST "$HUB/api/v1/skills/ysinsight/my-skill/versions" \
  -H "Authorization: Bearer $WT" \
  -F "file=@my-skill-1.2.0.tar.gz" \
  -F "semver=1.2.0" -F "changelog=支持节奏选择"

# 3.2 把 channel 指针移到该版本，并声明它属于哪些 runtime 项目
curl -X PUT "$HUB/api/v1/channels/stable/entries/ysinsight/my-skill" \
  -H "Authorization: Bearer $WT" -H 'Content-Type: application/json' \
  -d '{"semver":"1.2.0","projects":["smart-voyage"],"reason":"release"}'
```

批量导入仓库存量 skill：

```bash
.venv/Scripts/python.exe scripts/hub_import_skills.py --dry-run
.venv/Scripts/python.exe scripts/hub_import_skills.py --token "$WT"
```

脚本按 `metadata.toml` 自动填 `projects`。

---

## 4. 回滚与下线

```bash
# 回滚 = 指针指回旧版本（历史可在 channel_history 查）
curl -X PUT "$HUB/api/v1/channels/stable/entries/ysinsight/my-skill" \
  -H "Authorization: Bearer $WT" -H 'Content-Type: application/json' \
  -d '{"semver":"1.1.0","projects":["smart-voyage"],"reason":"rollback"}'

# 下线（runtime 下次轮询仍会保留本地副本，直到有人清理；绑定额外删除）
curl -X DELETE "$HUB/api/v1/channels/stable/entries/ysinsight/my-skill" \
  -H "Authorization: Bearer $WT"

# 历史
curl "$HUB/api/v1/channels/stable/history" -H "Authorization: Bearer $RT"
```

版本本身不可变：同 semver 不同内容返回 409；发新内容必须升 semver。指向 `rejected` / `deprecated` 版本返回 409。

---

## 5. runtime 接入

`.env`（仓库根，已被 gitignore）：

```bash
SKILL_HUB_URL=http://127.0.0.1:8100
SKILL_HUB_TOKEN=<HUB_READ_TOKEN>
SKILL_HUB_CHANNEL=stable
SKILL_HUB_POLL_INTERVAL=300      # 0 = 只启动时拉一次
```

重启 runtime 后按日志判定：

| 日志 | 含义 |
|---|---|
| `[skill-hub-pull] installed skill=... hash=...` | 新装/更新成功 |
| `[skill-hub-pull] up-to-date skill=...` | hash 未变，跳过下载 |
| `[skill-hub-pull] skip unmanaged local skill=...` | 本地是仓库手写 skill（无 `.content_hash`）；默认不覆盖。确认要接管再加 `SKILL_HUB_TAKEOVER=1` |
| `[startup] skill-hub pull failed: ...` | Hub 不可达；服务照常启动（fail-soft） |
| `[hub-bindings] bind skills/workflow/<x> -> <project>` | 绑定生效（同时写进 `projects/<p>/.claude/skills/` 和 HTTP 白名单） |

绑定有两处消费方，缺一个都会「拉下来用不了」：
`generate_projects`（生成项目 skill 目录）与 `config.project_declares_skill`
（路由白名单，否则请求返回 400「未声明 skill」）。两者都读
`project_sources/hub_bindings.json`，由 `src/hub_bindings.py` 统一解析。

**绑定变更不触发项目再生成**：轮询只比 artifact hash。改了 channel 的 `projects` 后需要重启 runtime（或在下次有新内容时才会重新生成）。

---

## 6. 配置

| 变量 | 默认 | 说明 |
|---|---|---|
| `HUB_DB_PATH` | `var/hub/hub.db` | SQLite 路径 |
| `HUB_ARTIFACT_DIR` | `var/hub/artifacts` | 归档目录 |
| `HUB_PUBLIC_URL` | 空 → 用请求 Host | **必须与 runtime 的 `SKILL_HUB_URL` 同源**（scheme+host+port） |
| `HUB_READ_TOKEN` / `_FILE` | 空 | 空 = 只允许 localhost 读 |
| `HUB_WRITE_TOKEN` / `_FILE` | 空 | 空 = 写接口 503（不默认开发布面） |
| `HUB_MAX_ARTIFACT_BYTES` | 2097152 | 压缩后上限 |
| `HUB_MAX_UNPACKED_BYTES` | 33554432 | 解包后上限 |
| `HUB_MAX_ENTRIES` | 500 | 条目上限 |
| `HUB_ALLOWED_CHANNELS` | `stable,staging` | 其它 channel 一律 404 |
| `HUB_UI_LOCAL_AUTOLOGIN` | 空（关） | 本机免填 token：`r` 只给 read，`rw`/`1` 给 read+write；仅 127.0.0.1/::1 |

runtime 侧：`SKILL_HUB_URL` / `SKILL_HUB_TOKEN` / `SKILL_HUB_CHANNEL` / `SKILL_HUB_POLL_INTERVAL` / `SKILL_HUB_TAKEOVER`。

---

## 7. 故障排查

| 现象 | 原因 | 处理 |
|---|---|---|
| resolve 返回 `{"skills":{}}` | channel 上没有条目 | 检查 `PUT /channels/stable/entries/...` 是否成功 |
| 拉取日志出现 `unsafe artifact_url` | `HUB_PUBLIC_URL` 与 runtime 的 `SKILL_HUB_URL` host/port 不一致 | 两处改成同一个地址；容器内用服务名时两边都要用服务名 |
| 拉取日志出现 `hash mismatch ... discarding` | Hub 返回的字节与服务端记录的 hash 不符（磁盘损坏/手工改过 artifact） | 重新上传该版本；不要手改 `var/hub/artifacts` |
| 拉取日志出现 `skip unmanaged local skill` | 目标目录是仓库里手写的（没有 `.content_hash`） | 默认行为；确认要由 Hub 接管时设 `SKILL_HUB_TAKEOVER=1` |
| 新 skill 拉下来了但项目里没有 | `projects` 为空，或绑定项目不在 `metadata.toml`，或没重启 | 见 §5 的绑定说明；`generate_projects` 只认已定义项目 |
| 上传 422 `frontmatter.*` | SKILL.md frontmatter 不合规 | 按 `check id` 修；报告不回显 YAML 原文 |
| 上传 422 `archive.*` | tar.gz 结构不对（外层目录、`..`、symlink、超限） | 归档必须把 `SKILL.md` 放在根；用 `hub.artifacts.build_artifact` 重新打包 |
| 写接口 503 `write_disabled` | `HUB_WRITE_TOKEN` 未设 | 设置后重启 Hub |

---

## 8. 验收

```bash
# 单测（打包确定性、硬门、HTTP 契约、绑定桥、覆盖守卫）
.venv/Scripts/python.exe -m pytest tests/hub tests/unit/test_hub_bindings.py tests/unit/test_skill_hub_pull_guard.py -q

# A1–A13（A6 需真实 runtime，脚本会标 SKIP）
.venv/Scripts/python.exe scripts/hub_acceptance.py
```

A6（真实 skill 调用）手工步骤：

1. Hub 已发布若干 skill，runtime `.env` 配好 `SKILL_HUB_URL` / `SKILL_HUB_TOKEN`；
2. 重启 runtime，确认日志出现 `installed skill=...`；
3. `GET /api/v1/projects/<p>/conversations/<skill>/meta` 返回 200；
4. `POST .../conversations/<skill>/execute` → `GET /api/v1/sessions/<id>` 的 `total_tokens.total > 0`。

---

## 9. 已知限制（Phase 0）

- **无门户/无账号体系**：只有一个写 token；namespace 归属靠约定（设计文档 Q1 未决）。
- **无人工 review / 无 eval**：硬门只做结构 + frontmatter + CSIP 声明，不扫注入与密钥（Phase 1）。
- **channel 级版本**：没有会话级 semver pin（对应 `2026-06-19` 设计）。
- **SQLite 单写者**：发布串行；多实例部署前不要共享 DB。
- **双源共存**：迁移后仓库内 `workflow/` 副本仍在，靠覆盖守卫防误删；`SKILL_HUB_TAKEOVER=1` 才由 Hub 接管。
- **Windows 无符号链接权限**时 `generate_projects` 用复制降级，项目目录不是软链（现有行为）。
- **artifact 重打包**：上传方原始 tar 会被解包后按 Hub 规则重打，hash 只取决于内容（不取决于上传工具的 mtime/顺序）。
- **`.content_hash` 目前是版本库跟踪文件**：每次 pull 安装都会重写它，工作区会变脏（这是既有仓库状态，不是本功能引入）。建议后续把它从版本库移除并加进 `.gitignore`，让 marker 回归纯运行期状态。
