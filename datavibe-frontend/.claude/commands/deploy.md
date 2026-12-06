---
description: 部署 / 回滚 datavibe-frontend 到生产（软链发布机制），含 dry-run 与上线验证
argument-hint: "[tag] | rollback <tag> | dry-run [tag] | status"
---

把 datavibe-frontend 部署到生产。这是**已固化的运行手册**——按下面步骤执行，不要重新探索。
背景与原理见 `docs/DEPLOY.md`，运维要点见项目记忆 `project_deploy_symlink_release`。

## 输入：`$ARGUMENTS`

把自然语言/参数翻译成 `deploy.sh` 的 flag：

| 用户说 | 执行 |
|---|---|
| （空） / `latest` / “部署最新” | `deploy.sh`（拉 latest release） |
| `v0.1.2` / “部署 v0.1.2” | `deploy.sh -t v0.1.2` |
| `rollback v0.1.0` / “回滚到 v0.1.0” | `deploy.sh -t v0.1.0`（同一机制，本地还留着就秒切不下载） |
| `local` / “本地构建部署”（GH Actions 不可用时） | 先 `bash scripts/local_build_upload.sh`，再 `deploy.sh --file <incoming/tarball>`（见下） |
| `dry-run` / `dry-run v0.1.2` / “预览” | 加 `--dry-run`，**只预览不落地** |
| `status` / “现在线上什么版本” | 只跑下面的「状态检查」，不部署 |
| 末尾带 `-k N` | 原样透传（改保留版本数，默认 7） |

## 连接与执行（固定写法）

**GitHub 拉取模式（默认）必须**以 `datavibe` 用户 + **交互式** shell 跑——token 在其 `~/.bashrc` 第 127 行，非交互 shell 会因守卫 return 拿不到、报 401：

```bash
ssh datavibe "sudo -u datavibe -H bash -ic '/home/datavibe/svr/datavibe-frontend/deploy.sh <FLAGS>' 2>&1" \
  | grep -vE 'cannot set terminal process group|no job control|bash: cannot'
```
（`ssh datavibe` = `root@8.166.112.153`，已配在 `~/.ssh/config`。结尾 grep 滤掉 `bash -ic` 的 job-control 噪音。）

**`--file` 本地 tarball 模式**不走 GitHub API、不需要 token，普通 `bash -lc` 即可：

```bash
# 本地先构建上传（门禁+build+打包到 dist/+scp 到 incoming/，并同步最新 deploy.sh 到服务器）
bash scripts/local_build_upload.sh
# 服务器激活（tag 从文件名解析；sha256 sidecar 自动校验）
ssh datavibe 'sudo -u datavibe -H bash -lc "/home/datavibe/svr/datavibe-frontend/deploy.sh --file /home/datavibe/svr/datavibe-frontend/incoming/datavibe-frontend-<TAG>.tar.gz"'
```

## 状态检查（每次部署前后、或 `status` 单独跑）

```bash
ssh datavibe 'D=/home/datavibe/svr/datavibe-frontend; echo "current -> $(readlink "$D/current")"; echo "releases:"; ls -1t "$D/releases"'
```

## 上线验证（公网 curl，部署后**必跑**，没看到 200 不准说成功）

```bash
B=https://datavibe.aquria.cn
curl -fsS "$B/fe/" | grep -oE '<title>[^<]*</title>|/fe/assets/[^"]+\.js' | head
curl -fsS -o /dev/null -w '/fe/ %{http_code}\n' "$B/fe/"
A=$(curl -fsS "$B/fe/" | grep -oE '/fe/assets/[^"]+\.js' | head -1); curl -fsS -o /dev/null -w "asset %{http_code}\n" "$B$A"
curl -fsS -o /dev/null -w 'favicon %{http_code}\n' "$B/fe/favicon.svg"
curl -fsS -o /dev/null -w 'fallback %{http_code}\n' "$B/fe/any/deep/route"
```
期望：`/fe/`、asset、favicon、fallback 全 `200`，title 是 `YS Insight | Strategic Decision Support`。

## 执行流程

1. 解析 `$ARGUMENTS` → 定 FLAGS。
2. 跑「状态检查」，报告当前 `current ->` 指向哪个版本。
3. **先 `--dry-run`** 一次，把"将切换 X→Y、将清理哪些旧版本"念给用户。
4. 若目标版本 ≠ 当前线上版本，明确说一句"`current: <旧> → <新>`"再继续；纯 `dry-run`/`status` 到此为止。
5. 跑真正部署（去掉 `--dry-run`）。
6. 跑「上线验证」，把各项 HTTP code 贴出来。全 200 才报成功，并说明 `current` 现在指向哪。

## 硬规则

- **不碰 nginx、不碰 ACL。** 软链切换 + `setfacl` 是**一次性**的、已完成（2026-06-05）。
- 若状态检查发现 `current` 软链或 `releases/` **不存在**（全新机器）→ **停下**，这是"首次切换"场景，按 `docs/DEPLOY.md` 的「首次切换」+ ACL + nginx 步骤来，并先问用户确认，别擅自改 nginx。
- 回滚到旧版本后该版本会被 deploy 自动 `touch`，不会被保留策略清掉；nginx 若曾改动，备份在 `/etc/nginx/sites-available/datavibe.aquria.cn.bak-precutover-*`。
- 仅当用户明说"测试/保持现在版本"时，用 `--dry-run` 或部署 latest（= 当前版本）即可，别动别的。
- 失败先看 `--dry-run` 输出和 HTTP code，别瞎改；报准确结果（哪步失败、原始输出）。
