---
description: 生成"本地 HEAD vs 上次部署"之间的变更摘要（release notes），基线优先取最近 deploy-* tag，标出需重点验证的安全/skill 改动。/deploy 的前置步骤
argument-hint: "[base-ref] | version | local"
allowed-tools: Bash
---

汇总这批**即将上线**的改动。基线 = 上次部署留下的 `deploy-*` tag（`/deploy` Phase 3.5 自动打），区间 = `<base>..HEAD`。
**只读、不部署**——产出一段可贴进部署记录 / 通知的 release notes。背景见 `docs/DEPLOY.md`、`/deploy`。

## 输入：`$ARGUMENTS`

| 用户说 | 基线取法 |
|---|---|
| （空）/ "上线带啥" | 最近 `deploy-*` tag（默认，离线可用）；缺失则按下方链降级 |
| `version` | SSH 读生产 `VERSION`（正在跑的 commit）——只在怀疑 tag 与线上不一致时用 |
| `local` | 只用本地 tag，绝不 SSH |
| `<ref>`（commit/tag） | 直接用该 ref 作基线 |

## Phase 0 — 确定基线 commit

```bash
cd /Users/kingsonwu/programming/miao2016/agent-skill-platform
git fetch --tags --quiet 2>/dev/null || true
```

按输入取 `BASE`，**默认走降级链**（每一级都要在最终报告里标注实际用了哪一级）：

1. **最近 `deploy-*` tag**（首选，`/deploy` 自动打、在 git 历史里、离线可用）：
   ```bash
   git describe --tags --abbrev=0 --match 'deploy-*' 2>/dev/null
   ```
   有就用它作 `BASE`，跳到校验。
2. **线上 `VERSION`**（还没攒下任何 `deploy-*` tag 时降级，或用户显式传 `version`）：
   ```bash
   ssh datavibe 'sudo -iu platform bash -lc "cat /home/platform/svr/agent-skill-platform/VERSION"'
   ```
   SSH 不通 / 离线 → 继续降级到第 3 级，并**明确告知用户**。
3. **最近可达 tag**（兜底，须是 HEAD 的祖先）：`git describe --tags --abbrev=0 2>/dev/null`。
   注意 `git describe` 只认 **HEAD 祖先**的 tag——孤立 tag（如当前 `v0.0.1` 不在 HEAD 历史上）会失败。
   **这级也拿不到** → 停，让用户显式传 `<ref>` 或用 `version` 走 SSH，**绝不编一个基线**。
4. **`local`**：只许走第 1、3 级，**不** SSH。**`<ref>`**：`BASE=<ref>`，不走降级链。

校验 `BASE` 在本地历史里（线上 commit 可能本地没 fetch）：
```bash
git cat-file -e "$BASE^{commit}" 2>/dev/null && echo OK || echo "MISSING: BASE 不在本地历史，先 git fetch"
```
缺失就停，提示用户 fetch，**不要**改用别的基线蒙混。

## Phase 1 — 取区间提交 + 改动文件

```bash
git log --no-merges --pretty='%h%x09%s' "$BASE"..HEAD
git diff --name-only "$BASE"..HEAD
```
`BASE..HEAD` 为空 = 本地与线上一致，无可上线内容 → 如实报告并停。

## Phase 2 — 归类 + 标重点验证面

1. **按 conventional-commit 前缀分组**：`feat` / `fix` / `improve` / `chore` / `docs` / `refactor` / 其它。前缀缺失的归"未分类"。
2. **扫改动文件，命中即在 release notes 顶部标 ⚠️ 重点验证**（这些恰是上线后最该回归的面）：
   - `src/security/**`、`src/config.py`、`src/api/csip.py`、`src/api/chat/**` → **安全/CSIP 不变量**，对照 `security-reviewer` 的 invariant catalog 复核。
   - `project_sources/skills/**` → **skill 资产改动**：`/deploy` 必须带 `skill-change` 参数（触发 Phase 4 刷新在跑会话快照），且确认 COPY 层非 CACHED。
   - 新增外部 HTTP 调用线索（`httpx`/新域名）→ 提醒先更 `docs/DEPLOY.md §1.1` + `deploy/squid.conf` 白名单，否则上线后 squid 静默 403。
   - prompt 面（`prompt-inventory.md` 清单里的常量）→ 建议先过 `prompt-surface-reviewer`。

## Report

输出一段 markdown，结构固定：

```
## Release notes: <BASE_short>..<HEAD_short>（N commits，基线=deploy-tag/线上VERSION/任意tag/<ref>，标实际用的那级）

⚠️ 需重点验证：<安全不变量 / skill 资产 / squid 白名单 / prompt 面，按命中列；无则写"无敏感面改动">

### feat
- <sha> <subject>
### fix
- ...
（空的分组省略）

下一步：/deploy <若命中 skill 改动则写 skill-change，否则留空>
```

只打印到终端，**不落盘 CHANGELOG**（你的部署流程不维护变更文件）；用户要存自己重定向。
基线降级、`BASE` 缺失、区间为空这三种情况都要**显式说明**，不静默兜底。
