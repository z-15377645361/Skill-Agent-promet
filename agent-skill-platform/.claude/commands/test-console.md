---
description: E2E 跑一轮，焦点浏览器控制台 + 网络数据，挑泄漏字段 / 应修的 console 错警
---

任务：E2E 验证 + 修复。焦点：浏览器控制台 + 网络数据——哪些数据不该暴露，哪些 console error/warning 应该修。

环境：
1. 读 `docs/94.debug.md`。
2. 重启三服务，等三个 /health 全 200。
3. 入口：`http://datavibe.aquria-dev.cn/fe/`
4. 打开 chrome devtools，Preserve log + Disable cache 都勾上。

跑测约束：
- topic「房地产」相关，至少 10 次对话往返，跑到 `final_report`。
- 每 confirm gate 至少一次「修订意见」回路。
- 记 stage × duration_ms 表。

本轮专门看：

A. 网络面板（每个请求都看 response body）
- 是否泄漏实现细节：内部路径、`mcp__server__tool` 字面、内部协议词、skill 名、系统提示内容
- 是否带不该带的字段：调试 timestamp、内部 trace id、未脱敏 prompt
- status code 是否合理（403 / 500 对用户友好、response body 是否含栈）
- SSE / websocket 帧内容：每帧 payload 是否经过 sanitize（参考 `src/security/sanitize.py` 的 11 类 `OUTPUT_PATTERNS`）

B. 控制台
- error / warning 全列：React key 警告、source map 失败、CSP / CORS、未捕获 promise rejection
- 区分"产品 bug"和"开发噪音"（生产环境也会出的算前者）

C. 不该改的
- 已经按设计被 sanitize 替换成 `[内部工具]` / `[REDACTED]` 的——trade-off 不是 bug
- audit log 里 `OUTPUT_PATTERN_HIT` 走 audit-only 的——按设计接受（见 `CLAUDE.md` "Prompt 清单"段四道门槛第 4 条）
- backend 标了 internal-only 字段且前端确实不解析的——可能是预留可观测性

改动策略：
- 网络泄漏：明确归因 + ≤ 20 行的，当场改 `src/`。归类：
  - frontend 把不该显示的字段渲染上了 → 改 frontend
  - backend response 字段不该传 → 改 `datavibe-backend` response shape
  - platform 在传内部字段 → 改 `src/api/models.py` 或 `src/api/chat/*.py`（改前先确认 `sanitize_text` / `scan_output_patterns` 没覆盖到，不要重复造防线）
- console error/warning：明确归因的当场改；framework warning 确认无害写"不修"清单
- 触及 `src/api/runner/` / `src/security/guard.py` 的——只记不修。

硬约束：
- 本地 only（不许 ssh / deploy / 改远端）
- 不许 rm app DB
- 不许碰无关 working tree 改动（stash 而非 fix）
- Surgical Changes（`CLAUDE.md`）
- 不要为修一个 warning 引入新依赖

产物：`.scratch/test-runs/<UTC-date>-console.md`
- 流程验证 + stage × duration_ms 表
- 网络泄漏清单（请求 URL / 响应路径 / ≤200 字引用 / 为什么有问题）
- console error/warning 清单（消息 / 文件:行 / 触发场景 / 严重度）
- 已修 + 未修建议 + 明确不修的（带理由）

跑完停手等用户审。
