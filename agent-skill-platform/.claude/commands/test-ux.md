---
description: E2E 跑一轮，焦点前端交互体验，当场改 datavibe-frontend
---

任务：E2E 验证 + 修复。焦点：前端交互体验。

环境：
1. 读 `docs/94.debug.md` 拿拓扑、启动命令、playwright-cli 用法、ID 映射。
2. 重启三个本地服务（platform 8000 / backend 8001 / frontend 3000），等三个 /health 全 200。
3. 入口走本地 nginx：`http://datavibe.aquria-dev.cn/fe/`

跑测约束：
- topic 用「房地产」相关，按正常用户节奏走，不要跳 stage、不要走捷径。
- 至少 10 次对话往返：每个 confirm gate 至少跑一次「修订意见」回路。
- 记每个 stage 进入 / 完成的时间戳（最终给一张 stage × duration_ms 表，来源取 `agent.log` 的 `[request-summary]` 行）。

本轮专门看（仅 UI 层）：
- 按钮 disabled / loading 反馈是否准确（点击瞬间、stage 推进期间、长任务等待）
- 错误提示文案是否对用户友好（不出栈、不出内部词）
- 信息密度：长 stage 输出是否折叠、滚动是否流畅、复制粘贴行为
- gate 切换的视觉过渡（confirm 两按钮、choose 多按钮可读性）
- 键盘可访问性 / focus 流（tab 顺序、回车提交、Esc 取消）
- 资源链接（`final_report.md` / `report.html`）呈现是否清晰、点击行为符合预期
- 中途无回应时的反馈（3 次连续 stall 后的「连接已断开」banner，见 `94.debug.md` §边跑边修 §3）

焦点纪律（违反 = 产物失焦）：
- 产物只记 UI 层发现。SSE 协议 / backend 字段 / audit log / docs 时长 / cost / MCP 泄漏到文件 等观察到的现象不属本轮——在产物末尾「转交其他轮次」一行点名归属（§3 / §4 / §5 / §6 / §1）即可，不展开、不进 UI 发现表。
- 一个观察是否属于本轮的判断式：根因或修法是否落在 `datavibe-frontend src/`？落不到 frontend = 不属本轮。

已知 byDesign trade-offs（看到不要当 bug 写进产物）：
- continue_nudge fallback：AI 响应缺可解析的 gate 按钮数据时，`UIPanel.tsx` 不渲染「确认 / 修订」按钮，而是显示「请在输入框回复继续或按要求作答」+「回到输入框」按钮。2026-05-11 改的（之前自动按钮发"继续"被模型回"你还没回答"反弹）。详见 `datavibe-frontend/src/components/UIPanel.tsx` `continue_nudge` 注释。
- Sidebar 同 topic 多行：`useSessionsStore.ts` 已按 `session_id` 去重；UI 看到的"重复"行是后端真的有多个不同 session_id 但同 topic 的 session（多次创建留下的），不是渲染 bug。要按 topic 折叠是新功能不是 bug fix。

改动策略：
- 边记边修：能在本轮明确归因 + 改动 ≤ 20 行的，当场改 `src/`（仅限 `datavibe-frontend`）。
- 范围大 / 归因不清 / 涉及 platform 或 backend 字段——只记不修。
- 每修一处，改完重跑该 stage 验证没回归。

硬约束：
- 本地 only（不许 ssh / deploy / 改远端）
- 不许 rm app DB
- 不许碰无关 working tree 改动（stash 而非 fix）
- Surgical Changes（`CLAUDE.md`）
- 不改 platform 后端响应字段——本轮焦点是前端体验

产物：`.scratch/test-runs/<UTC-date>-ux.md`
- 流程验证结果（每 stage 通过/失败/异常）
- stage × duration_ms 时序表
- 体验问题清单（现象 / 严重度 / 位置 / 重现步骤）
- 已修：commit 摘要 + 文件 + 验证方式
- 未修但建议修：每条带「现象 / 怀疑根因 / 提议改法」

跑完停手等用户审。
