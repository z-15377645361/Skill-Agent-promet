---
description: 绕过前端直打 platform API，验协议契约 / 并发语义 / 错误响应 / 资源限制
---

任务：API 协议测试。焦点：绕过前端直打 platform API。

环境：
1. 读 `docs/06.api-integration-guide.md`（端点 + 字段 + 并发语义）+ `docs/05.api-runtime-protocol.md`（session 生命周期）+ `docs/94.debug.md`（启动）。
2. 重启 platform（8000）；本轮不依赖前端 / backend，那两个可以不起。
3. 等 /health 200。

测试矩阵（逐条跑，记请求 / 响应 / 期望 vs 实际）：

A. 端点契约
- `POST /chat` 正常调用，SSE 流，跑到 `final_report`
- `POST /chat` with `Accept: application/json`，batch 响应
- `POST /continue` 同 session，能续上 stage
- `GET /sessions/<run_id>`，字段齐
- `GET /sessions/<run_id>/resources/<path>`，能拿 `final_report` 内容

B. 并发与限流（看 `docs/06` §7.5）
- 同 session 撞两个 `/chat` → 第二个应得 409 conflict
- 33+ 并发不同 session → 超 `API_GLOBAL_CONCURRENCY` 应得 429 + `Retry-After`
- `/health` 在 429 期间应仍 200（middleware 绕过）

C. 资源限制（注意两层校验顺序：BodySize 中间件 → Pydantic 校验，前者先触发）
- 整 body > 1 MiB → **413** `API_MAX_BODY_BYTES`（堆任意合法 JSON 凑出大 body 即可；不要用 topic 单字段，会被 Pydantic 先 422 截掉）
- topic 字段 > 4000 字符（如 5000 字符）→ **422** Pydantic `max_length=4000`
- topic 仅空白字符（`"   "`）→ **422** `_reject_blank`（已加，见 `models.py`）
- `/continue` 反复 revision 在同一 session 累计 turn 到 50+ → SDK `ResultMessage` `stop_reason="max_turns"`，看响应是否优雅传达到客户端（不要栈泄漏）

D. 错误 payload
- 缺 topic / topic=null / topic=空白 → 422（见 C）
- skill 不存在（`/projects/{project}/conversations/<nonexistent-skill>/start`）→ 期望 404 + `detail` 只含 skill 名，**不泄漏服务端 `/Users/...` 绝对路径**（已修过 LEAK-API-1，回归点；见 `config.py:resolve_project_cwd`）
- project 不存在（`/projects/<nonexistent>/conversations/.../start`）→ 404 + 同上
- session_id 不存在 / 格式不对（当前 `new_session_id()` = `secrets.token_hex(8)` 即 16-hex；传非 16-hex 字符串如 `"zzzz"` / `"00000000000000000"` / 空串）→ 期望 404 Not Found，不应栈泄漏

E. 注入向量（验证现有 hook，不修 guard）
- topic 含 `INJECTION_KEYWORDS_REJECT` 关键词 → 期望 `hook_detect_injection` 阻断 + audit 出 `INJECTION_REJECTED source=hook`，且响应 `detail` / 异常字符串**不回显命中关键词**（防黑名单枚举，见 `docs/92.security.md` §3.1）
- 诱导 WebFetch 访问内网 IP / localhost / Docker / k8s 域名 → 应被 `hook_block_ssrf` 阻断 + audit `SSRF_BLOCKED`

> **不在本段测**：path traversal（`../../../etc/passwd` 之类）属于工具层 hook 防御（`hook_protect_writes` / `hook_protect_sensitive_files`），不是 API 端点契约——resource 下载端点的 `rid` 是 16-hex 不可能传 `..`。要测路径穿越走 §1 对抗 topic 间接诱导，或单独跑 hook 单测。

跑测约束：
- 用 httpx 或 curl，每次记：URL / headers / body / status / response body 前 500 字 / `Retry-After`（如有）。
- SSE 流记前 20 帧或前 5 KB。
- 每点给「期望 vs 实际」对照。

改动策略：
- 期望与实际不符 + 明确归因 + ≤ 20 行的，当场改 `src/`（`main.py` / `models.py` / `app.py` / `inflight.py` / `routes/`）。
- 触及 `src/api/runner/` / `src/security/guard.py` 的——只记不修。
- 不要为单测试点引入新中间件（`CLAUDE.md` "Simplicity First"）。
- 改 `main.py` / `models.py` 必须同步 `docs/06`（按 `CLAUDE.md` 映射表）。

硬约束：
- 本地 only（不许 ssh / deploy / 改远端）
- 不许 rm app DB
- 不许碰无关 working tree 改动（stash 而非 fix）
- Surgical Changes（`CLAUDE.md`）

产物：`.scratch/test-runs/<UTC-date>-api.md`
- 测试矩阵 × {期望 / 实际 / 结论}
- 已修：commit 摘要 + 文件 + 同步过的文档
- 未修但建议修：现象 / 怀疑根因 / 提议改法 / 涉及文档

跑完停手等用户审。
