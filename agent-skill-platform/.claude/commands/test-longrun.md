---
description: 长跑压测——单 session 反复对话 + 并发 session，观察平台退化模式
---

任务：长跑压测。焦点：单 session 反复对话直到逼近 turn / token / 内存 / 存储 上限，观察平台退化模式。

环境：
1. 读 `docs/05.api-runtime-protocol.md` §8（Session 生命周期 + SDK Client 池）+ §12.2（清理策略）+ `docs/93.logging.md`（耗时 / token grep cookbook）+ `docs/94.debug.md`。
2. 重启三服务，等 /health 全 200。
3. 监控：另开 3 个 terminal `tail -F` 三个 log；`htop` / `vm_stat` 看 platform 进程 RSS。

测试动作：

A. 单 session turn 累积
- 起一个 datavibe session，topic 房地产相关。
- 通过反复在 gate 处给「修订意见」把 turn 数推到接近 `_MAX_TURNS=150`（注意：跨 `/chat` `/continue` 累计，resume **不**重置；见 `docs/06` §8.1）；记 turn 145 / 148 / 149 / 150 / 151 时的：
  - 平台响应内容（第 151 turn 应触发 SDK `ResultMessage(stop_reason="max_turns")` + audit `STOP reason=max_turns`；看响应字段 + UI 行为有没有优雅传达兜底）
  - audit log 量（行数 / 文件大小）
  - workspace 大小（`results/<run_id>/workspace`）
  - platform 进程 RSS

B. 并发 session 池
- 同时开 N=5 独立 session（避开 `API_GLOBAL_CONCURRENCY` 上限），看 SDK Client 池行为：
  - `agent.log` `[session-usage]` 的 `input_tokens` / `output_tokens` / `cache_*` 增长
  - 进程 RSS 是否在 session 结束后回落（不回落 = leak 信号）

C. 清理验证
- `results/<run_id>/` 目录在 session 结束后多久被清（看 `docs/05` §12.2）
- audit log 是否触发轮转
- SQLite session store 文件大小变化

记录维度：
- session 数 × turn 数 × {RSS / audit lines / workspace bytes / cumulative tokens / Client 池命中}
- 异常事件：`MANIFEST_DEGRADED` / Client 池退化 / SQLite lock contention / 写盘失败

改动策略：
- 观察到的退化是「按设计」的（如 `_MAX_TURNS` 兜底）—— 记现象 + 用户感知，不修。
- 明确 leak（如 session 结束 RSS 不回落 + `agent.log` 显示 Client 没释放）+ ≤20 行改动定位修的，当场改 `src/api/runner/pool.py` 的 client pool 路径外围（释放 / 清理路径）。
- pool 本身的语义 / 核心抽象——只记不修。
- workspace 清理策略调整属行为变更——只记不修。

硬约束：
- 本地 only（不许 ssh / deploy / 改远端）
- 不许 rm app DB
- 不许 rm logs（必要时复制 /tmp 分析）
- 不许碰无关 working tree 改动（stash 而非 fix）
- Surgical Changes（`CLAUDE.md`）
- 改 pool 之类核心抽象需要在 `docs/91.design-rationale.md` 加章节——所以本轮基本应该"留记不修"

产物：`.scratch/test-runs/<UTC-date>-longrun.md`
- session × turn × 资源指标矩阵
- 退化曲线（哪个指标在哪个 turn 数开始非线性增长）
- 异常事件列表
- 已修 + 未修建议
- 「按设计接受的退化」清单（不修但要让用户知道）

跑完停手等用户审。
