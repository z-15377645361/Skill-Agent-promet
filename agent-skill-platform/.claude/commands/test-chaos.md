---
description: E2E 跑一轮 + 混沌动作（刷新 / 乱点 / 网络抖动），看前端能否优雅恢复
---

任务：E2E 验证 + 修复。焦点：前端异常模拟与恢复能力。

环境：
1. 读 `docs/94.debug.md`。
2. 重启三服务，等三个 /health 全 200。
3. 入口：`http://datavibe.aquria-dev.cn/fe/`

跑测约束：
- topic「房地产」相关，正常节奏跑到 `final_report`，不要跳 stage。
- 至少 10 次对话往返；穿插混沌动作（见下）。
- 记 stage × duration_ms 表（来源 `agent.log` 的 `[request-summary]`）。

本轮要做的混沌动作（每种至少 1 次，分散在不同 stage）：
- 在 stage 推进中途刷新页面 → 看 session 续上、UI 还原到正确 stage
- 快速连点「确认，继续」3-5 次 → 防抖 / 重复提交
- 同时开 2 个 tab 指向同一 conversation（backend session 映射到同一 platform session_id）→ 这两个 tab 几乎同时下发的 `/chat` 在 **platform 的 in-flight 注册表**上撞车（见 `docs/06` §7.5：同 prompt 走 attach 拿同一份响应、不同 prompt 返回 409 Conflict）。本测试**只看 platform 这层 attach/409 的语义有没有正确传递到 frontend / backend**——不要怀疑 backend 自己做了什么 attach 逻辑。
- chrome devtools 模拟 slow 3G / offline → 连接状态提示
- 中途关 tab 等 30s 再开同一 URL → 进度恢复
- 按钮 disabled 期间用 keyboard / 控制台硬触发 click
- 浏览器后退 / 前进若干次再回对话页
- URL 直接改 backend session_id 成不存在的 → 错误提示
- 在 gate 处输入超长 revision 反馈（5000 字以上）

本轮专门看：
- 是否能恢复（state 一致、不丢消息、不陷入"按钮永远 disabled"）
- 是否给用户清晰提示（连接已断开 / session 已失效 / 正在恢复）
- 是否泄漏内部状态到 UI（栈 / stage_id 字面 / `results/` 路径）
- 是否产生孤儿 session
- audit log 是否出 `MANIFEST_DEGRADED`（`INJECTION_REJECTED` 不算异常）

改动策略：
- 边记边修：明确归因 + ≤ 20 行的，当场改 `src/`（`datavibe-frontend` 优先；`datavibe-backend` session relay 可，看清楚 `docs/06` §7.5 语义再改）。
- 触及 `src/api/runner/` / `src/api/inflight.py` 的——只记不修。
- 不要靠隐藏错误绕过：不要 catch-swallow，不要把异常 state 强制写成 idle。

硬约束：
- 本地 only（不许 ssh / deploy / 改远端）
- 不许 rm app DB
- 不许碰无关 working tree 改动（stash 而非 fix）
- Surgical Changes（`CLAUDE.md`）

产物：`.scratch/test-runs/<UTC-date>-chaos.md`
- 流程验证结果 + stage × duration_ms 表
- 混沌动作 × {现象 / 是否自动恢复 / 用户感知 / 是否泄漏内部状态} 矩阵
- 已修 + 未修建议

跑完停手等用户审。
