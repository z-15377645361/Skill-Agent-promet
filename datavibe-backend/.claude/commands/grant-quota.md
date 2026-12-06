---
description: 给线上某个用户调整配额（token 额度 / 报告数 / 清零已用）
argument-hint: <user_id> [加多少/改成什么，可留空让我问]
---

# 调整线上用户配额（datavibe-backend）

目标用户与诉求：**$ARGUMENTS**

线上**没有改配额的 admin 接口**，配额存在生产 SQLite 的 `user_quota` 表里，按用户改是直接 `UPDATE` 这张表。下面是固化的流程——**动态信息（DB 路径、列结构、换算逻辑）一律运行时实地确认**，不要照抄历史数值，项目代码会变。

## 0. 先确认要改什么、改成多少

- `$ARGUMENTS` 里若没给明确目标数字，**先问操作者**（加到多少 / 清不清零），不要替他拍数。
- 三种常见操作（对应 `user_quota` 的列）：
  - **加 token 额度** → 改 `credit_limit_tokens`（per-user 覆盖值；`NULL` = 用全局默认）
  - **加报告数** → 改 `reports_limit`（同上，`NULL` = 全局默认）
  - **清零本期已用** → `cumulative_tokens = 0`（上限不动，相当于重置用量）
- 列含义以代码为准，改前扫一眼别凭记忆：配额数学在 `src/credit.py`，表读写在 `src/sessions/quota.py`，schema/迁移注释在 `src/migrations.py`（搜 `user_quota` / `credit_limit_tokens`，迁移注释里就有标准 SQL 示例）。全局默认 = `credits_per_user × tokens_per_credit`（见 `src/config.py`，别写死数字，去读）。

## 1. 连上线上、定位 DB（每次实地确认，别用历史路径）

线上容器跑在 **`datavibe`** 用户的 rootless podman 下，ssh 进去默认是 **root**——必须 `sudo -iu datavibe` 才看得到真容器（详见 `docs/DEPLOY.md` 的「运行时账号坑」）。DB 的宿主挂载布局**变更过**（曾经 `datavibe.db/` 目录、现在 `data/`），所以**从运行中的容器问真实路径**，不要假设：

```bash
# 容器名 + DB 路径（容器内路径，sqlite3 可能没装，用 python3）
ssh -o StrictHostKeyChecking=yes -o UserKnownHostsFile=~/.ssh/known_hosts -o IdentitiesOnly=yes datavibe 'sudo -iu datavibe bash -lc "podman ps --format \"{{.Names}}\"; podman exec datavibe-backend printenv DATAVIBE_DB"'
```

记下打印出的 `DATAVIBE_DB`（形如 `/app/data/datavibe.db`），下面命令里的路径都用它。

## 2. 查现状（只读，先看再改）

把 `<DB>` 换成上一步的路径、`<UID>` 换成目标 user_id：

```bash
ssh -o StrictHostKeyChecking=yes -o UserKnownHostsFile=~/.ssh/known_hosts -o IdentitiesOnly=yes datavibe 'sudo -iu datavibe bash -lc "podman exec datavibe-backend python3 -c \"import sqlite3; uid=int(\\\"<UID>\\\"); c=sqlite3.connect(\\\"<DB>\\\"); print(c.execute(\\\"SELECT user_id, completed_count, reports_limit, cumulative_tokens, credit_limit_tokens FROM user_quota WHERE user_id=?\\\", (uid,)).fetchall()); c.close()\""'
```

- 返回空 `[]` = 该用户**还没有配额行**，第 3 步要用 UPSERT（`INSERT ... ON CONFLICT`）而不是裸 `UPDATE`，否则改不到任何行。
- 算一下使用率：`cumulative_tokens / credit_limit_tokens`（`credit_limit_tokens` 为 `NULL` 时用全局默认）。

## 3. 执行写入（targeted WHERE，单列）

确认数字后再跑。**已有行**用 `UPDATE`：

```bash
# 例：把 token 上限改成 <N>；只动这一列，已用计数不碰
ssh -o StrictHostKeyChecking=yes -o UserKnownHostsFile=~/.ssh/known_hosts -o IdentitiesOnly=yes datavibe 'sudo -iu datavibe bash -lc "podman exec datavibe-backend python3 -c \"import sqlite3; uid=int(\\\"<UID>\\\"); n=int(\\\"<N>\\\"); c=sqlite3.connect(\\\"<DB>\\\"); c.execute(\\\"UPDATE user_quota SET credit_limit_tokens=? WHERE user_id=?\\\", (n, uid)); c.commit(); print(\\\"changes:\\\", c.total_changes); c.close()\""'
```

**还没有行**（第 2 步返回空）用 UPSERT：

```bash
... uid=int("<UID>"); n=int("<N>"); c.execute("INSERT INTO user_quota (user_id, credit_limit_tokens) VALUES (?, ?) ON CONFLICT(user_id) DO UPDATE SET credit_limit_tokens=?", (uid, n, n)) ...
```

清零已用就把 `SET` 部分换成 `cumulative_tokens=0`，加报告数换成 `reports_limit=<N>`。

## 4. 验证 + 收尾

- 重跑第 2 步只读查询，确认目标列已是新值、其它列没被误动。
- **不用重启容器**：配额每次发消息时实时读 `user_quota`（`is_user_over_quota`），写完即时生效。
- 给操作者一张「改前 → 改后」对照表，标明只动了哪一列、剩余额度 / 使用率。
