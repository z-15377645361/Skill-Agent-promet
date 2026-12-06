---
description: 用 log-auditor subagent 巡检线上日志（platform / backend / KB），按 🔴必须修 / 🟡性能 / 🟢已覆盖 三档输出报告
---

通过 `Agent` 工具 spawn 项目内 `log-auditor` subagent（定义在 `.claude/agents/log-auditor.md`）。Subagent 通过 `ssh datavibe-ro` 只读拉日志，永远不动代码、不动远端、不切到 root alias。

调用：

```
Agent({
  subagent_type: "log-auditor",
  description: "Audit recent production logs",
  prompt: "<args>"
})
```

`<args>` 解析：

- 无参数 → 默认 `audit the last 2 days of platform + backend + KB logs`
- 参数是时间窗 → 直接拼进 prompt（"last 7 days" / "2026-05-15 to 2026-05-22" / "yesterday only"）
- 参数包含 focus 关键词 → 在时间窗后追加 `, focus on <keywords>`（stream / SSE / CSIP / cache / auth 等）

例：

- `/audit-logs` → 默认 2 天全量
- `/audit-logs last 7 days` → 一周全量
- `/audit-logs yesterday focus on stream errors` → 单日聚焦流式异常
- `/audit-logs 2026-05-20 to 2026-05-22 focus on CSIP marker` → 三日聚焦 marker

调用后直接转述 subagent 报告，**不要**重新组织措辞、不要二次摘要——subagent 的输出格式（三档分类 + 可执行清单）就是最终态。如果 subagent 报告含"需要 root SSH 验证"的条目，连同建议一起原样保留，由用户决定要不要授权后续调查。
