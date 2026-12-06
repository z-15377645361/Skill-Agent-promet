# DataVibe（YS Insight）项目面试逐字稿：从一个 SSE-first 长时工作流后端讲透工程可靠性设计

> 目标读者：已掌握 Python / FastAPI / asyncio 与基础前端（React / TypeScript），想在面试中讲清"长时 AI Agent 工作流的工程化落地"的求职者
> 目标岗位：后端工程师 / AI 应用工程师 / 全栈（AI 产品方向）
> 使用方式：每章独立可读，关键流程带 mermaid；面试前 3 天通读两遍即可上场
> 编撰日期：2026-09-08
> 体例：工业风、术语统一、每个论点带源码证据（文件名 + 常量）、关键流程必配 mermaid 图
> 项目范围：datavibe-backend（本目录）+ datavibe-frontend 同仓邻近目录，作为 YS Insight "DataVibe 研究工作流" 的对外交付面

---

## 阅读路线图

| 章                          | 时长     | 读完应能回答的核心问题                |
| -------------------------- | ------ | -------------------------- |
| 第 0 章 出发前的功课：路线图与术语表       | 5 min  | 这个项目是什么、边界在哪、怎么用这本讲义       |
| 第 1 章 初识 DataVibe：业务、架构与选型 | 60 min | 一条消息从浏览器到 Agent 平台再回来的完整链路 |
| 第 2 章 工程师的底气：十大亮点模块深拆      | 90 min | 每个亮点"解决什么问题→怎么实现→边界/演进"    |
| 第 3 章 上场前的弹药库：25 道高频面试题    | 60 min | 25 道高频问题的【结论】【原理】【取舍】【追问】  |
| 第 4 章 过来人的复盘：踩过的坑与演进路径     | 30 min | 可靠性是从哪些线上教训里长出来的           |

> 建议学习顺序：1 → 2 → 3 → 4；第 0 章可与第 1 章并行阅读。
> 阅读提示：文中所有 `<英文>` 术语在第 0.3 节速查；「演进中 / 规划中 / 未来」均指项目当前尚未落地、属于设计推演的部分，答题时务必与"已实现"区分。

---

## 第 0 章 出发前的功课：阅读路线图与术语表

### 0.1 这本讲义为谁写：目标读者与岗位画像

这本讲义面向 **AI 应用 / 平台后端** 求职者。读者画像：

- 熟悉 Python 异步（asyncio）、FastAPI、SQLite 层的基础用法
- 知道 SSE 与 WebSocket 的区别，但没真正在生产里处理过"断连重连、消息去重、产物一致性"
- 了解大模型 Agent 平台（把"一次研究/报告任务"编排成多 stage 长流程）的基本概念
- 目标公司：AI 中台 / Agent 平台 / 企业级 AI 应用 / 模型服务公司

**面试官视角的判断标准**：

1. 能不能 5 分钟讲清一条"用户消息 → 平台长流程 → 实时回显 → 断连后结果仍在"的链路
2. 能不能解释"为什么选 SSE 不选 WebSocket""为什么单 worker + 进程内 pubsub""为什么不用 Redis/任务队列"
3. 能不能讲清前端与后端如何协同保证"断线不丢消息、不重复落库"
4. 是不是能区分 demo 与生产：恢复、幂等、配额、限流、可观测性、发布回滚

### 0.2 怎么读最省力：建议阅读顺序与每章耗时

第 1 章先建立"全链路心智模型"；第 2 章挑 3~5 个亮点深读（可靠性引擎必读）；第 3 章挑岗位高频题出声练习；第 4 章积累"坑"的故事性素材。每章末尾有 **验收题**，自我检测。

一句话版本（用于电梯陈述）：

> DataVibe 是 YS Insight 的战略研究工作流。datavibe-backend 是一个 **SSE-first 的后端网关**：负责浏览器 Cookie SSO 登录、会话管理、把用户消息路由到 agent-skill-platform（平台编排 Datavibe 研究流程），并把平台的实时事件流翻译/转发回前端；同时在本地 SQLite 强持有会话与产物副本，保证平台抖动或后端重启后用户依然拿到完整结果。

### 0.3 行话速查：核心术语表

> 所有术语首次出现用 `<英文>` 标注；"项目出处"指该机制在代码/配置中的落点。

| 术语      | 英文 / 缩写                  | 定义                                                      | 项目出处                                                                              |
| ------- | ------------------------ | ------------------------------------------------------- | --------------------------------------------------------------------------------- |
| 服务器推送事件 | SSE / Server-Sent Events | 基于 HTTP 的单向文本流协议，浏览器原生 EventSource 可消费                  | `src/api/stream.py`                                                               |
| 业务单元    | Business                 | 平台上的 (project, skill) 组合；一个前台产品对应一个业务单元                 | `resolve_business`，datavibe → `("datavibe_v2", "datavibe-research-orchestrator")` |
| 回合      | Turn                     | 一次"用户输入 → Agent 平台产出一段结果"的完整往返；datavibe 一次研究常由多 turn 组成 | `src/api/messages.py` + `src/streaming/producers.py`                              |
| 阶段      | Stage                    | 平台工作流编排中的阶段（如 阶段1..5），stage 事件带 stage_id/label          | `translator` 的 `state`/`stage` 事件                                                 |
| 闸门      | Gate                     | 需要用户决策才能继续的节点；datavibe 阶段 4/5 无 gate，需 auto-continue    | `_should_auto_continue`                                                           |
| 自动续跑    | Auto-continue            | 一 turn 结束后自动发起下一 turn（"继续"），使无 gate 的多阶段流程不被卡死          | `_broadcast_turn_end` / `_should_auto_continue`                                   |
| 进程内发布订阅 | In-process Pub/Sub       | 同一进程内 asyncio.Queue 组成的订阅-广播；无 Redis，单 worker 前提        | `src/pubsub.py`，`SUBSCRIBER_QUEUE_MAX=256`                                        |
| 生产者     | Producer                 | 消费平台流并翻译/广播/落库的协程                                       | `run_streamer` / `run_skill_streamer`                                             |
| 正在飞行    | In-flight                | 本地标记"正在跑"的 turn（含惰性重连恢复所需 state）                        | `src/streaming/state.py` `_inflight`                                              |
| 断点续播    | Turn Resume              | 前端 SSE 断连重连后，服务端从 `turn_seq` 处回放剩余事件，不回放旧消息             | `src/api/stream.py` 的 refresh/replay                                              |
| 孤儿回合    | Orphaned turn            | 后端因重启/崩溃丢失 producer，但平台仍在跑/已跑完的 turn                    | `reconcile_orphaned_turns`                                                        |
| 对账      | Reconcile                | 启动时扫描本地 in-flight 与平台实际状态并恢复                            | `src/main.py` lifespan + `reconcile_orphaned_turns`                               |
| 恢复轮询    | Recovery Polling         | 流断后按 3s 间隔轮询平台至多 180s，直到 run 达终态                        | `_RECOVERY_POLL_INTERVAL_S=3.0`、`_RECOVERY_TIMEOUT_S=180.0`                       |
| 惰性自愈    | Lazy Heal                | 订阅端发现 in-flight 却无本地 producer 时，触发一次恢复轮询                | `src/api/stream.py` 的 orphan 分支                                                   |
| 系统事实源   | System of Record         | 数据被权威持有并持久化的地方；本项目策略是"本地强持有"                            | `src/sessions` / `src/results.py`                                                 |
| 产物      | Resource                 | 平台 run 产出的文件/附件（研究报告等）                                  | `src/results.py` `capture_resources`                                              |
| 内容哈希    | Content Hash             | 用文件内容哈希做增量 diff，判断是否需重新下载                               | `src/results.py`                                                                  |
| 墓碑      | Tombstone                | 资源连续 N 次抓取消失后被标记为 gone，避免无限重试                           | `_GONE_TOMBSTONE_THRESHOLD = 3`                                                   |
| 推理侧车    | Thinking Sidecar         | 与主 SSE 并行的第二条推理文本流                                      | `GET /api/sessions/{id}/thinking` + `src/streaming/thinking.py`                   |
| 令牌信用    | Credit                   | 按 token 用量计费/扣减的抽象，页面展示 `credit_used_percentage`        | `src/credit.py`                                                                   |
| 配额      | Quota                    | 用户可完成的报告上限                                              | `DATAVIBE_REPORTS_PER_USER=3`（默认）                                                 |
| 限流      | Rate Limit               | 滑动窗口下每用户每分钟发送上限                                         | `src/ratelimit.py`                                                                |
| 滚动刷新    | Rolling Refresh          | SSO token 剩余 <300s 才刷新（模式 2）                            | `install_sso_rolling_refresh(threshold_s=300)`                                    |
| 跨站请求伪造  | CSRF                     | 伪造跨站请求的攻击；本项目 cookie 鉴权 + 同源 Origin 校验                  | `src/security.py`                                                                 |
| 白名单     | Whitelist                | 可登录访问的业务白名单（access whitelist）                           | `test_access_whitelist.py`                                                        |
| 回合序号    | turn_seq                 | 平台每会话单调递增的 turn 键，用作本地去重主键                              | migration v13 `UNIQUE(session_id, turn_seq)`                                      |
| 幂等写入    | Idempotent write         | 同一 (session_id, turn_seq) 只落库一次                         | `INSERT ... ON CONFLICT DO NOTHING`                                               |
| 最后消息 ID | final_message_id         | done 事件携带的已落库 assistant 消息 id，前端据此自检                    | `_broadcast_turn_end` payload                                                     |
| 预期末条消息  | expected_last_message_id | 前端发消息时携带的乐观锁，防"上一轮还没落库就发下一条"                            | `api/messages.py` 409 stale                                                       |
| 僵死      | Stall                    | 长连接还活着但长时间无事件（静默断流）                                     | 前端 stall watchdog                                                                 |
| 看门狗     | Watchdog                 | 定时检查状态并触发恢复的机制                                          | `App.tsx` + `datavibeApi.ts`                                                      |
| 心跳      | Heartbeat                | 平台定时推的存活帧                                               | translator `heartbeat` 事件                                                         |
| 中途流阻    | Mid-flow stall           | 阶段 4/5 chunk 输出中断但未 done                                | `isStalledMidFlow`                                                                |
| 迁移      | Migration                | 自研 SQLite schema 版本升级（v1→v13）                           | `src/migrations.py`                                                               |
| 可观测性    | Observability            | 日志/指标/trace 的统一埋点                                       | `src/observability.py`、`src/metrics.py`                                           |
| 上下文变量   | ContextVar               | asyncio 内按任务隔离的上下文存储（session_id/request_id）             | `src/observability.py`                                                            |
| 失败快速退出  | Fail-fast                | 启动时校验配置，错则拒绝启动                                          | `validate_for_startup`                                                            |
| 双写      | Dual write               | 本地 SQLite 与平台各自持久化并保持一致                                 | 全链路                                                                               |
| 状态回放    | State replay             | 断线后用 `turn_seq` 与已有文本重建 delta                           | `turn_resume` 事件                                                                  |

### 0.4 拿来就能用：简历项目描述模板（150/300 字两版）

**150 字精简版**（适合简历项目栏）：

> YS Insight DataVibe 研究工作流后端。基于 Python 3.12 + FastAPI + SSE 构建，是浏览器与 Agent 平台之间的实时网关。负责 Cookie SSO 鉴权、会话/配额/限流、平台事件流翻译转发，主导实现断连自动续播、孤儿回合对账、产物本地强持有三大可靠性机制，前端配套 5 次指数退避重连 + 双看门狗自愈。

**300 字详述版**（适合面试开场 2 分钟）：

> DataVibe 是面向战略研究的 AI 长时工作流。datavibe-backend 是它的后端网关：浏览器只能看到我们，不能看到平台。(1) 我把"一条消息 → 多 stage 长流程 → 实时回显"设计为 SSE-first 架构，用进程内 pubsub 按 session 广播事件（单 worker 前提）；(2) 针对"流断/重启不能丢结果"，设计了四层恢复：auto-continue 自动续跑、turn_resume 按 turn_seq 断点续播、recovery 轮询对账、启动 reconcile 孤儿扫描，并用 UNIQUE(session_id, turn_seq) 幂等落库；(3) 平台产物由本地 content_hash 增量抓取 + 墓碑容错强持有，前端可经同源接口取回；(4) 落地 Cookie SSO 滚动刷新、CSRF/白名单、报告配额 + token 信用 + 每用户限流的全链路治理；(5) 全仓带 23 个后端测试文件、前端 vitest/playwright 与 CI 质量门禁。设计上严格区分"已实现"与"演进方案"（多 worker 需引入 Redis pub/sub 与共享锁，见第 4 章）。

---

## 第 1 章 初识 DataVibe：业务全景、架构与选型依据

**本章读完应能回答**：

1. DataVibe 为用户解决什么问题，后端在整条链路上扮演什么角色
2. 一条消息从发出到出报告，经过哪几段（含失败/断连场景）
3. 为什么 SSE-first + 单 worker + 进程内 pubsub + SQLite 是当下合理的组合

### 1.1 一句话定位：DataVibe 解决什么、不解决什么

**解决**：让业务方（YS Insight 的战略/行研）用自然语言发起一份"多阶段研究工作流"，系统自动：检索资料 → 结构化分析 → 生成报告 → 沉淀为可分享的产物；同时保证这份"几分钟级、长流程、多产物"的任务在网络抖动、后端发布、平台重启下都不丢结果。

**不解决**：

- 不做大模型推理本身——推理/编排在 agent-skill-platform（Datavibe 专用 project/skill，即业务单元映射 `("datavibe_v2","datavibe-research-orchestrator")`）。
- 不做多租户社交功能、不做计费系统，只做"配额 + 信用 + 限流"三道闸。
- 不做横向可扩展集群——当前架构明确 **单 worker / 单副本**（详见 1.5 取舍），多副本属于演进方案。

一句话架构：`browser ←SSE+HTTP→ datavibe-backend ←HTTP/SSE→ agent-skill-platform`，datavibe-backend 是 **唯一出口网关 + 本地事实源**。

### 1.2 用户旅程与系统边界：一个完整 Turn 的生命周期

一次"研究" = 用户先发首条消息（platform 会分配 session），之后 datavibe 阶段 4/5 无 gate 自动多轮续跑，直到 workflow 真正 final。用一条 mermaid 时序图固定心智：

```mermaid
sequenceDiagram
    participant U as 浏览器(前端)
    participant B as datavibe-backend
    participant P as agent-skill-platform

    U->>B: POST /api/sessions {message...} (携带 expected_last_message_id)
    B->>B: 配额校验(403/402) / 限流(429) / 冲突检查(409/410)
    B->>P: 发起平台 run (start/stream 或 chat/stream)
    B->>U: 201 返回 session + first turn in-flight
    P-->>B: SSE 事件流(heartbeat/phase/state/tool_progress/text_chunk/...)
    B->>B: translator 翻译 + 进程内 pubsub 广播 + 增量落库
    B-->>U: GET /api/sessions/{id}/stream 实时收到同名事件
    Note over B,P: 每 turn 结束时 B 判断 auto_continue
    alt workflow 未完(无gate/无user action/仍in_progress)
        B->>P: 自动发起下一 turn ("继续"，继承 started_at_ms)
    else workflow 已 final
        B-->>U: done(auto_continue=false) + final_message_id
        B->>B: schedule_capture 抓平台产物 → 本地磁盘 content_hash upsert
        U->>B: GET /api/sessions/{id}/resources 读取镜像产物
    end
```

关键点：**前端只负责"把事件画出来"，后端负责"事件的可靠来源与持久化"**；"这一轮到底算不算完、要不要自动续跑"由后端 state 决定，前端只是忠实执行 done 帧里的 `auto_continue`。

### 1.3 整体技术架构：四段视角

```mermaid
flowchart TB
    subgraph Browser["浏览器 / datavibe-frontend (React19+Vite+TS)"]
        UI["三栏 UI / App.tsx"]
        API["datavibeApi.ts<br/>fetch + 事件总线"]
        SSE["openTypedEventSource<br/>重连状态机 + stall watchdog"]
        THINK["thinking 侧车流"]
    end

    subgraph Gateway["datavibe-backend (FastAPI 单 worker)"]
        HTTP["REST 层<br/>sessions/messages/resources/share"]
        SSE2["/stream /thinking<br/>subscriber 队列"]
        MID["中间件链<br/>request_id→security→csrf→sso_rolling→cors"]
        PUB["进程内 pubsub<br/>SUBSCRIBER_QUEUE_MAX=256"]
        REL["可靠性引擎<br/>auto-continue / turn_resume / recovery / reconcile"]
        DB[("SQLite WAL<br/>sessions/messages/user_quota/session_resources/share_links")]
        FS["结果镜像目录<br/>DATAVIBE_RESULTS_DIR"]
    end

    subgraph Platform["agent-skill-platform (Datavibe 编排)"]
        RUN["run: datavibe_v2/datavibe-research-orchestrator"]
        S1["Stage 1..5<br/>阶段 4/5 无 gate"]
    end

    UI --> API
    API --> SSE
    SSE2 --> SSE
    THINK --> SSE2
    HTTP --> MID
    MID --> PUB
    PUB --> SSE2
    REL --> PUB
    REL --> DB
    REL --> FS
    HTTP --> REL
    REL -->|HTTP/SSE 上游| RUN
    RUN -->|SSE 事件流 + resources| REL
```

### 1.4 关键链路：SSE 双向两段 + 三种断连恢复

平台对我们是"上游事件源"，我们对浏览器是"下游事件源"，中间由 `translator` 承担**协议翻译 + 状态维护 + 持久化决策**。

```mermaid
flowchart LR
    subgraph UP["上游段（平台 → 后端）"]
        A1["/start/stream（首turn）<br/>首帧即 session_id → bind_platform_run"]
        A2["/chat/stream（续turn）"]
        A3["/turn/status 轮询（恢复路径）"]
    end
    UP --> TR["translator.translate_platform_frame<br/>frame→事件类型"]
    TR --> BC["pubsub.broadcast(session_id, sse_event(...))"]
    BC --> SUB["下游 subscriber 队列(fanout)"]
    SUB --> WEB["/api/sessions/{id}/stream<br/>(EventSource)"]
    SUB -.轮询回放.-> WEB2["重连后 turn_resume 回放未发帧"]
```

三种断连恢复（后端视角）：

1. **浏览器流断**：浏览器重连 `/stream`，服务端若发现 turn 仍在 in-flight，从 `turn_seq` 断点续播（turn_resume），不重放已发消息。
2. **平台流断 / 后端重启**：平台把该 turn auto-resume 成 batch；本地 recovery 以 3s 间隔轮询平台至 180s，终态后把 message + resources + session_state 一次性对账落库并广播（RecoverOutcome: DONE/FAILED/TIMEOUT）。
3. **后端重启后孤儿 turn**：lifespan 里 fire-and-forget `reconcile_orphaned_turns`，并发上限 `DATAVIBE_RECONCILE_CONCURRENCY=4`，避免一拥而上打爆平台。

这四层（auto-continue / turn_resume / recovery / reconcile）的关系与差异是第 2 章亮点二的主线。

### 1.5 每个选型都有依据：技术选型与取舍表

| 决策        | 选择                                         | 为什么                                                  | 代价 / 演进                                                   |
| --------- | ------------------------------------------ | ---------------------------------------------------- | --------------------------------------------------------- |
| 浏览器推送     | SSE（`sse-starlette`）而非 WebSocket           | 单向下行足够；浏览器原生重连；可复用 HTTP 中间件鉴权/日志；cookie SSO 天然适配     | 前端自己做断连重连/心跳看门狗（项目已实现）                                    |
| 推送拓扑      | 进程内 pubsub（asyncio.Queue）非 Redis           | 单 worker 下零依赖、延迟最低；pubsub 代码 ~百行                     | **硬约束：只能单 worker/单副本**；多副本需改 Redis pub/sub + 共享 in-flight |
| 任务编排      | 不做本地队列，直接消费平台流                             | 平台是状态权威（auto-resume）；本地只做翻译/持久化/恢复                   | 恢复逻辑复杂度前移，必须有幂等落库兜底                                       |
| 持久化       | SQLite + WAL + `aiosqlite`                 | 单机网关足够；零运维；文件即备份；读多写少                                | 未来多实例需 PostgreSQL（演进中）                                    |
| schema 管理 | 自研迁移 runner（13 版）非 alembic                 | 库只有 3~4 张表；迁移必须是纯内部、幂等、低依赖                           | 若扩到 PG 再评估 alembic（见 2.10）                                |
| 鉴权        | colab-sso-sdk Cookie SSO + rolling refresh | 内部系统，浏览器同源；cookie 才能驱动 SSE（无法加 Authorization header） | 需 CSRF 防护 + 白名单 + 401 页面导航区分                              |
| 限流/配额     | 每用户滑动窗口 + 报告配额 + credit                    | 内存实现简单、就地生效                                          | 多 worker 需共享计数（演进）                                        |
| 指标        | Prometheus client（HTTP + 业务指标）             | 标准可观测                                                | /metrics 公开端点                                             |

**单 worker 为什么能成立**：in-flight 表、subscriber 注册、refresh coalescing 全是进程内状态；Dockerfile 部署为单副本；README 与代码注释把"单 worker"列为显式架构不变量（违反即坏：两个 worker 各自持有不同的 `_inflight`，用户连到 B 却把消息发给 A，恢复对账会互相踩）。

### 1.6 后端怎么组织：FastAPI 分层与职责

```
src/
├─ main.py             # app 工厂、lifespan(启动校验/迁移/init 目录/reconcile/优雅关停)、中间件顺序、异常收敛、401 页面导航重定向
├─ config.py           # env→Settings 全局常量、resolve_business、fail-fast validate_for_startup、prod guard
├─ models.py           # SessionState / Message / ConversationSession（done 由 is_final 派生）等 SSE 契约模型
├─ auth.py             # SSO cookie 路由、current_user 依赖、dev fake-user、白名单
├─ security.py         # CSRF/安全中间件
├─ observability.py    # contextvars(session_id/request_id)、[sid=… req=…] 日志格式、滚动文件日志
├─ metrics.py          # Prometheus：HTTP 指标 + 业务指标（biz_logins_total 等）
├─ ratelimit.py        # 每用户滑动窗口限流（依赖注入在 POST messages 上）
├─ credit.py           # credit_used_percentage（clamp 0..100, round 2）、token 超限判断、per-user override
├─ pubsub.py           # subscribe/broadcast/register_producer/cancel_all_producers、sse_event 序列化
├─ migrations.py       # v1..v13 自研迁移（含"为什么不用 alembic"注释）
├─ urls.py             # resource_download_url 同源反代路径（不变量：浏览器永远不见平台 URL）
├─ results.py          # capture_resources(content_hash diff + partial 落盘 + tombstone=3)
├─ streaming/
│  ├─ producers.py     # run_streamer/run_skill_streamer/finally(auto-continue)/recovery/reconcile
│  ├─ recovery.py      # recover_run(轮询对账) + RecoverOutcome + _apply_recovered_session_state
│  ├─ translator.py    # 平台帧→事件类型翻译 + 计数/token/credits 累加 + done 落库
│  ├─ thinking.py      # 推理侧车缓冲 + _THINKING_BUFFER_CHAR_CAP=128KB
│  ├─ state.py         # _TurnState(__slots__) + _inflight 注册表 + thinking_topic(sid)
│  └─ _idle.py         # 空闲超时保护帧
├─ sessions/           # repository(绑定 run/update session)、messages(幂等 add)、quota、connection、users
├─ agent/              # 到平台 HTTP 客户端：runs/resources/streams
└─ api/
   ├─ sessions.py      # CRUD + confirm-done + interrupt + _to_status_response 单中心 panel
   ├─ messages.py      # POST messages：队列化、409/410、spawn first/continued turn
   ├─ stream.py        # GET /stream（含 reconnect replay、_should_close_after）与 GET /thinking
   ├─ resources.py     # 同源产物镜像列表/下载（lazy _ensure_captured）
   ├─ share.py         # 分享链接（短码/base62/过期）
   ├─ auth_me.py       # /sso/auth/me → credit_used_percentage + has_access
   ├─ client_logs.py   # 前端日志回传
   └─ health.py        # /health /ready
```

分层原则（代码注释里反复出现）：**api 层只做协议；streaming 层做状态机与恢复；sessions 层做持久化原子性**。例如 `repository.update_session` 被标注为 "test-only compatibility wrapper"，避免业务代码摸到两条写路径。

### 1.7 前端怎么组织：React 19 + Vite + Tailwind

```
src/
├─ App.tsx                  # 1559 行：三栏布局 + sendMessage + 本地恢复信号 + 双看门狗
├─ services/
│  ├─ datavibeApi.ts        # fetch 封装 + openTypedEventSource(重连状态机) + 错误类映射
│  ├─ sseDispatch.ts        # applySseEvent(event,ctx)：事件→handler 精确分发表 + 消息去重
│  ├─ streamingState.ts     # process-local UI 状态：phase 标签/默认态/thinking 占位池
│  ├─ sessionUtils.ts       # UIMode 推导(none|input|confirm|revise|retry|continue_nudge)
│  ├─ datavibeFormat.ts     # 显式 Stage/Gate/Status marker 解析 + fallback patterns
│  ├─ agentSkillTypes.ts    # 平台类型契约
│  ├─ chunkReload.ts        # 部署 chunk 失效自动 reload
│  ├─ clientLogShipper.ts   # 前端错误日志回传 /api/client-logs
│  └─ metrics.ts            # web vitals + turn.first_token_ms 等业务指标
├─ hooks/                   # useAuth(重试退避) / useSessionsStore / useChatTimer / useThinkingStream / useResourceHydration / useDocumentTitle / useOnlineStatus
└─ components/              # 27 个：StageGateChips、ResultPanel、ShareModal、MessageBubble、InFlightBubble、ErrorBoundary、Toast…
```

**架构要点**：

- SSE 连接不在独立 hook 里，而是 `App.tsx` 内联自动挂载（auto-attach effect：非 done && 非 loading && 未水合 && activeSession != null，且受 2s `recentlyClosedRef` 抑制），因为"何时连、何时断"与 UI 状态强耦合。
- `streamingState.ts` 存的是 **process-local UI 状态**，不是服务端权威；断线重建由服务端 `turn_resume` + 本地 `currentTurnStartedAt/lastDoneAt/replyMissingAt` 信号共同完成。
- localStorage keys 带 `ownerId` 前缀，防跨用户泄漏。
- Thinking 流走独立 hook（typing 16ms/400ms 节流），与主 SSE 解耦。

### 1.8 数据模型与持久化演进：SQLite 里的 4+1 张表

```mermaid
erDiagram
    SESSIONS ||--o{ MESSAGES : contains
    SESSIONS ||--o{ USER_QUOTA : counts
    SESSIONS ||--o{ SESSION_RESOURCES : owns
    SESSIONS ||--o{ SHARE_LINKS : shares
    USERS ||--o{ SESSIONS : owns
    SESSIONS {
        string id PK
        string user_id
        string run_id
        string session_state_json  "is_final=单一事实源"
        string title
    }
    MESSAGES {
        string id PK
        string session_id FK
        string role
        text content
        int turn_seq  "UNIQUE(session_id,turn_seq)"
        ts timestamp
    }
    USER_QUOTA {
        string user_id PK
        int completed_count
    }
    SESSION_RESOURCES {
        string session_id PK
        string resource_id PK
        string content_hash
        ts captured_at
    }
    SHARE_LINKS {
        string code PK "8位base62"
        string session_id
        ts expires_at "3天"
    }
```

**最重要的演进**（migrations v1→v13）：

- v3：删除列 `done` 的信任，改为从 `session_state_json.is_final` 派生 → **单一事实源**（避免双写漂移）。
- v5：引入 `user_quota`，回填已完成数量。
- v7：引入 `session_resources`，与父 session 级联删除。
- v13：`messages` 增加 `turn_seq`，建 `UNIQUE(session_id, turn_seq)` → 恢复路径用 `INSERT ... ON CONFLICT DO NOTHING` 幂等落最终 assistant 消息。
- 每次迁移都保持"纯内部、幂等、低依赖"，这是不用 alembic 的直接原因（见 2.10）。

### 1.9 接口怎么定契约：REST 清单 + SSE 事件 + 错误编码

**REST（节选，全部同源）**：

| 方法        | 路径                                           | 语义                                                                                                                             |
| --------- | -------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------ |
| POST      | /api/sessions                                | 建会话（配额闸 403/402）                                                                                                               |
| GET/PATCH | /api/sessions/{id}                           | 查/改会话（含 `_to_status_response` 状态面板）                                                                                            |
| DELETE    | /api/sessions/{id}                           | 删除（级联清 session_resources 等）                                                                                                    |
| POST      | /api/sessions/{id}/messages                  | 发消息：限流 429、冲突 409（已有 in-flight）、stale 409（`expected_last_message_id` 不符，code=`stale_messages`）、410（`platform_session_expired`） |
| POST      | /api/sessions/{id}/confirm-done              | 用户确认已读完报告（前端 confirm-done banner）                                                                                              |
| POST      | /api/sessions/{id}/interrupt                 | 中断当前 turn                                                                                                                      |
| GET       | /api/sessions/{id}/resources（/{resource_id}） | 同源产物镜像读                                                                                                                        |
| POST      | /api/share；GET /short/{hash}                 | 分享资源文件：hash 8 位 base62、TTL 3 天、owner 恒放行、首访者原子认领、过期 410 / 越权 403                                                               |
| GET       | /sso/auth/me                                 | `credit_used_percentage` + `has_access`                                                                                        |
| POST      | /api/client-logs                             | 前端日志回传（204）                                                                                                                    |
| GET       | /health /ready /metrics                      | 存活/就绪/指标（metrics 公开）                                                                                                           |

**SSE 主事件（后端→前端）**：`phase / heartbeat / tool_progress / tool_progress_done / text_chunk / state / warnings / summary / turn_end / request_end / error / done`（done 帧含 `auto_continue`、`terminal_reason`、`final_message_id`）；`resources` 在抓取产物后广播。平台原始 `tool_use / tool_result` 被 translator 隐式忽略（不暴露内部工具调用细节）。另有**连接层事件**由 `/stream` 直接管理：`session_state`（连接即回放最新状态）、`message`（末条 assistant 消息回放）、`turn_resume` / `turn_idle`（恢复/空闲语义）、`ping`（30s 空闲保活）。

**SSE Thinking 侧车事件**：`thinking_delta / thinking_full / done / error`；缓冲上限 `_THINKING_BUFFER_CHAR_CAP = 128 * 1024`，超过只广播增量不堆积全文。

**统一错误语义**：前端 `UnauthenticatedError`(401) → 静默 refresh 一次再重试；`RateLimitedError`(429 带 retryAfterSeconds)；`CreditExhaustedError`；`ServiceUnavailableError`(503)；`ConflictError`(409)；`StaleMessagesError`(409 code=stale_messages)；`SessionExpiredError`(410 code=platform_session_expired)；`BackendUnreachableError`；`ResponseValidationError`。`TERMINAL_ERROR_CODES = {content_policy, csip_invalid_marker}` 决定是清状态还是保留部分输出。

### 1.10 工程化怎么保证：测试、质量门禁与指标

- 后端 tests 目录 23 个测试文件，覆盖：恢复、断连、配额/限流/信用、CSRF、白名单、SSE 幂等、集成全流程、认证导航重定向等。
- 前端：vitest（datavibeApi/sseDispatch/streamingState/sessionUtils…）+ Playwright e2e（smoke / critical-flows）。
- CI：`project-health.yml`（测试 + 覆盖率徽章）+ `docker-release.yml` + CodeQL/Dependabot；`.semgrep/datavibe-arch.yml` 防架构越权；pre-commit 钩子 + `check_static_quality.py`。
- 指标：HTTP 指标（template label 收敛 cardinality）+ 业务指标（如 `biz_logins_total`），HTTPMetrics 为纯 ASGI 中间件。
- 代码里保留 2026-05-13 混沌实验 O1 的注记（发现阶段 4/5 无 gate 会卡死流程 → 引出 auto-continue）——面试讲"从事故到机制"的故事素材。

### 1.11 5 分钟跑通：本地启动与调试

```bash
# 后端（datavibe-backend）
git clone <repo> && cd datavibe-backend
bash scripts/install_private.sh   # 私有依赖 colab-sso-sdk（需 SSH key）
uv sync
SSO_DEV_FAKE_USER_ID=1 DATAVIBE_ENV=dev uv run uvicorn src.main:app --reload --port 8001

# 前端（datavibe-frontend，另一终端）
npm ci && npm run dev   # Vite 默认 5173，代理到 8001
```

说明：dev 环境可开 fake user 绕过真实 SSO；`DATAVIBE_RATE_LIMIT_PER_MIN=0` 可关限流便于联调。启动若配置非法，`validate_for_startup` 会让进程 fail-fast 退出并打印原因（prod 下 fake user 直接被 guard 拦下）。

### 1.12 项目边界：做了什么、没做什么、下一步

**已实现**：SSE 双向两段协议、单 worker pubsub、四层恢复可靠性、幂等落库、产物镜像强持有 + 同源下载、分享链接、配额/信用/限流、Cookie SSO + CSRF + 白名单、可观测与 CI 门禁、前端重连状态机 + 双看门狗。

**没做 / 演进中（答题务必区分）**：

- 多 worker 水平扩展（需 Redis pub/sub + 共享 in-flight + 跨进程锁）——设计有路径，未落地。
- PostgreSQL/Alembic——有明确演进论据（schema 变大、多实例），当前未落地。
- 全链路分布式 trace（当前是 contextvars + 结构化日志 + 指标，未接 OTel 全链路）——演进中。
- 计费/支付/多套餐——当前仅配额+credit 抽象。

### 1.13 验收题：读完这一章，你能不能答出这 3 个问题

1. 一条用户消息从发出到最终 done，中间可能经历几次"自动续跑"？触发条件是什么？
2. 为什么"单 worker + 进程内 pubsub"在代码里是硬约束？如果上两个 worker 会坏在哪一步？
3. `done` 到底关不关连接由谁决定？前端需要做什么、不需要做什么？

---

## 第 2 章 工程师的底气：十大亮点模块深拆

> 读法：每个亮点按"背景→实现→取舍/边界→追问提示"组织。先精读 2.1/2.2/2.6，再按兴趣扩展。

### 2.1 亮点一：SSE-first 协议与进程内 pubsub（单 worker 架构支点）

**背景**：浏览器需要看到 Agent 平台几十秒~几分钟的实时过程（阶段、工具进度、文本增量、心跳），同时产物最终要落到本地。选 SSE 而非 WebSocket 的理由：单向下行足够、浏览器原生 `EventSource` 自带断线事件、可完整复用 HTTP 鉴权/日志/CSRF 中间件、与 cookie SSO 天然兼容。

**实现**（`src/pubsub.py`）：

- 每 session 一个订阅话题；`subscribe(session_id)` 建有界队列 `SUBSCRIBER_QUEUE_MAX=256`；producer 广播 = 对每个订阅者 `put_nowait`。
- `sse_event(name, payload)` 统一封帧（`json.dumps(..., ensure_ascii=False)`），保证中文不被转义。
- `register_producer` / `cancel_all_producers` 在关停时给 producer 3s 优雅宽限。
- 广播是 **fire-and-forget**：不等待慢消费者。代价是队列满可能丢帧——丢帧由协议层兜底，而不是 pubsub 层（见 2.3 final_message_id、2.2 turn_idle）。

```mermaid
flowchart LR
    P["run_streamer / run_skill_streamer<br/>(生产者, 每 turn 一个)"] --> T["translator 翻译帧"]
    T -->|"pubsub.broadcast(session_id, event)"| Q1["订阅队列1"]
    T -->|"thinking:<sid>"| QT["thinking 订阅队列"]
    Q1 --> C1["/stream 客户端A"]
    Q1 --> C2["/stream 客户端B(多标签)"]
    QT --> TH["/thinking 客户端"]
```

**取舍/边界**：进程内 dict（`_inflight`、订阅表）意味着 **只有单 worker 才正确**。代码把"单 worker"当架构不变量反复注释：`pubsub` docstring 直接写 "single-worker"。Dockerfile 部署单副本，CI 不加多 worker 压测。多 worker 属于"演进方案"：要引入 Redis pub/sub、跨进程共享 in-flight（或改读 DB 判活）、并对"谁负责恢复"做 leader 选举/分布式锁。

**追问提示**：如果有人问"为什么不用 Redis 直接做 fan-out"——答：先解决 0→1 的正确性与运维成本，单 worker 下进程内队列延迟最低、逻辑最简；横向扩展的充分条件是先有真实瓶颈（当前单 worker 处理一个研究会话，CPU/连接数都远未到顶）。

**一句话作答**：SSE 决定了我能用最薄的机制完成"平台→后端→浏览器"两段单向实时流；进程内 pubsub 让单 worker 下按 session 的 fan-out 只有百行代码；所有丢失由上层协议（快照/去重/对账）负责。

### 2.2 亮点二：四层恢复可靠性引擎（本项目的"灵魂"）

**背景**：研究类任务分钟级，任一端抖动都可能让用户白等。恢复要回答四个问题：①多阶段流程会不会自己续上（auto-continue）？②浏览器断一下，过程态会不会丢（turn_resume 快照）？③后端/平台重启，结果会不会丢（recovery 轮询对账）？④后端冷启动后一堆半截 turn 怎么办（reconcile 孤儿扫描）？

```mermaid
flowchart TB
    A["用户 POST message"] --> B["run_skill_streamer / run_streamer 消费平台流"]
    B -->|"每 turn 结束 finally"| C{"_should_auto_continue<br/>!workflow_done && in_progress<br/>&& 无gate && 无user_action"}
    C -- true --> D["broadcast done(auto_continue=true)<br/>→ 前端保持连接 → spawn '继续'(继承 started_at_ms)"]
    C -- false --> E["broadcast done → 关闭连接<br/>schedule_capture 抓产物"]
    B -.平台/上游流断.-> R1["recover_run 轮询 3s × ≤180s"]
    R1 -->|"终态"| R2["落 message(幂等) + resources + session_state<br/>RecoverOutcome: DONE/FAILED/TIMEOUT"]
    R3["后端重启 lifespan reconcile_orphaned_turns<br/>(并发=4)"] --> R2
    R4["浏览器重连 /stream"] --> R5{"本地 inflight 仍在?"}
    R5 -- "是(producer活着)" --> R6["回放 session_state + 末条message<br/>+ turn_resume 快照(累计文本+elapsed_ms)<br/>+ phase/heartbeat/tool_progress"]
    R5 -- "否 且 is_orphaned_inflight" --> R7["lazy-heal: 就地 spawn_recovery_turn"]
    R5 -- "否(真空闲)" --> R8["turn_idle 帧 解除前端闩锁"]
```

**实现细节**：

- **auto-continue**（`_should_auto_continue`）：四个条件**全**满足才续——`workflow_done=False`、最新 state 是 `status="in_progress"`、`gate_id is None`、`user_action_required=="none"`。datavibe 阶段 4/5 无 gate，若不做这层，流程在阶段边界必然卡死（2026-05-13 混沌实验 O1 发现）。平台侧 `max_turns`（默认 150，可按 project 覆盖）封死死循环。
- **done 语义唯一化**（`_broadcast_turn_end`）：在 `finally` 统一决定 auto_continue 并广播，返回决策给 spawn 点，"决策真源"与"续跑动作"永不漂移。前端在 `done(auto_continue=true)` 时 **不关 EventSource**，同一 socket 继续收下一 turn 事件——早期版本这里关过连接，`connect-replay` 不回放 assistant message，导致在重连窗口结束的 turn 结果从 UI 消失（源码注释记录了这段教训）。
- **turn_resume 快照**：重连订阅时若 turn 在飞，服务端回放 `accumulated_text` + 由后端时钟计算、浏览器时钟锚定的 `elapsed_ms`（`max(0, now_ms - inflight.started_at_ms)`），前端用 `Date.now() - elapsed_ms` 重建"已思考 Ns"计时器。为什么算好差值再下发？**浏览器时钟与容器时钟可能严重不同步，只有"同源时钟差值"才能在两侧平移**。工具进度行同理带 `elapsed_ms` 续跑。
- **recovery 轮询**（`recover_run`）：3s 间隔、180s 窗口；DONE 时把"最终 assistant message + resources + session_state"一次性对账落库再广播，message 用 `turn_seq` 幂等（`INSERT ... ON CONFLICT DO NOTHING`），用户看到的 in-flight 气泡被稳定替换而非重复；FAILED/TIMEOUT 都不写误导性的 final state。
- **reconcile 孤儿**：冷启动 `create_task` fire-and-forget，`DATAVIBE_RECONCILE_CONCURRENCY=4` 控并发。
- **lazy-heal**：`/stream` 订阅发现"in-flight 空 且 `is_orphaned_inflight(session)`"（本地无 producer、DB 却 in_progress、绑了平台 run）→ 就地 `spawn_recovery_turn`；它同步注册 inflight，紧接的 turn_resume 快照能接上，前端无缝续。这个兜住"启动 reconcile 还没扫到"与"恢复曾超时"的所有边角。

**取舍/边界**：四层机制部分功能重叠（都落"message 恰好一次"），重叠是**刻意**的——每层服务不同的触发时机，靠同一个 `UNIQUE(session_id, turn_seq)` 幂等兜底。代价是概念多、测试多（tests 里恢复/断连/stale/继续 turn 专测齐备），代码注释大量保留"为何加这层"的教训。

**追问提示**：被问"为什么不干脆在断流时立即失败让用户重发"——答：研究流程已烧了平台侧算力与用户额度，恢复的目标是"把已发生的工作变成已交付的结果"，而不是"让用户为基础设施抖动买单"。

### 2.3 亮点三：Turn 级幂等与"末条消息自检"（端到端消息不丢不重）

**背景**：事件流广播是 fire-and-forget，`message` 帧理论上可能因订阅队列满而丢；恢复轮询与实时 done 又可能对同一条 assistant 回复写两次。要用"DB 层唯一键 + 事件载荷自检"双保险。

**实现**：

- DB：migration v13 给 `messages` 加 `turn_seq` 并建 `UNIQUE(session_id, turn_seq)`；写入统一走 `INSERT ... ON CONFLICT(session_id, turn_seq) DO NOTHING`（用户消息无 turn_seq，为 NULL，SQLite 中 NULL 互不相等，天然不冲突）。
- 协议：每 turn 结束的 `done` 帧携带 `final_message_id`（该 turn 落库的 assistant 消息 id；无正文的终态则为 None，不携带以避免误触发恢复）。前端收到 done 后拿它对账自己的 transcript：**id 存在却没见过 → 判定 message 帧丢了 → 静默重取**，而不是把用户晾在空回合等手动刷新。
- 重连回放：每次（重）连接 `/stream` 都回放"会话最后一条 assistant 消息事件"（仅当 transcript 尾部确为 assistant，即确有刚完成的回复需要找回）；前端按 id 对 `message` 去重，回放已渲染过的消息是 no-op。

```mermaid
sequenceDiagram
    participant U as 前端
    participant B as 后端
    U->>B: GET /stream (重连)
    B-->>U: session_state(最新)
    B-->>U: message(末条assistant, 若尾部是assistant)
    alt turn 在飞
        B-->>U: turn_resume{accumulated_text, elapsed_ms}
        B-->>U: phase/heartbeat/tool_progress(可选)
    else 真空闲
        B-->>U: turn_idle{}
    end
    B-->>U: done{final_message_id, auto_continue,...}
    U->>U: 若 final_message_id 未见 → GET 重取该消息
```

**取舍/边界**：这套"服务端重放 + 客户端幂等"把断线一致性做成了 **对账式**（reconcile by id）而非"可靠传输"（每帧 ack），复杂度集中在两端各一处，代价是端到端最终一致而非实时严格序。

**一句话作答**：消息不丢不重不靠传输保证，靠"DB 唯一键做写幂等 + done 帧携带 final_message_id 做读自检"，重连回放全部对账、全部按 id 去重。

### 2.4 亮点四：推理侧车 Thinking（双通道 SSE + 128KB 环形缓冲）

**背景**：主 SSE 要的是"阶段/进度/结果"；原始推理过程（thinking）量大、噪音高、且只在用户展开侧边栏时才需要。若混在一个通道，主订阅者必须过滤 firehose。

**实现**（架构定稿 2026-05-11，代码注释可见）：

- **每 turn 一个后端消费者** `_consume_thinking` 读平台 `/thinking/stream`，把增量追加进 `_TurnState.thinking_buffer`（**deque**——长推理动辄 1w+ chunk，`list.pop(0)` 是 O(n)，会累计成 O(n²)），再 fan-out 到独立话题 `thinking:{session_id}`。
- `_THINKING_BUFFER_CHAR_CAP = 128 * 1024`：超限从头逐出，控制单 turn 推理内存。
- `/thinking` 端点订阅该话题：连接时先回放缓冲为**一个** `thinking_full`（前端 REPLACE 而非 append——否则 SSE 自动重连后 React state 未清、逐 chunk append 会重复），再转发实时增量。无 turn 在飞时返回 **200 + 单个 done** 优雅结束，而不是 404（404 会让每次刷新/自动挂载在浏览器 network 面板亮红，虽然业务上没问题）。
- 订阅端 UI：`useThinkingStream` 以 16ms/400ms 两级节流渲染，打字机效果不压主线程。
- 端到端：缓冲区重放解决"中途展开侧车只看到未来 token"的问题。

**取舍/边界**：128KB 上限意味着超长推理只保尾部窗口；产品决策是"过程轨迹可回看，但不必无限"。旧设计是每客户端直连平台 `/thinking/stream`——浪费上游资源且丢失 connect 前内容，2026-05-11 重构为"单消费者 + 本地缓冲 + 话题 fan-out"。

**追问提示**：被问"thinking 要不要入库"——答：当前是进程内缓冲 + 实时消费，不入库（库只存最终 message 与产物元数据）；若产品要求"审计完整推理过程"才需要落库，属演进项。

### 2.5 亮点五：产物 capture / 镜像强持有（content_hash 增量 + 墓碑 + 部分成功）

**背景**：研究报告等产物存在于平台侧，用户不该在平台抖动/清理后失去文件；同时浏览器**永远不能直连平台 URL**（鉴权只发生在 datavibe-backend 一处）。所以策略是：**本地强持有 = 事实源分离**（platform 是计算方，本地是交付方/镜像方）。

**实现**（`src/results.py` + `src/api/resources.py`）：

- workflow `done`（且 workflow 真正 final）后 `schedule_capture`：对平台返回的每个 resource，用 **content_hash** 与本地镜像做增量 diff——内容没变就不重下载，变了才更新，避免每次重复拉大文件。
- 落盘 `DATAVIBE_RESULTS_DIR/{session_id}/{resource_id}`，原子 `.partial` 临时文件 + `asyncio.to_thread` fsync。
- **墓碑容错**：资源连续消失达 `_GONE_TOMBSTONE_THRESHOLD = 3` 次才标记 gone，容忍平台侧的瞬时 404/延迟。
- **部分成功有效**：某些资源抓取失败不影响其余交付；capture 是 best-effort，不阻塞 done。
- 每 session 一把锁 + 任务强引用，防止 capture 协程被 GC。
- 读路径：`GET /api/sessions/{id}/resources`（及单资源）先 `_ensure_captured`（懒迁移：用户来读时才补抓，避免把平台拉回常规读路径，与 lazy-heal 同模式）；`FileResponse` 带安全的 `Content-Disposition`。
- URL 契约集中在一个 `resource_download_url()`（`src/urls.py`）：相对路径 + 同源，前端拼自己的 API base——模块注释写明架构不变量：**浏览器永不见平台 URL**。

**取舍/边界**：这是"镜像 + 懒补抓"，不是强一致同步；内容级 diff 在文件大且多时省流量。演进方向：加对象存储（S3/OSS）+ 版本化。

**追问提示**：被问"镜像和平台不一致怎么办"——答：以 content_hash 为唯一比对依据，读时懒补 + 写时墓碑，配合捕获任务强引用与 per-session 锁，一致性窗口只在"平台刚更新但本地未捕获"的短暂区间，且下一次读会自愈。

---

### 2.6 亮点六：前端 SSE 重连状态机与双看门狗（真正"生产级"的最后一公里）

**背景**：SSE 的弱点是没有内置 ack。浏览器原生 EventSource 会静默重连，但"连上了却没事件"（静默断流/stall）EventSource 感知不到——TCP 可能还活着（半开连接），服务端队列却死了或进程换了。同时后端把断连恢复全部做成"幂等对账"，前端必须配合：重连要快、要有限度、要会区分 401。

**实现**（`services/datavibeApi.ts` 的 `openTypedEventSource`）：

```mermaid
flowchart LR
    A["连接中断(transport_error)"] --> B{"首次?"}
    B -- 是 --> C["静默 refresh SSO 一次<br/>(attempt 归零再重试)"]
    B -- 否 --> D["指数退避重连<br/>base 1000ms → cap 30s<br/>≤5 次 (SSE_MAX_RECONNECT_ATTEMPTS)"]
    C --> D
    D -->|"重连成功"| E["stall 看门狗启动<br/>SSE_STALL_THRESHOLD_MS=15s<br/>每5s检查"]
    E -->|"15s 无任何事件"| F["计一次 consecutive stall<br/>>3 次(SSE_MAX_CONSECUTIVE_STALLS) 判死"]
    E -->|"有事件(含 heartbeat/ping)"| E
    F -->|"判死"| G["抛给 App：显示连接失效<br/>+ 走本地恢复信号"]
```

- 指数退避：`SSE_BACKOFF_BASE_MS=1000` 起、指数增长、cap 30s，最多 `SSE_MAX_RECONNECT_ATTEMPTS=5` 次。
- **第一次 transport_error 不直接重连**：先静默 refresh cookie（SSO access token 可能刚好过期导致 401），成功后再把 attempt 归零重试——区分"网络断了"和"会话过期了"。
- **stall 看门狗**：`SSE_STALL_THRESHOLD_MS=15_000`，每 `SSE_STALL_CHECK_INTERVAL_MS=5_000` 检查；每收到任意事件（含后端 30s 空闲 `ping`）都刷新心跳时钟并清零连续 stall 计数；连续 `SSE_MAX_CONSECUTIVE_STALLS=3` 次触发才算真死（防止"用户在认真读一条长报告，窗口安静 15s"被误杀）。
- **App 级第二只看门狗**（`App.tsx`）：本地恢复信号 `currentTurnStartedAt / lastDoneAt / replyMissingAt / replyRecoveryFailed`，配合 `REPLY_RECOVERY_DELAY_MS=10_000`：如果一次 turn 该结束却没结束（done 丢帧），10s 后前端主动触发恢复（重新拉最新状态 / 重连）；若多次恢复仍失败才把 `replyRecoveryFailed` 亮给用户。这对应后端 turn_idle 帧要解决的场景（geo 2026-06-11 事故：断线窗口错过终态帧 → loading 闩锁永不解除，计时器跑到几万秒）。

**取舍/边界**：看门狗阈值都是经验值（15s 安静窗口 + 3 次机会）；"长思考阶段天然安静"与"真死"之间的区分靠后端定时 `ping` 兜底——后端 30s 无事件就发 `ping`，所以 15s 内必有事件，误判窗口被压到几乎为零。演进：接心跳 metrics 做动态阈值。

### 2.7 亮点七：消息发送的双向乐观锁（expected_last_message_id）

**背景**：用户可能在上一条还在处理时就点发送（或快速连续两条）。若允许并发 turn 打给平台，平台侧多 run 会互相踩；若上一条其实还没落库（服务端重连窗口），前端基于旧 transcript 发"继续"，语义就错了。需要后端单一权威 + 前端显式声明的乐观锁。

**实现**：

- **发消息时携带 `expected_last_message_id`**：前端声明的"我以为的会话末条消息 id"。后端校验：若 DB 末条与其不符（说明前端落后/有并发写入），返回 **409 code=`stale_messages`**，前端收到后刷新 transcript 再提示用户重发——而不是静默地基于旧状态发出。
- **同会话并发互斥**：本地已有 in-flight turn 时，新 POST message 直接 409（Conflict）——同一研究会话一次只跑一个 turn。
- **会话过期/失效**：平台侧平台会话不存在 → **410 code=`platform_session_expired`**，前端提示用户该研究已失效（如平台侧被清理），不盲目重发。
- 配额/信用在发送请求开始就读一次（`is_user_over_quota`，`>=` 即拦），避免给已超限用户再排一个昂贵 turn。

**取舍/边界**：这套"声明的基线 + 后端校验 + 精确错误码"本质是**最后写入者显式声明**而不是最后写入者赢（LWW）。代价是前端每个发送点都必须正确传 `expected_last_message_id` 并处理三种冲突态；收益是用户消息与助理回复的顺序永不悄悄错乱。**追问提示**：被问"为什么 409 而不是直接合并"——答：研究会话的消息顺序影响语义（用户可能针对上一段结果追问），静默合并会造成"答非所问"。

### 2.8 亮点八：配额 + 信用 + 限流三道闸（把平台成本关进笼子）

**背景**：datavibe 每次研究都是平台侧真金白银的算力。要在**不用做完整计费系统**的前提下挡住三类滥用：超过生命周期额度（报告数/token 数）、瞬时刷接口（限流）、配置错乱导致的负额度。

**实现**：

- **双层配额**存在 `user_quota` 一行：`completed_count`（完成报告数）+ `cumulative_tokens`（累计 token），各自带 per-user override（`reports_limit`、`credit_limit_tokens`）。默认 `DATAVIBE_REPORTS_PER_USER=3`、`CREDITS_PER_USER=5`、`TOKENS_PER_CREDIT=1_000_000`。
- 计数原子 UPSERT（`INSERT ... ON CONFLICT ... completed_count = completed_count + 1 RETURNING`），`request_end` 事件累加 token/credits delta，`done` 触发 bump。
- `POST /api/sessions` 用一次 SELECT 同时取"报告数 + 报告上限 + token + token 上限"（单 RTT），超报告上限 → 403/402 语义清晰；发消息前读 token 超限 → 拦。
- **credit 抽象层**（`src/credit.py`）：`credit_used_percentage = clamp(cumulative_tokens / (CREDITS_PER_USER × TOKENS_PER_CREDIT) × 100, 0, 100)`，round 2，/sso/auth/me 下发，UI 右上角 CreditBadge 显示"已使用 90.25%"。为什么要独立模块？——配额模型将来可能变（付费档、时间窗），把"用户看到的概念"和"存储的原始 token"解耦，换模型不碰 schema 与调用点。
- **fail-soft**：per-user override 非正数 → 忽略用全局默认；全局配额配置成 0/负数 → 显示 0%、判"未超限"——一个错配的 0 不能悄悄把用户锁死或除零崩溃。
- **限流**（`src/ratelimit.py`）：滑动窗口计数（非令牌桶，实现更便宜），默认每用户 `DATAVIBE_RATE_LIMIT_PER_MIN=10`/分钟，`0` 关闭；429 带 retry_after；桶惰性 prune + sweep 控制内存（活跃用户 × 上限）。以 FastAPI 依赖注入挂在 POST messages 上，自定义依赖里做 per-user 判断。

**取舍/边界**：这是"硬上限"而非"弹性计费"——超了就拦，不做阶梯定价。演进：接入真实计费/套餐系统时把 credit 层换成计价服务。

### 2.9 亮点九：Cookie SSO + CSRF + 白名单 + 滚动刷新的"同源安全纵深"

**背景**：内部系统 + 浏览器原生 SSE 的组合决定鉴权只能走 **cookie**（EventSource 无法自定义 Authorization 头）。cookie 鉴权带来的三大义务：CSRF 防护、同源策略纪律、以及**过期 401 要区分"导航页跳登录"与"API 静默刷新"**。

**实现**：

- **身份**：colab-sso-sdk 的 cookie OAuth2；`current_user` 依赖从 cookie 解出用户；dev 可用 `SSO_DEV_FAKE_USER_ID` 假用户（prod guard 会拒绝 fake user 启动——fail-fast）。
- **滚动刷新 mode 2**（`install_sso_rolling_refresh(threshold_s=300)`）：access token 剩余 **<300s** 才在请求上 piggy-back 静默刷新，避免每个请求都打 SSO；单 worker 下进程内 refresh coalescing 才正确。
- **中间件顺序即纪律**：`request_id → security_headers → csrf → sso_rolling → cors → app`。RequestID 放最前让所有后续中间件/日志都带 id；CSRF（SDK `install_csrf_protection`，校验 `CSRF_ALLOWED_ORIGINS` 同源）在滚动刷新外层——语义是"先验明身份来源再考虑续期"。
- **白名单**（`require_whitelisted_user`）：`ACCESS_WHITELIST_USER_IDS` 空 = 关闭（默认）；开启时只有白名单用户能访问功能 API（sessions/messages/stream/share...），但 **`/sso/auth/me` 不被拦**——它返回 `has_access` 让前端展示"NoAccess"页面而不是裸 403。
- **401 的分流**（`_is_top_level_navigation`）：顶层导航请求 401 → 302 登录页；而 fetch/EventSource 的 401 由前端静默 refresh 处理。EventSource 属于 `no-cors` 语义，浏览器看不到 401 体，所以前端重连逻辑要配合后端"先 refresh 再 attempt=0"。
- 异常收敛：未处理异常返回**脱敏 JSON**（`detail: Internal server error` + `request_id`），用户可拿 id 报障，同时不泄漏堆栈。

**取舍/边界**：全部安全决策押注"同源 + cookie + 浏览器端 CSRF 协议"；外域/三方 App 接入需要换 token 模型（演进）。**追问提示**：被问"为什么不做 Authorization: Bearer"——答：SSE 的 EventSource 加不了自定义头；且内部产品同源 cookie 的安全面更小、实现更薄。

### 2.10 亮点十：SQLite 自研迁移 + 工程化质量门禁（"小而可靠"的工程观）

**背景**：schema 很小却演进得很凶（13 个版本：派生事实源、配额表、资源表、幂等键）。为什么不用 alembic？`src/migrations.py` 顶部注释写得很直白：schema 小（如今核心也就 3~4 张表）、迁移必须**纯内部 + 幂等 + 零额外依赖**（alembic 依赖树在私有依赖受限的部署里是实打实的负担）；等哪天迁到 PG 再上 alembic。

**实现**：

- 迁移表只记 `schema_version`，按版本顺序应用；每个版本是独立 SQL 单元；迁移对 SQLite 幂等（只跑一次）。
- 关键版本回顾：v1 建 sessions/messages（历史含 v2 命名调整）→ v3 `done` 列降级为派生（`session_state_json.is_final` 单一事实源）→ v4 归档标记 → v5 `user_quota` → v6 累计 token → v7 `session_resources` → v13 `turn_seq` + `UNIQUE(session_id, turn_seq)`（重启恢复去重的兜底）。
- **质量门禁**：后端 pyproject 配 Ruff + pyright（静态类型），pre-commit 钩子 + `scripts/check_static_quality.py`；自定义 `.semgrep/datavibe-arch.yml` 把"禁止越权访问/绕过架构"写成规则进 CI；`project-health.yml`（测试 + 覆盖率徽章）+ `docker-release.yml`（镜像发布）+ CodeQL/Dependabot；前端 husky + eslint + vitest + Playwright e2e。
- 测试风格：mock 平台帧做单元，`conftest` 起真实 app + SQLite 做集成（test_integration_full_flow 全链路）。

**取舍/边界**：自研 runner 换来零依赖，代价是没有 alembic 的自动 downgrade/autogenerate；靠"版本顺序 + 只前进"纪律 + 重启可恢复性弥补。演进信号：schema 进 PG / 需要多人协作迁移时，换 alembic（届时本 doc 的 v1..v13 全部可作 baseline）。

---

### 2.11 验收题：读完这一章，你能不能答出这 8 个问题

1. 进程内 pubsub 的丢帧窗口由哪些协议机制兜底？分别兜哪一层？
2. auto-continue 的四个条件是什么？平台 `max_turns` 在这里扮演什么角色？
3. `turn_resume` 为什么下发 `elapsed_ms` 而不是下发时间戳？
4. thinking 侧车为什么要独立话题、独立端点？无 turn 时为什么返回 200+done 而不是 404？
5. content_hash / 墓碑阈值(3) / 懒补抓，分别解决产物的什么问题？
6. 前端 stall 看门狗为什么敢用 15s 阈值？后端配合做了什么？
7. `expected_last_message_id` 防的是哪类错误？为什么不做 LWW？
8. 白名单为什么特意不拦 `/sso/auth/me`？

---

## 第 3 章 面试官一定会问的 25 道核心题（针对本项目）

> 答题体例：【结论】先给 1 句结论 →【原理】讲机制 →【取舍】讲代价 →【追问】可能的下一刀。
> 真实原则：涉及"演进/规划"的表述必须与"已实现"分开（文档中已明确标注），宁可说"这是演进路径"也不要把设计当已上线。

### 第一部分：项目总览题（5 题）——面试官了解项目的基本盘

**Q1. 用 3 分钟介绍这个项目。**

【结论】DataVibe 是 YS Insight 的战略研究工作流；datavibe-backend 是它的后端网关，把浏览器与 agent-skill-platform 之间的实时长流程安全、可靠地串起来。

【原理】①产品：用户一句话发起"多阶段研究"，系统跑出带阶段/工具进度/思考过程的实时流，最终沉淀为可分享的本地报告产物。②工程：SSE-first 双段管道（平台→后端翻译转发；后端→浏览器订阅广播），SQLite 本地持久化。③可靠性：断连自动续播、自动续跑、恢复对账、产物镜像，保证"用户永远拿得到结果"。

【取舍】我们把"复杂"集中在后端一处（单 worker + 进程内 pubsub + 幂等落库），前端只做忠实渲染与看门狗。换来极简部署；代价是横向扩展需要重构（见反压题）。

**Q2. 你们和 agent-skill-platform 的分工边界在哪？**

【结论】平台是"编排与算力"（真正跑大模型、跑多阶段流程），datavibe-backend 是"出口网关 + 事实源"（鉴权、会话、实时转发、本地持久化与产物镜像）。

【原理】datavibe 只是平台上一个业务单元映射：`resolve_business("datavibe")` → project=`datavibe_v2`、skill=`datavibe-research-orchestrator`。后端消费该 run 的 SSE（`/start/stream` 首 turn、`/chat/stream` 续 turn），翻译后广播；浏览器**永远不直连平台**，产物下载 URL 由后端同源代理（`urls.resource_download_url`）。

【取舍】平台把 turn 自动恢复成 batch 的能力是恢复机制的前提——我们信任平台"auto-resume"，但不信任它的可用性，所以本地再强持一份。

【追问】"如果平台加鉴权/改协议怎么办？"——答：平台访问集中在 `src/agent` 一个 client 包 + translator 一张映射表，协议变化只改这两处。

**Q3. 这个项目最难的三个技术点？**

【结论】①断线/重启下"不丢不重"的端到端恢复；②单 worker 下正确承载所有进程内状态；③前后端关于"done/turn_resume/看门狗"的契约同步。

【原理】①②都要求把"恰好一次"落到 DB 唯一键上、把"过程快照"做成可回放事件；③要求每次协议演进都要同时改两端并写回归测试（例如 done 关连接曾经丢结果、turn_idle 曾经让闩锁永不解除——都在源码注释留下事故记录）。

【取舍】难的不在"实现一个效果"，而在"枚举所有边角"——所以测试里 23 个后端文件有一半在打恢复/断连/并发/配额边界。

**Q4. 为什么用 SSE 而不是 WebSocket？**

【结论】下行单向 + 原生重连 + HTTP 中间件复用 + cookie 兼容，SSE 的短板（无 ack、静默 stall）我们全部用协议层补齐。

【原理】数据流是平台→用户的单向实时广播；EventSource 自动重连且能配 `last-event-id`；sse-starlette 直接复用 FastAPI 依赖与中间件；cookie 鉴权天然可用（WebSocket 升级握手在这套同源内部系统里没有额外收益）。

【取舍】双向需求目前不存在（interrupt 走普通 POST）。若将来要"用户→服务端高频推送"才需要评估 WebSocket/WebTransport。

**Q5. 完整走一次数据流（含状态存放）。**

【结论】POST message（配额/限流/冲突校验）→ spawn producer 连平台流 → translator 逐帧翻译并**只把该持久化的落 SQLite**，过程事件走 pubsub 实时广播 → turn 结束判 auto-continue 或 done → done 后 capture 产物到磁盘镜像。

【原理】状态分三层：进程内 `_TurnState`（进行中的文本增量/进度/缓冲，不进 DB）、SQLite（sessions/messages 终态 + user_quota 累计 + session_resources 元数据）、磁盘镜像（产物文件）。"正在飞"与"已落库"刻意分离，断线重连只回放 DB 与 `_TurnState` 快照。

### 第二部分：项目特色技术深度题（10 题）——面试官考察"真做过"

**Q6. auto-continue 是什么？为什么不直接在平台做？**

【结论】一 turn 结束若工作流还没 final 且处于"无 gate、无 user 提问"的 in_progress 阶段，后端自动发起下一 turn，让无 gate 的阶段 4/5 继续跑。

【原理】`_should_auto_continue` 四条件全满足才续；`_broadcast_turn_end` 在 finally 里广播 done 帧（携带 `auto_continue` 与 `final_message_id`）并返回决策给 spawn 点。平台用 `max_turns`（默认 150）兜底防死循环。

【取舍】"平台为何不自己连跑完"超出我们控制——平台的设计是"一次 turn 一个 run，跨 stage 需外部驱动"。auto-continue 是我们适配 Datavibe 无 gate 阶段的产物。它的边界：若平台改了 stage/status 常量名，`_should_auto_continue` 会静默失效（注释里写明了这个"脆弱点"，靠集成测试覆盖）。

**Q7. 断线重连后 UI 怎么无缝恢复？时钟问题如何解决？**

【结论】重连 `/stream` 时后端按序回放四样东西：最新 `session_state` → 末条 assistant `message`（若尾部是 assistant）→ in-flight 时发 `turn_resume`（累计文本 + `elapsed_ms`）与 phase/heartbeat/tool_progress → 空闲时发 `turn_idle`。前端按 id 去重并重建 UI。

【原理】时间差不在前端算：后端用**自己的**时钟算 `elapsed_ms = now - inflight.started_at_ms`，前端用 `Date.now() - elapsed_ms` 锚定后纯靠两次浏览器时钟差值 tick。因为浏览器时钟可能严重偏离容器时钟，直接传时间戳会在差时钟上算出负数/暴走计时。

【取舍】回放快照是"进程内状态"，后端重启后只能靠 DB 终态 + recovery 补；所以"跨重启的恢复"交给 reconcile/recovery，而不是 turn_resume。

**Q8. recovery / reconcile / lazy-heal 三个机制会不会做重复工作？**

【结论】都会"落同一条消息"，重复是刻意的：它们分别服务不同触发时机（流断当下、进程冷启动、用户恰好这时来读），用同一把幂等锁（`UNIQUE(session_id, turn_seq)`）保证并发安全。

【原理】recovery = 正在跑的 producer 挂了/5xx 后立刻轮询平台（3s×≤180s）；reconcile = 后端重启时扫描所有半截 turn（并发 4）；lazy-heal = 用户连 `/stream` 才发现孤儿会话时就地拉起恢复。三者共享 `recover_run`，产出 RecoverOutcome(DONE/FAILED/TIMEOUT)。

【取舍】重叠带来"看起来绕"。但如果只做启动 reconcile：运行中平台断流会无人接管；只做 recovery：重启后的孤儿无人扫。每一层都来自一个真实事故/场景，这是"可靠性是叠出来的"。

**Q9. 消息幂等怎么实现？SQLite 的 NULL 唯一性坑怎么绕的？**

【结论】平台给每 turn 单调递增的 `turn_seq`；本地 `messages` 建 `UNIQUE(session_id, turn_seq)`，assistant 终态消息走 `INSERT ... ON CONFLICT DO NOTHING`；用户消息 `turn_seq=NULL`，SQLite 中 NULL 互不相等，天然不与任何行冲突。

【原理】recovery 或重放若把同一条 assistant 回复写两次，第二条被唯一键挡住（rowcount=0 时走"查已有 id"分支返回既存消息）。同时 done 帧带 `final_message_id`，前端据此自检 message 帧是否被队列满丢掉。

【取舍】"以 turn 为幂等粒度"假设一个 turn 至多一条终态 assistant 消息——对 datavibe 成立；若未来一 turn 多条结构化消息，键要升级为 (session_id, turn_seq, kind)。

**Q10. 为什么强制单 worker？多 worker 要怎么改造？**

【结论】因为 in-flight 注册表、pubsub 订阅队列、SSO refresh 合并都是**进程内**状态；多 worker 时同一 session 的 turn 可能注册在 A、用户却连到 B。

【原理】坏例：worker A 收到 POST 并开始 producer，用户 EventSource 落到 B，B 查不到 inflight → 误判孤儿 → lazy-heal 再拉一份 → 双 producer 双写；即使靠 DB 唯一键不落重，UI 也会看到两路流。

【取舍】改造顺序（演进方案）：①状态上移——in-flight 改存 DB（加 lease 过期）或 Redis；②pubsub 换 Redis pub/sub（或 SSE 改为轮询 DB 变更）；③recovery/reconcile 加 leader 选举或分布式锁，避免两个 worker 同时 poll 同一 run；④限流/配额计数改共享存储。**当前单 worker 足够**（连接数与 CPU 远未到顶），所以这是"有路径、未实施"。

**Q11. thinking 侧车为什么值得单独讲？**

【结论】它把"用户可选看的原始推理"从"主流程进度"中剥离，做成独立通道 + 独立缓冲 + 独立 UI，主 SSE 不必为不看的用户过滤噪音。

【原理】单消费者读平台 `/thinking/stream`，chunk 进 `_TurnState.thinking_buffer`（deque，头逐出，`_THINKING_BUFFER_CHAR_CAP=128KB`），广播到 `thinking:{sid}` 话题；`/thinking` 订阅者先收一个 `thinking_full` 整体替换再收增量。无 turn 时返回 200+单 `done` 而非 404。

【取舍】128KB 上限=只保推理尾部。用户中途展开/刷新能看到此前全部推理，这是从"每客户端直连平台"旧设计（浪费上游 + 丢 connect 前内容）重构来的。

**Q12. 产物捕获的一致性怎么保证？**

【结论】本地是镜像，不是缓存：done 后按 content_hash 增量 upsert 到磁盘，读时懒补，失败连续 3 次才墓碑化，允许部分成功。

【原理】`capture_resources` 对每个 resource 比对 content_hash，没变不重下；`.partial` 临时文件 + `to_thread` fsync 保证原子落盘；`_GONE_TOMBSTONE_THRESHOLD=3` 容忍瞬时消失；per-session 锁 + 任务强引用防 GC 丢 capture。读接口先 `_ensure_captured` 懒迁移，把"平台→DB→磁盘"保持单向，不让平台回到常规读路径。

【取舍】镜像允许短暂滞后（写与读之间）；产品可接受，因为它换来"平台清理后用户文件仍在 + 浏览器不见平台 URL"。

**Q13. 前端怎么判断"这条流是真的死了"？**

【结论】双看门狗：传输层 stall 看门狗（15s 无事件 → 连续 3 次判死）+ App 层回复看门狗（10s 该 done 未 done → 主动恢复）。后端配合每 30s 空闲发 `ping`，保证"活着的流 15s 内必有事件"。

【原理】EventSource 检测不到"连接活着但无数据"（半开连接）。stall 看门狗每个事件都刷新时钟；读长报告造成的安静期由后端 ping 覆盖，避免把"用户在认真读"误判为"流死了"。判死后进入重连状态机（≤5 次指数退避 + 首次先静默 refresh）。

【取舍】阈值是经验值，不是自适应。演进：用 metrics 上每 turn 的静默分布做动态阈值。

**Q14. credit / 配额 / 限流三者怎么防滥用？为什么不干脆做计费？**

【结论】配额封"一生能用多少"（报告数 + token 池），信用是它的用户视图（百分比），限流封"瞬间能打多快"；三者在不同时间尺度上挡住成本失控。不做计费是因为当前是内部产品，只需"硬上限"。

【原理】发送前读一次 `user_quota` 判超（`>=` 拦截）；`request_end` 累计 token、done 后原子 bump 报告数；per-user override 优先于全局（`reports_limit`/`credit_limit_tokens`）；`credit_used_percentage = clamp(used/(5×1e6)*100,0,100)` round 2。fail-soft 保证错配的 0 不会锁死用户或除零。

【取舍】硬上限会误伤"正当但超额"的用户（无申诉通道）；演进：接入真实计费后把 credit 层换成计价服务，schema 不用动。

**Q15. 讲讲 SSO 与安全中间件的顺序，为什么 CSRF 在滚动刷新之前？**

【结论】顺序是 `request_id → security_headers → csrf → sso_rolling → cors → app`；CSRF 先验"请求来自可信同源"，滚动刷新后做"给身份续期"，顺序错会允许跨站请求借刷新通道续到合法 cookie。

【原理】cookie 鉴权下，CSRF 是同源防线第一关；`install_csrf_protection` 校验 `CSRF_ALLOWED_ORIGINS`，敌意 Origin 会在触发任何 `/oauth2/token` introspect/refresh 之前就被 403；滚动刷新（SDK `install_rolling_refresh`）在其内侧，只在可信请求上、token 剩余 <300s 时 piggy-back 续期。`current_user` 解 cookie → 白名单 `require_whitelisted_user` 拦功能 API 但不拦 `/sso/auth/me`（前端据此展示 NoAccess 而非裸 403）。

【取舍】这套依赖"浏览器 + 同源 + cookie"的信任模型，天然不适合开放 API/三方客户端；未来若开放平台，要并行走 Bearer token 通道。

### 第三部分：业务理解与扩展题（5 题）——面试官考察产品思维

**Q16. 为什么非要"本地强持有"平台产物？直接反代平台的下载 URL 不行吗？**

【结论】直接反代是"引用"，本地镜像才是"交付"。内部系统的可靠性承诺是"你的报告不会因为平台清理/抖动而消失"，引用型设计给不了这个承诺。

【原理】本地强持有把依赖关系从"运行时依赖平台可用性"变成"一次性同步 + 自愈式补抓"：content_hash 增量、墓碑 3 次、读时懒补、部分成功有效。同源下载还能把鉴权收口到一处（浏览器不见平台 URL，平台 URL 泄露面为零）。

【取舍】代价是磁盘与一次同步延迟。产品上"研究报告"本来就是低频高价值文件，这个成本完全可接受。

**Q17. `resolve_business` 的业务单元映射是什么？对扩展有什么意义？**

【结论】后端不写死"Datavibe"，而是维护一张 `business_id → (project, skill)` 映射表（datavibe → `datavibe_v2`/`datavibe-research-orchestrator`）。将来第二个产品线接入时，只需新增一行映射 + 对应配额项。

【原理】网关对平台的调用全部通过解析出的 project/skill 发起；配额、限流、业务路由都以 business 为维度。这层映射让"一个网关承载多个 agent-skill-platform 业务"成为可能。

【取舍】当前只服务 datavibe 一个业务，抽象略"超前"但成本极低（一处 config + 一个函数），换来的是扩展不需要改协议层。

**Q18. 前端怎么决定"这个阶段用户能不能输入"？**

【结论】前端不做硬判断，它从事件推导 UI 模式：`UIMode ∈ {none, input, confirm, revise, retry, continue_nudge}`，由 `sessionUtils.ts` 基于 `userActionRequired` / `blockingReason` / gate 状态推导；真正的"能否发送"由后端 `expected_last_message_id` + in-flight 409 把关。

【原理】例如 gate 等待 → confirm/revise；平台在问澄清问题 → input；turn 无 gate 且自动续跑 → 只读 none；阶段 4/5 chunk 输出停滞 → `isStalledMidFlow` 判 true → `continue_nudge` 引导用户点"继续"。UI 模式只是体验层，正确性永远在后端。

【取舍】把决策放后端会让前端 UI 复杂一点（要处理多种并发状态），但避免"前端以为能发、后端拒绝"的体验断层——两边的协议靠 409/410/429 精确错误码对齐。

**Q19. 报告数配额 3、信用 5×1M token 是怎么来的？如果让你调，你根据什么调？**

【结论】这些是产品初期的手工拍板值（env 可调）。如果让我调，我不会直接改数字，而是先看指标：每份报告平均 token 消耗的分布、转化漏斗（发起→完成的比率）、被 403/402 挡掉的真实请求数。

【原理】配额调优的正确输入是"真实用量的 P50/P90 + 业务目标成本"。工具已有：`biz_logins_total`、request_end 累计 token、quota 拦截日志都能直接支撑分析。把 per-user override 做成可配（`reports_limit`/`credit_limit_tokens`），意味着运营可以先给重点用户开白名单额度再全局放量。

【取舍】宁可先紧后松（误伤可申诉/可 override），不可先松后紧（超发成本收不回）——这是配额上线时的默认哲学。

**Q20. 分享链接怎么设计？安全上考虑了什么？**

【结论】`POST /api/share`（owner）生成一条分享记录：8 位 base62 `hash` 主键、默认 3 天过期；`GET /api/short/{hash}` 需登录后访问并触发 claim 逻辑；资源深链 `/api/sessions/{sid}/resources/{rid}?hash=xxx` 校验 claim 后才下发文件；过期 410、越权 403。

【原理】`share_links` 表语义清晰：owner 访问恒放行；`allowed_user_id` 为 null（未认领）→ 首个访问者**原子认领**（防链接二次转卖扩散）；已认领给某访问者 → 放行；其他 → 403。资源本就走同源下载并受 `current_user` 保护，分享因此是"服务端生成的临时授权视图"，而不是把鉴权外包给 URL 的长期可用性。

【取舍】3 天过期是产品拍板；可分享粒度目前是整份报告视图。演进：按资源/按页分享 + 撤销列表。

### 第四部分：反压题（5 题）——主动暴露不足，反而显得诚实

**Q21. 这套系统现在最大的技术债是什么？**

【结论】单 worker 架构本身和"所有状态在进程内"的耦合——它让当前实现简洁可靠，但也让横向扩展不是"加个副本"而是"一次架构改造"。

【原理】债的具体形态：①in-flight/订阅/refresh 合并都是进程内；②recovery/reconcile 没有跨进程互斥；③SQLite 单写者。叠加起来意味着流量上来后不能平滑扩容。

【取舍】我认可这个债的性价比：产品阶段"正确性 + 低运维" > "可扩展性"。但我会把它写进架构决策记录，并设定触发升级的信号（连接数/CPU/单日研究量阈值），而不是等故障来逼。

**Q22. 如果日活 ×100，你按什么顺序改造？**

【结论】顺序按"先消除单点正确性风险，再降本"：①状态上移：in-flight 存 DB（带 lease）或 Redis，先让多副本能安全共存；②pubsub 换 Redis pub/sub（topic 已按 session 划分，天然适配）；③配额/限流改共享存储（用户维度，量级可控）；④SQLite → PostgreSQL（多实例共享库）；⑤recovery 加分布式锁。若只是"并发请求"而非"多副本"，前三步顺序可变。

【原理】每一步都有独立的验证点（e.g. 双副本压测下无双 producer、无重复落库），改造期间旧架构保持可用——这是增量式演进而非重写。

【追问】"为什么不干脆现在就用 Redis/PG？"——答：增加依赖与运维复杂度换取当前用不到的容量，违背"让复杂度匹配真实负载"。

**Q23. 为什么不用 PostgreSQL + alembic？什么时候你会主动换？**

【结论】SQLite + 自研迁移是在"schema 小、单实例、零额外依赖"约束下的正确解；换 PG/alembic 的触发条件是约束变化而非流行度。

【原理】换的硬信号：①需要多实例并发写（SQLite 单写者）；②schema 复杂度/协作人数上来后自研 runner 维护成本超过 alembic 收益；③需要 PG 专有能力（行级锁语义、更严约束、扩展）。届时 v1..v13 的迁移全部可以作为 alembic baseline，历史投资不浪费。

【取舍】不换也有真实代价：缺少 autogenerate 对照与自动回滚，全靠纪律 + 重启可恢复性；这是当前规模下我接受的成本。

**Q24. 有没有线上事故可以讲讲？（考察真实性与复盘能力）**

【结论】有，而且源码注释里留下了三处"事故→机制"的演进证据，比背答案更可信。

【原理】①auto-continue 缺失 → 2026-05-13 混沌实验 O1 发现阶段 4/5 无 gate 会卡死流程；②done 关连接 → 早期实现里 turn 在重连窗口完成时结果从 UI 消失（connect-replay 不回放 message），于是改成 `_should_close_after` 让 `auto_continue` 时保持 socket 同一连接续流；③done/turn_idle 断线丢帧 → loading 闩锁永不解除、计时器跑到几万秒（2026-06-11），于是每次（重）连接都回放末条 assistant 消息 + 空闲时发 `turn_idle`，前端再加 10s 回复看门狗。

【取舍】复盘结论是统一的：**"终态事件"必须可重放、可对账**——任何 fire-and-forget 的终态通知在断线语义下都是 bug 来源。这三条成了本项目的可靠性纲领。

**Q25. 如果同事 review 你的代码，最可能批评什么？你怎么看？**

【结论】最可能被批的三点：①模块与注释密度高，很多"为什么"写成大段注释（可读性 vs 信息量之争）；②测试 mock 厚（mock 平台帧、mock EventSource），可能漏掉真实网络行为；③单 worker 约束让代码里反复出现"若多 worker 需 XXX"的演进注释，显得"为未发生的事操心"。

【原理】我的辩护：①这些注释几乎都对应真实事故，删了注释就丢了决策上下文；②厚 mock 换来的是快速、确定性、可并行；真实网络行为由集成测试 + 混沌实验（O1 就是例子）覆盖；③演进注释是"决策记录"，写清触发条件而非提前实现。

【取舍】我也会承认：如果项目要长期维护，会考虑把大段注释提炼进 `docs/`，代码里只留指针；并把演进注释收敛成一份 ADR，避免散落。

---

## 第 4 章 过来人的复盘：踩过的坑与演进路径

**本章读完应能回答**：可靠性不是加功能，是把每个"它不该发生却发生了"的场景变成机制。

### 4.1 时间线复盘（从源码注释还原的真实教训）

| 时间线索             | 现象                         | 根因                         | 沉淀的机制                                         |
| ---------------- | -------------------------- | -------------------------- | --------------------------------------------- |
| 架构期              | thinking 每客户端直连平台，刷新即丢已看推理 | 消费模型错误                     | 单消费者 + 缓冲 + 话题 fan-out（2026-05-11 定稿）         |
| 2026-05-13 混沌 O1 | 无 gate 阶段流程卡死在阶段边界         | 缺跨 turn 驱动                 | auto-continue + `max_turns` 上限                |
| 2026-06-09       | 多阶段刷新后"已思考"计时器回 0          | 每次 auto-stage 重新盖时间戳       | `started_at_ms` 跨 turn 继承                     |
| 2026-06-11       | 断线窗口错过终态帧 → 闩锁永不解除、计时几万秒   | done 帧 fire-and-forget 不重放 | 连接必回放末条 message + `turn_idle` + 前端 10s 看门狗    |
| 设计演进             | 恢复可能重复落同一回复                | 多机制共享写路径                   | v13 `turn_seq` 唯一键 + `ON CONFLICT DO NOTHING` |

> 注：以上"时间线索"来自代码注释保留的修复记录（日期、现象、关联 commit 均可溯源），讲事故时以注释为证，比自述更有说服力；若你并非亲历者，务必讲成"我读代码还原的复盘"，不要冒充亲历。

### 4.2 三句可迁移的心法

1. **终态必可重放**：任何"告诉用户结束了/失败了"的帧都要能被对账找回（重放 message / final_message_id / turn_idle）。
2. **写路径单点 + 幂等键兜底**：多恢复机制共享同一写函数，靠唯一键保证并发安全，而不是在每层各写去重。
3. **把"为什么"写进代码**：事故根因与决策上下文进注释/ADR，三周后的人（包括自己）才知道某个"看起来多余"的分支是干嘛的。

### 4.3 演进路线图（未来 / 设计推演，未落地）

- **多副本**：in-flight lease 化 + Redis pub/sub + 恢复加锁（见 Q22 顺序）。
- **PostgreSQL + alembic**：触发条件见 Q23；现有 v1..v13 作 baseline。
- **开放化**：Bearer token 通道（独立于 cookie/CSRF 的信任面）。
- **可观测升级**：OTel 全链路 trace（当前为 contextvars + 结构化日志 + Prometheus）。
- **计费化**：credit 抽象层替换为真实计价服务（schema 不动）。

---

## 答题速查卡（考前 1 小时过一遍）

| 可能被问          | 你的第一句                   | 记得补的关键词                               |
| ------------- | ----------------------- | ------------------------------------- |
| 这是什么项目        | YS Insight 战略研究工作流的后端网关 | SSE-first、单 worker、SQLite 强持有         |
| 为什么 SSE       | 单向 + 原生重连 + cookie 兼容   | 短板用协议层补齐（ping/看门狗/重放）                 |
| 最难的点          | 断线不丢不重 + 进程内状态正确性       | 四层恢复、turn_seq 幂等、final_message_id     |
| 消息怎么不重        | DB 唯一键 + ON CONFLICT    | v13、NULL 唯一性语义                        |
| 断线怎么恢复        | 重连回放四件套 + turn_resume   | elapsed_ms 后端算、浏览器锚定                  |
| 为什么单 worker   | 状态都在进程内                 | 演进：lease + Redis + 锁                  |
| 多阶段怎么跑完       | auto-continue           | 四条件、max_turns=150、_broadcast_turn_end |
| thinking 怎么设计 | 独立话题 + 128KB deque 缓冲   | thinking_full 替换语义、200+done           |
| 产物怎么保         | 镜像不是缓存                  | content_hash、墓碑 3、懒迁移                 |
| 前端怎么判死        | 双看门狗                    | 15s×3 stall、10s 回复、后端 30s ping        |
| 鉴权怎么做         | cookie SSO + 滚动刷新       | CSRF 先于 refresh、白名单不拦 auth/me         |
| 怎么防滥用         | 配额+信用+限流                | 单 RTT 双配额、fail-soft、429               |
| 最大技术债         | 单 worker 耦合             | 有路径未实施，说清触发条件                         |
| 线上坑           | 三件事故→机制                 | O1 卡死、done 关连接、turn_idle 闩锁           |

---

## 附录 A 成稿自评（先整体、后局部）

> 本节按任务要求对本文档做自评，维度：完整性 / 准确率 / 学习友好度 / 排版讲解清晰度。
> 口径说明：评分带主观性，用于暴露短板而非自我辩护；"B/C 级事实"清单是建议你（读者/作者）在考前二次核对的部分。

### A.1 成稿概览

| 项目        | 数值                                                                                  |
| --------- | ----------------------------------------------------------------------------------- |
| 文件        | `datavibe-backend/DataVibe项目面试逐字稿.md`                                               |
| 规模        | 约 960 行 / 5.2 万字符                                                                   |
| 结构        | 封面元数据 → 阅读路线图 → 第0章(术语+简历) → 第1章(全景) → 第2章(十亮点) → 第3章(25 Q&A) → 第4章(复盘) → 速查卡 → 本附录 |
| mermaid 图 | 8 张（链路时序/架构/恢复/重连/事件流等）                                                             |
| 验收题       | 第1章 3 题、第2章 8 题                                                                     |
| Q&A       | 25 题，四段式【结论】【原理】【取舍】【追问】                                                            |
| 事实来源      | datavibe-backend/src 逐文件核对 + datavibe-frontend/src 关键服务核对 + 参考模板体例                  |

### A.2 整体评估（第一层）

| 维度     | 评分(10) | 判断依据                                                                         | 短板                                                                 |
| ------ | ------ | ---------------------------------------------------------------------------- | ------------------------------------------------------------------ |
| 完整性    | 9.0    | 覆盖业务/架构/选型/代码分层/数据模型/接口契约/指标/工程质量/十亮点/25QA/复盘/速查，含"演进"与"已实现"分离标注             | 前端组件级细节与测试/e2e 具体断言未展开；metrics 只举例未穷举指标名                           |
| 准确率    | 8.8    | 关键常量、端点、中间件顺序、recovery/reconcile/auto-continue 语义均直接取自源码并二次核对；"时间线复盘"均出自代码注释 | 前端若干状态机细节为前轮阅读结论，本会话未逐行复核（见 A.4 待确认）；个别产品参数（配额默认值等）为 env 默认而非线上真实值 |
| 学习友好度  | 9.0    | 阅读路线图 + 术语表(带出处) + 每章验收题 + QA 模板化 + 速查卡；真实原则提示（事故按注释还原、不冒充亲历）                | 术语表 40+ 条对纯新手仍偏密，可再按"必背/了解"分层                                      |
| 排版讲解清晰 | 8.5    | 每亮点固定"背景→实现→取舍/边界→追问提示"，关键流程均配 mermaid，表格统一                                  | 部分 QA 密度高（一段多要点），未做成"一句结论先行 + 分点展开"的严格体例；mermaid 在部分阅读器需插件渲染       |

**总评**：作为"面试逐字稿"而非"源码导读"，本文在"讲人话 + 给证据 + 区分真伪"上达标；最需要注意的是 **B/C 级事实**（A.4）与"演进≠已实现"的表述纪律——这也是文档反复强调的。

### A.3 局部评估（第二层，逐章/逐模块）

| 模块          | 完整性 | 准确率 | 友好度 | 排版  | 主要扣分点 / 说明                               |
| ----------- | --- | --- | --- | --- | ---------------------------------------- |
| 封面 + 阅读路线图  | 10  | 10  | 9   | 10  | 定位清晰；读者画像可再给一版"非后端岗"对照                   |
| 第0章 术语 + 简历 | 9   | 9   | 8.5 | 9   | 术语覆盖全；缺"术语→章节锚点"链接                       |
| 第1章 全景      | 9.5 | 8.5 | 9   | 9   | 接口表/REST/事件/数据模型齐全；个别状态语义属 B 级（见下）       |
| 第2章 十亮点     | 9.5 | 9   | 9   | 8.5 | 亮点质量高；2.9/2.10 密度大，可拆节；mermaid 8 张集中在前半章 |
| 第3章 25 QA   | 9   | 8.8 | 9.5 | 8.5 | 覆盖常见追问；业务题部分靠推演而非工程结论（如实标注）              |
| 第4章 复盘      | 8.5 | 9   | 9   | 8.5 | "时间线"素材价值高；未铺开每次事故的复现/修复合集               |
| 速查卡         | 9   | 9   | 10  | 9   | 考前记忆面好                                   |

### A.4 事实分级与"待人工确认"清单（重要）

按可信度给文中论断分级，考前请对 **B/C 级** 做一次人工抽查（有源码在手，10 分钟可验）：

| 级   | 含义                 | 典型条目（已实现，基本可信）                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| --- | ------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| A   | 本会话直接读源码/注释核实      | `SUBSCRIBER_QUEUE_MAX=256`、`_RECOVERY_POLL_INTERVAL_S=3.0`/`_RECOVERY_TIMEOUT_S=180.0`、`_RECONCILE_CONCURRENCY`(env=4)、`_THINKING_BUFFER_CHAR_CAP=128KB`、`_GONE_TOMBSTONE_THRESHOLD=3`、`UNIQUE(session_id,turn_seq)`、`ON CONFLICT DO NOTHING`、中间件顺序与 CSRF/rolling 语义、REST 路由清单、share 表 claim 语义与 410/403、quota 403/402、recovery 模块 docstring、lazy-heal 触发条件、turn_resume/elapsed_ms 时钟方案、`_should_auto_continue` 四条件、`final_message_id` 语义、auto-continue 教训(O1/关连接/turn_idle)、`resolve_business` 映射与 credit 公式、ratelimit 默认 10/min |
| B   | 前轮阅读结论 + 本会话未逐一复核  | 前端 `sseDispatch` 事件→handler 精确表、`TERMINAL_ERROR_CODES`、`UIMode` 全枚举语义、`App.tsx` 本地恢复信号四元组、`chunkReload`/`clientLogShipper` 细节、translator 忽略 `tool_use/tool_result` 的完整帧集合、thinking 事件名集合、`/sso/auth/me` 返回字段集合                                                                                                                                                                                                                                                                                                                    |
| C   | 推断/演进推演（文内已标注"演进"） | 多 worker 改造顺序、PG/alembic 触发条件、计费化替换、"share 防二次转卖扩散"的产品解读、配额默认值是否等于线上配置                                                                                                                                                                                                                                                                                                                                                                                                                                                            |

> 考前动作建议：①B 级抽 2~3 条对着 `frontend/src/services/sseDispatch.ts`、`translator.py` 看一遍；②把 C 级里你**不确定**的产品解读去掉或改口为"设计意图"；③数字（配额默认 3/5/1e6、10/min）仅代表 env 默认，若你负责的是线上真实值，请以部署配置为准。

### A.5 成稿自查与已修正记录

成稿过程共做 4 类自查修正（可在 git 对比中看到痕迹）：

1. **编号修正**：第1章验收题 3 号误排为 "3.1" → 恢复为 "3."。
2. **契约补充**：SSE 主事件清单补"连接层事件"（session_state/message/turn_resume/turn_idle/ping），避免误导"协议只含平台帧"。
3. **准确性修正（安全）**：Q15 CSRF 与滚动刷新关系改为源码注释的精确表述（敌意 Origin 在任何 /oauth2/token 调用前被 403）。
4. **准确性修正（分享）**：分享链接由"短码+hash 双路由"更正为"单 base62 hash 主键 + claim 认领 + 单资源文件粒度"，路由统一为 `/api/short/{hash}`（以装饰器实际路径为准，模块 docstring 写法不一）。

（完）
