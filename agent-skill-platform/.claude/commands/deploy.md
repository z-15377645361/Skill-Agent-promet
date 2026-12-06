---
description: 构建 + 部署 agent-skill-platform 到生产（本地 buildx → scp → 服务器 podman load 重启），含 skill 变更后处理与上线验证
argument-hint: "[skill-change] | status"
allowed-tools: Bash, Read
---

把 agent-skill-platform 部署到生产。这是**已固化的运行手册**——按步骤执行，不要重新探索。
背景见 `docs/DEPLOY.md` / `docs/DEPLOY-topology.md`。

> 服务器 `ssh datavibe`（= root@宿主机），容器跑在 **`platform`** 用户的 rootless podman 下——
> **所有服务器侧命令必须 `sudo -iu platform`**（直接 podman 看到的是 root 的空存储）。
> `project_sources/`（含 skills）是**烤进镜像**的（`Dockerfile: COPY project_sources/`），不是挂载——
> **任何 skill / prompt / 代码改动都必须重建镜像，光重启拿不到新内容。**

## 输入：`$ARGUMENTS`

| 用户说 | 行为 |
|---|---|
| （空）/ “部署” | 跑完整流程（Phase 0→3，**含 Phase 1.5 活动闸门：无流量/无在途任务才重启**）|
| `skill-change` / “改了 skill” | 完整流程 + **Phase 4**（刷新在跑会话的 workspace skill 快照）|
| `status` | 只跑 Phase 3 状态检查 |

## Phase 0 — 预检（任一不过就停）

1. 分支 `main`、工作树只剩本次要提交的改动。
2. commit + push（pre-commit 钩子跑 ruff/pip-audit/pyright/pytest/coverage）。
   - **改了 `project_sources/skills/**/SKILL.md`**：frontmatter 有硬门禁
     `tests/unit/test_workflow_skills_frontmatter.py`（在 pytest 里），改完先单独验一把：
     `.venv/bin/pytest tests/unit/test_workflow_skills_frontmatter.py -q`
   - pip-audit 连 pypi 超时是网络问题，给 commit 联网重试，**别 `--no-verify`**。
3. 新 skill / 改 skill **带新的外部 HTTP 调用**？→ 先更白名单：`docs/DEPLOY.md §1.1` 表格 + `deploy/squid.conf`，否则上线后 squid 静默 403。

## Phase 1 — 本地构建 + 上传（几分钟，建议后台）

```bash
cd /Users/kingsonwu/programming/miao2016/agent-skill-platform
bash scripts/local_build_upload.sh
```
buildx linux/amd64 → tar → scp 到 `platform@datavibe:/home/platform/svr/agent-skill-platform/` → chown `platform:platform`。
看 `#NN COPY project_sources/` 那层 **不是 CACHED**（DONE），才说明 skill 改动进了镜像。

## Phase 1.5 — 活动闸门（**部署前必跑，紧挨 Phase 2，不过就停**）

> Phase 2 会**替换容器**，正在跑的 turn（SDK 子进程）会被直接杀掉。所以在执行 `server_load_and_run.sh` **之前**，必须确认线上没有在途任务、近期没有流量。**只有闸门 GO（exit 0）才执行 Phase 2**；NO-GO 就等到空闲再部署（构建产物已在服务器，等多久都不用重传）。

```bash
ssh datavibe 'sudo -iu platform bash -lc "podman exec -i agent-skill-platform python3 -"' \
  < scripts/check_no_active_traffic.py
```
两道检查（脚本 `scripts/check_no_active_traffic.py`，在跑容器内执行）：
- **在途 turn**：DB `turn_status ∈ {running, queued, interrupted_resumable}` 任一 > 0 → NO-GO（重启会打断）。
- **近 5 分钟 request 流量**：agent.log 只数 request 关联标记（`[request-*]`/`[turn-*]`/`[session-usage]`，排除后台 `[load-snapshot]` 等噪音），用日志自身最新时间戳当 "now" 规避时区差。
- DB / 日志读不到时 **fail-closed（NO-GO）**——宁可不部署也不盲发。
- 期望输出末行 `GO: ...` 且 `EXIT=0`。看到 `NO-GO: ...` 则停，过几分钟重跑闸门，**别**手动跳过直接 Phase 2。

## Phase 2 — 服务器侧 load + 重启（固定写法）

```bash
ssh datavibe 'sudo -iu platform bash -lc "cd /home/platform/svr/agent-skill-platform && bash scripts/server_load_and_run.sh"'
```
脚本：起/复用 squid + litellm → `podman load` → 换容器 → 自检（health 200 + egress proxy 白名单/拦截/litellm 三项 PASS）。

## Phase 3 — 上线验证（部署后必跑）

```bash
# VERSION 应等于刚部署的 commit
ssh datavibe 'sudo -iu platform bash -lc "cat /home/platform/svr/agent-skill-platform/VERSION; podman ps --format \"{{.Names}} {{.Status}}\""'
# 改了某 skill：确认新内容真在跑容器里（把 <SKILL> 换成实际目录、GREP 换成你加的标志串）
ssh datavibe 'sudo -iu platform bash -lc "podman exec agent-skill-platform grep -c \"<GREP>\" project_sources/skills/workflow/<SKILL>/SKILL.md"'
```
期望：VERSION = 本次 commit、容器 running、grep ≥1。

## Phase 3.5 — 打 release tag（上线验证通过后必做）

给已部署 commit 打**带注释 tag**，把"线上正在跑哪个 commit"沉淀进 git 历史——`/release-notes` 的基线优先取它（离线可用，不必每次 SSH 读 VERSION）。

```bash
cd /Users/kingsonwu/programming/miao2016/agent-skill-platform
TAG=$(date -u +deploy-%Y%m%d-%H%M)
git tag -a "$TAG" -m "deployed $(git rev-parse --short HEAD) at $(date -u +%FT%TZ) by $(whoami)"
git push origin "$TAG"
```

- tag 必须打在 **Phase 3 验证通过的那个 commit**（= 线上 VERSION），不在验证前打。
- 回滚（换回旧镜像）后**删掉刚打的 tag**：`git tag -d "$TAG" && git push origin :refs/tags/"$TAG"`，别让 tag 指向一个没真正在线上跑的 commit。
- semver `vX.Y.Z` tag 留给手动 cut 正式版本，与 `deploy-*` 前缀不冲突、互不影响 `/release-notes` 基线。

## Phase 4 — 刷新在跑会话的 skill 快照（仅 `skill-change`）

会话首轮把 skill **拷贝**进 `results/<platform_session_id>/workspace/.claude/skills/<skill>/SKILL.md`；
续话只在 workspace 被 TTL 回收时才重铺，否则**复用旧拷贝**（且 `csip.load_catalog` 也从这份读 manifest）。
所以已存在、要让用户继续用新 skill 的会话，得把快照覆盖成最新：

```bash
# 把目标 session id 填进 for —— 即 results/ 下的目录名（一会话一目录）
cat > /tmp/upd.sh <<'SH'
SRC=/app/project_sources/skills/workflow/<SKILL>/SKILL.md
for r in <SID1> <SID2>; do
  dst=/app/results/$r/workspace/.claude/skills/<SKILL>/SKILL.md
  [ -f "$dst" ] && cp "$SRC" "$dst" && echo "$r updated identical=$(cmp -s "$SRC" "$dst" && echo yes || echo no)" || echo "$r skip(no workspace)"
done
SH
B64=$(base64 < /tmp/upd.sh)
ssh datavibe "sudo -iu platform bash -lc 'echo $B64 | base64 -d | podman exec -i agent-skill-platform sh'"
```
注意 workspace 路径里 skill 是**扁平**的（`.claude/skills/<skill>/`，无 `workflow/` 段）；`results/` 已挂载到容器 `/app/results`。

## 硬规则

- 服务器侧命令**一律 `sudo -iu platform`**。
- `_upstream/` 是产品原样交付、**从不手改**；集成副本在 `skills/workflow/<skill>/`——改 skill 改这里，re-vendor upstream 后两棵树需手动对齐（完成信号/产物强制等 CSIP 逻辑只在集成层 + 平台 manifest）。
- 失败先看脚本自检输出 + `podman logs --tail 100 agent-skill-platform`，报准确结果。

## Report

汇总：commit/VERSION、COPY 层是否重建、自检结果、本次 release tag（`deploy-*`）、（改 skill 时）容器内 grep 命中 + 刷新了哪些 session 快照。
