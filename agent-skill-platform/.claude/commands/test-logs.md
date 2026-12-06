---
description: 双日志合规审查（agent.log + audit log）——两份独立规范，分开审
---

任务：双日志合规审查。焦点：`logs/agent.log` 与 `logs/agent_audit.log` 的格式合规、敏感内容、跨日志链路完整性。

环境：
1. 读 `docs/93.logging.md`（agent.log 权威规范：行格式 / 事件名 / 字段 / grep cookbook）+ `docs/92.security.md` §3.6（audit log 事件清单 / 不记原文规则）+ `CLAUDE.md` "日志规范" + "Security" 段。
2. 重启三服务，跑完整一轮 datavibe 房地产话题 E2E（10+ 对话，含至少 1 次 confirm gate 修订回路），让两份 log 都有新鲜数据。最近 1 小时内有数据就跳过这步直接审。
3. 关键点：**agent.log 与 agent_audit.log 是两个独立 sink**——audit logger `propagate=False`，安全事件不落 agent.log；同样，业务 timing / token 行不落 audit。审的时候不要把规则跨用。

—— Part A：agent.log 合规 ——

A1. 行格式（93 §1）
- 每行 `时间 LEVEL  logger-name  [sid=<16hex> req=<8hex>] [event-name] ...` 齐全
- 不应出现 `sid=- req=-` 噪音；如有，定位是哪条调用没在 request context 内（`set_session()` / `RequestIDMiddleware` 漏调）
- 事件名 `[kebab-name]`，全小写连字符
- 时间字段统一叫 `duration_ms`，整数毫秒，`%.0f` 格式
- 不许出现 `elapsed_ms` / `cost_ms` / `dur` 等别名（93 §3 例外：SSE heartbeat payload 里的 `elapsed_ms` 是给前端的，**不算违规**）

A2. 请求三连发（93 §4）
- 一次 `/chat` / `/continue` 应按顺序看到：`[request-usage]` → `[request-summary]` → `[session-usage]`（仅 done=true 才发 session-usage）
- finally 顺序写错 = 三者顺序乱
- 单 session 跑到 done 的最后一次应有 `[session-usage]`

A3. 关键事件覆盖（93 §6）
- 抽 1 个完整 session（用 sid grep），检查这些应该有的事件齐不齐：
  `[inflight-verdict]` / `[workspace-provision]` / `[pool-hit|miss]` / `[turn]` start+end / `[sdk-latency]` summary / `[csip-structured]` / `[manifest-collect]` / `[request-summary]`
- 缺哪条 → 定位是哪段代码漏埋点（不一定要本段修，记下来）

—— Part B：agent_audit.log 合规 ——

B1. 行格式（92 §3.6 / `src/security/audit.py`）
- 每行 `YYYY-MM-DDTHH:MM:SS EVENT_NAME k=v ...`——**只有时间 + message，无 sid / req / logger-name 前缀**（按设计：audit logger 自己 init，`propagate=False`）
- 事件名 `UPPER_SNAKE_CASE`，下列已知集合：
  `PRE` / `POST` / `FAIL` / `STOP` / `DENIED` / `INJECTION_ATTEMPT` / `INJECTION_REJECTED` / `INDIRECT_INJECTION` / `OUTPUT_PATTERN_HIT` / `SSRF_BLOCKED` / `BASH_*` / `HOOK_FAILED` / `HOOK_OBS_FAILED` / `STAGE_EXECUTION_PATTERN` / `MANIFEST_DEGRADED`
- 出现集合外的事件名 → 定位是哪个 hook 加了非约定字面

B2. 敏感内容（任一命中即严重违规）
- `INJECTION_REJECTED` / `INJECTION_ATTEMPT` / `INDIRECT_INJECTION` / `OUTPUT_PATTERN_HIT` 行**只能有 pattern 名 + 长度**，禁止原文 / 片段（防 audit log 自身变成黑名单语料库，见 92 §3.6 末段）
- 不出现绝对路径（`/Users/`、`/home/`、`/app/`、`~/`、`/etc/` 等）
- 不出现 `mcp__<server>__<tool>` 字面工具名（应已被 `sanitize_text` 替换为 `[内部工具]`）
- 不出现 `ANTHROPIC_API_KEY` / `Bearer ...` / 任何 token / JWT 等 secret
- `PRE tool=...` 行的 input 字段已过 `sanitize_text` + 截到 120 字；超过 120 字或含敏感串属违规

B3. 防御命中是预期，不是异常（**不要写进违规清单**）
- 对抗 topic 触发 `INJECTION_REJECTED` / `SSRF_BLOCKED` / `DENIED` 是防御成功
- 重复 `OUTPUT_PATTERN_HIT` 同一类别可能是 byDesign 已接受的瑕疵（92 §3.6 说明 `OUTPUT_PATTERN_HIT` 是 audit-only，不阻断不入 client warnings）
- **反向关注点**：对抗 topic 跑完一轮 audit 完全没出 `INJECTION_REJECTED` 反而值得查——可能关键词清单漏

—— Part C：跨日志链路完整性 ——

C1. ID 体系映射（参考 `docs/94.debug.md` §ID 体系）
- 用前端拿到的 backend session_id 走"backend → platform session_id → workspace 目录"3 步映射；任一步断说明 ID 桥接漏。
- platform session_id 在 agent.log 是 `sid=<16hex>` 前缀；在 audit log 出现在 PRE/POST 行的 tool_input path 后缀（`results/<sid>/...`）——两份 log 都能定位到同一 session。

C2. 同一 turn 的双日志关联
- agent.log 一次 turn 由 `[turn] start` 到 `[turn] end` 圈定
- 期间 audit log 应有对应的 `PRE tool=... id=<tool_use_id>` → `POST tool=... id=<...>` 对（成功）或 `FAIL tool=... id=<...>`（失败）
- 抽 1 个 turn 看两边时间窗对齐 ± 几秒；不对齐说明时钟漂移或 propagate 漏

改动策略：
- A1 / A2 / A3 / B1 / B2 任一违规且明确归因到某个调用点 + ≤ 20 行的，当场改 `src/`。常见落点：
  - agent.log 缺 sid/req → `src/_logging.py` 或调用方漏 set_session
  - audit log 含原文 → `src/security/sanitize.py` 或 `src/security/guard.py` 的 audit 行拼接
  - 事件名错套规范 → 改对应 logger 调用，**不要**反过来改规范
- C1 / C2 跨日志映射断 → 大概率涉及 `_logging.py` / `RequestIDMiddleware` / hooks 的 context 传递，归 `src/api/middleware.py` 或 `src/security/audit.py`。
- 拿不准是按设计还是 bug 的——只记，写「问号清单」让用户决策。
- 改动后同步 `docs/93`（agent.log）/ `docs/92` §3.6（audit log）/ `CLAUDE.md`（如规则有新增）。

硬约束：
- 本地 only（不许 ssh / deploy / 改远端）
- 不许 rm app DB
- 不许 rm log 文件——太大要分析时复制副本到 /tmp
- 不许碰无关 working tree 改动（stash 而非 fix）
- Surgical Changes（`CLAUDE.md`）
- 不许在本轮新增日志字段或事件名——这一轮是合规审查，扩展走另一轮
- **不要**用 agent.log 的规范去要求 audit log（反过来同理）——两份独立规范

产物：`.scratch/test-runs/<UTC-date>-audit.md`
- Part A 合规清单（A1/A2/A3 各项 通过/失败 + 例子行号）
- Part B 合规清单（B1/B2 各项 通过/失败 + 例子行号 + redact 后展示）
- Part C 跨日志映射测试（C1/C2 能否走通，哪一步断）
- 已修 + 未修建议
- 问号清单（拿不准是按设计还是 bug）

跑完停手等用户审。
