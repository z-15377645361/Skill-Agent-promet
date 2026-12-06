# datavibe-backend 架构

datavibe-backend 是 datavibe 产品的应用后端——给 SPA 前端提供会话 CRUD、SSE 流、SSO 鉴权，把研究工作流的执行委托给 `agent-skill-platform`，但**自己独占持有用户数据**。

本文档目标是让一个新工程师一周内能上手；只讲架构（**为什么这样**），不讲部署细节（在 [`DEPLOY.md`](DEPLOY.md)）或代码迭代规范（在 [`../CLAUDE.md`](../CLAUDE.md)）。

## 1. 系统上下文

```
                ┌───────────────────────┐
                │  Browser (SPA)        │
                │  datavibe-frontend    │
                └─────────┬─────────────┘
                          │  HTTPS：cookie auth
                          │  /be/api/*  + /be/sso/auth/*  + SSE
                          ▼
                ┌───────────────────────┐
                │  datavibe-backend     │
                │  (this service)       │     ◄── SSO cookie 引流
                │                       │         /be/sso/auth/login
                │  FastAPI · uvicorn    │─────► SSO（colab-sso）
                │  单 worker · 单 replica│
                └─┬───────────────────┬─┘
                  │                   │
        SQLite +  │                   │  HTTP / SSE
        本地磁盘   │                   │  /api/v1/sessions/*
                  ▼                   ▼
        ┌─────────────────┐   ┌──────────────────────┐
        │ DATAVIBE_DB     │   │ agent-skill-platform │
        │ DATAVIBE_RESULTS│   │ (compute — LLM、工作流) │
        └─────────────────┘   └──────────────────────┘
```

四个外部依赖、四种交互：

| 对端 | 协议 | 用途 |
|---|---|---|
| 浏览器 SPA | HTTPS + cookie + SSE | 会话 CRUD、消息发送、流式接收 |
| SSO（colab-sso） | OAuth2 + cookie | 登录 / token introspection / 登出 |
| agent-skill-platform | HTTP + SSE | 启动/继续工作流、抓取产物 |
| SQLite 文件 + 本地磁盘 | 本机 IO | 会话/消息/产物的真理来源 |

## 2. 核心设计原则

### 2.1 Platform 是 compute，datavibe 是 system of record

datavibe-backend 与 `agent-skill-platform` 的分工是**算力 vs 持久化**：

- platform 跑工作流、产报告（compute）。datavibe 不重复实现这些。
- datavibe **独占持有**会话、消息、产物的真理来源。**任何已完成会话不应再依赖 platform 的可用性**。

这条不是性能优化，是**正确性边界**：违反它意味着 platform 抖动 / TTL 清理 / 跨部署迁移 时用户的历史数据会"突然消失"，而修复路径不存在。

具体执行：

| 面向 | 规则 |
|---|---|
| **写** | 在线对话必须经 platform；datavibe 在 SSE `done` 那一刻把产物搬到本地存储（DB 行 + 磁盘文件）——这是 compute → record 的桥梁，不可省略 |
| **读** | 任何"读已完成会话"的接口（消息、报告、下载）**禁止触发 platform 调用**，只从 datavibe 自己的存储读 |
| **删** | DB 行 + 本地文件成对生死；platform 端 best-effort 通知（`cancel_run` 失败不阻断本地清理） |

加新功能前先回答三件事（也是 PR 自检 / review checklist）：

1. **datavibe 独占的数据？**（归档标志、quota 等）→ DB 直接写
2. **platform 的产物？**（报告文件等）→ SSE `done` 镜像本地 + 留 lazy 兜底；读路径只走本地
3. **in-flight 状态？**（stage / gate / 思考流）→ 走 SSE，但 `done` 帧必须把可持久化的部分落地

反模式（自查）：

- ❌ 列接口在 DB 空时直接回退 platform——把 platform 拉回读路径。正解：**懒迁移**（platform → 写 DB → 从 DB 读）
- ❌ 后台周期 poll platform 同步状态——既不可靠也违分层
- ❌ "运行中产物先广播、不入库"留作 done 时统一处理——turn 中断时中间产物永久丢失（done 帧没来）

### 2.2 单 worker / 单 replica（进程内状态）

`src/pubsub.py` 与 `src/streaming.py` 都用进程内 dict 维护 SSE 订阅者队列、活跃 producer、in-flight turn 状态——**跨进程不可见**。所以：

- `uvicorn --workers N (N>1)` 或 k8s 多副本会**直接坏**：A 进程的 producer 广播事件落在 A 的 dict 上，订阅者请求被 LB 命中到 B 进程，永远收不到。
- 同 session 跨副本能并发跑两个 producer，对 platform 双倒挂、对前端双广播。

**当前选择**：单 worker 单 replica。datavibe 是内部研究工具，量级足够。何时该换实现 / 怎么换见 §7。

## 3. 模块布局

按业务/职责划分。三大核心域（`agent` / `sessions` / `streaming`）是**包**，按子职责拆分内部文件；其余是单一职责的扁平模块。

```
src/
├── main.py            FastAPI app 工厂 · lifespan · middleware 装配
├── config.py          env 解析 + 启动校验
├── auth.py            SSO 路由挂载 · current_user 依赖
├── security.py        CSRF 中间件 · 响应安全头
├── observability.py   request_id contextvar · 日志格式
├── ratelimit.py       POST /messages 每用户滑窗限流
├── pubsub.py          进程内 SSE 注册表：订阅者 + 活跃 producer
├── results.py         平台产物本地镜像（DB 行 + 磁盘文件 + capture）
├── migrations.py      自研 schema migration runner
├── credit.py          用户级 token 配额（读）
├── models.py          Pydantic schema（API request/response + ConversationSession）
├── urls.py            URL helper（download URL 重写）
│
├── agent/             HTTP/SSE 客户端 → agent-skill-platform
│   ├── __init__.py    re-export 公共 API + 保留 httpx 给测试 monkey-patch
│   ├── client.py      共享 httpx 连接池 + close_pool
│   ├── runs.py        start_run · poll_run · continue_run · cancel_run
│   ├── streams.py     start_stream · stream_chat · stream_thinking
│   │                  + StreamingDisabledError + SSE 字节解析
│   └── resources.py   get_run_resources · fetch_resource_stream
│                      + ResourceNotFoundError
│
├── sessions/          SQLite 持久化层
│   ├── __init__.py    re-export 公共 API（含 _connect 给 results.py 用）
│   ├── connection.py  _connect context manager + init_db + WAL/FK pragmas
│   ├── repository.py  sessions 表 CRUD + 状态 mutator
│   │                  （create/get/list/delete/bind_platform_run/set_archive_flag…）
│   ├── messages.py    add_message · get_messages
│   └── quota.py       user_quota 表（report 计数 + 累计 token）
│                      + bump_session_and_user_tokens（热路径）
│
├── streaming/         SSE producer + 平台帧 → 前端事件翻译
│   ├── __init__.py    re-export 公共 API
│   │                  + 在包级别挂载 agent 的 stream_* 让测试可 patch
│   ├── state.py       _TurnState + _inflight 注册表 + thinking_topic
│   ├── translator.py  translate_platform_frame（纯化的帧翻译）
│   ├── thinking.py    _consume_thinking（推理 sidecar fanout）
│   ├── producers.py   run_streamer + run_skill_streamer + auto-continue
│   │                  + spawn_first_turn / spawn_continued_turn 助手
│   └── _idle.py       帧级 idle-timeout 包装 + 错误广播（包内私有）
│
└── api/               HTTP 路由处理器
    ├── sessions.py    POST/GET/PATCH/DELETE /api/sessions
    ├── messages.py    POST /api/sessions/{id}/messages
    ├── stream.py      GET  /api/sessions/{id}/stream + /thinking
    ├── resources.py   GET  /api/sessions/{id}/resources(/{rid})
    ├── auth_me.py     GET  /sso/auth/me
    ├── health.py      GET  /health, /ready
    └── client_logs.py POST /api/client-logs
```

依赖箭头：`api/` → `streaming` / `results` / `sessions` / `credit` / `ratelimit` → `agent` → platform。`pubsub` 是 `streaming` 与 `api/stream.py` 共享的总线。

包内规则：子模块对外**只通过 `__init__.py` 暴露公共 API**——`from src import agent` / `from src.sessions import get_session` / `from src.streaming import spawn_first_turn` 这样的导入路径不变。子模块路径（`from src.agent.client import ...` 等）只在包内部使用，跨包调用一律走包顶层。

## 4. 关键数据流

### 4.1 首轮会话（用户的第一条消息）

```
POST /api/sessions                     → 创建 session 行（platform_session_id=null）
GET  /api/sessions/{id}/stream         ← SPA 先订 SSE（pubsub.subscribe）
POST /api/sessions/{id}/messages       → ① quota / rate-limit / 持久化 user 消息
                                         ② streaming.spawn_first_turn() 后台 Task
                                            ↳ HTTP→ platform /start/stream
                                            ↳ 首帧 session_id → bind_platform_run
                                            ↳ 起 thinking 旁路 Task
                                            ↳ 后续帧 → translate_platform_frame
                                               ↳ pubsub.broadcast 翻译后的事件
                                               ↳ 落 assistant 消息 / session_state
                                               ↳ done 帧：is_final=true 时
                                                   ↳ schedule_capture（fire & forget）
                                                      ↳ get_run_resources → 列表
                                                      ↳ fetch_resource_stream → 流式写盘
                                                      ↳ 原子 rename + 插 session_resources 行
```

关键点：

- POST /messages **同步返回 `queued`**，所有进度通过 SSE 推。
- producer 是后台 Task；SSE 订阅者通过 `pubsub` 中转，不直接握 producer。
- 首帧 `session_id`（平台分配的 run_id）必须被消费并 bind 到 datavibe session 行——后续 capture / cancel 都靠它。
- `done` 帧触发 `schedule_capture`——这是 §2.1 "compute → record 桥梁"的落点。

### 4.2 续轮对话

```
POST /api/sessions/{id}/messages       → ① poll_run 防 409（平台仍在跑则拒绝）
                                         ② streaming.spawn_continued_turn()
                                            ↳ HTTP→ platform /chat/stream
                                            ↳ 帧流程与 4.1 相同
```

继续轮不再需要 bind run_id（已经在）。`poll_run` 是弱依赖——平台不可达时 fallback 视为空闲继续走，让 SSE producer 自己暴露故障。

### 4.3 历史会话读取

```
GET  /api/sessions                     → SQLite 列表（cursor 分页）
GET  /api/sessions/{id}                → SQLite + messages JOIN（不内联 resources）
GET  /api/sessions/{id}/resources      → 1) 查 session_resources 表
                                         2) 空 + done + platform_session_id → 同步懒迁移
                                            （执行 capture 后再读一次）
                                         3) 返回行（download_url = /be/api/.../resources/{rid}）
GET  /api/sessions/{id}/resources/{r}  → 读 DB 行 + FileResponse 本地文件
                                         （行在文件不在 → 502 暴露给运维）
```

读路径**完全脱平台**，除了一次性的懒迁移（覆盖此 refactor 之前留下的归档会话）。

### 4.4 in-flight 重连（页面刷新后）

```
GET /api/sessions/{id}/stream  ← 订阅者重连
   ↳ pubsub.subscribe
   ↳ 如果 session.session_state 在 DB 里 → 先回放一帧 session_state
   ↳ 如果 get_inflight(session_id) 非空 → 回放 turn_resume + phase + heartbeat + 工具进度
   ↳ 然后进入正常事件循环
```

`_inflight` 是进程内 dict，承载"正在跑的这次 turn"的快照（accumulated_text、phase、thinking buffer 等）。刷新页面后 SPA 重订 SSE，靠这条回放路径补齐 UI，不需要 platform 重发。

### 4.5 删除

```
DELETE /api/sessions/{id}              → 1) 校验所有权
                                         2) pubsub.cancel_producer（停 in-process Task）
                                         3) agent.cancel_run（best-effort，HTTPError 吞）
                                         4) DB DELETE（CASCADE messages + session_resources）
                                         5) results.remove_results_dir（rmtree 磁盘）
```

## 5. 持久化

### 5.1 SQLite + 本地磁盘

| 真理来源 | 内容 |
|---|---|
| `${DATAVIBE_DB}` | 会话 / 消息 / session_state / quota / 报告产物元数据 |
| `${DATAVIBE_RESULTS_DIR}/{sid}/{rid}` | 报告产物字节流（与 `session_resources` 表行成对） |

两者**必须同卷同生命周期**——split-volume 会出现"DB 行在、文件不在"的 502。`docker-compose.yml` 和 `scripts/server_*.sh` 都按这个布局挂卷。

### 5.2 连接 + PRAGMA

`src/sessions.py::_connect()` 每次打开连接都设：

```python
PRAGMA foreign_keys = ON     # ON DELETE CASCADE 起作用
PRAGMA journal_mode = WAL    # 读写不互斥
PRAGMA synchronous = NORMAL  # WAL 模式下足够安全
PRAGMA busy_timeout = 5000   # 写锁竞争自然重试
```

没有连接池——每次 `async with _connect()` 都新开/关。单 worker 下浪费一次握手成本但简化了生命周期，没问题。

### 5.3 Schema migrations

`src/migrations.py` 是自研 50 行 runner（不用 alembic：方言只有 SQLite，表只有 5 张，没必要拉框架）。

- migration 在 lifespan 启动钩子里幂等运行
- **不允许编辑已发布的 migration**——append 一条新的 `Migration(version=N+1, ...)`
- 启动时并发安全：双 worker 同时跑 v=0 时，PRIMARY KEY 让一边 IntegrityError → re-read version 重试

当前 v1 → v7：

| v | 内容 |
|---|---|
| 1 | initial sessions + messages |
| 3 | drop dead columns（done 列并入 session_state.is_final）+ 消息复合索引 |
| 4 | is_archived 列（Library bin 持久化） |
| 5 | user_quota 表（终身报告上限） |
| 6 | cumulative_tokens（会话级 + 用户级 token 累计） |
| 7 | **session_resources** 表（本地产物镜像） |

### 5.4 产物 capture 的不变量

- **原子写**：`.{rid}.partial` 流式写入，fsync 后 `os.replace` 到最终名——崩溃不会留半文件
- **幂等**：每会话一把 `asyncio.Lock`；二次 capture 调用先查 DB 跳过已存在的 `(session_id, resource_id)`
- **失败容忍**：单文件 404 / 5xx / 磁盘错 → log + continue，下次访问再补
- **后台 Task 强引用**：`_pending_tasks: set[asyncio.Task]` + `add_done_callback(discard)`，避免 asyncio GC 掉协程

## 6. SSE 流式

### 6.1 In-process pubsub

`src/pubsub.py` 维护两个 dict：

```python
_subscribers: dict[str, list[asyncio.Queue]]  # session_id → 订阅者队列们
_active_producers: dict[str, asyncio.Task]    # session_id → 当前活跃 producer
```

广播 = 把事件塞进所有订阅者的 Queue。订阅 = 注册一个 Queue 取出来。**全在进程内**——跨进程不可见（详 §2.2）。

`_active_producers` 用于 "新 turn 抢占旧 producer"：spawn 新的之前 `cancel_producer` 把上一个 Task `.cancel()`，避免同 session 跑两路。

### 6.2 Producer 生命周期 + `_inflight`

`src/streaming.py` 暴露 `spawn_first_turn` / `spawn_continued_turn`，统一封装：

1. **同步**构造 `_TurnState` 并注册到 `_inflight`（关键：先注册再 `asyncio.create_task`，否则刚连上的订阅者会错过 `turn_resume` 回放）
2. 创建 producer Task，传入 state
3. Task 内部按帧消费 platform SSE，调 `translate_platform_frame` 翻译并广播
4. `done` / `error` / 超时 / 异常 → finally 块 `_unregister_inflight` + 取消 thinking 旁路

`_TurnState` 是 in-flight 重连的依据，承载：accumulated_text、summary_text、phase、heartbeat_label、open 的 tool 行、thinking 缓冲、`workflow_done` 标志。**不入库**（短生命，只为 SPA 刷新时回放使用）。

### 6.3 Thinking sidecar

平台另一路 `/thinking/stream` 提供推理过程文本。每个 producer **同步**起一个 sibling Task `_consume_thinking`，把帧分流到独立的 pubsub 主题 `thinking:<session_id>`，并 buffer 在 `_TurnState.thinking_buffer` 里。

前端通过 `GET /api/sessions/{id}/thinking` 订阅（与主 stream 是两个 SSE 连接）——挂上来时先回放 buffer 再追 live，所以页面刷新能看到完整推理。buffer 有字符上限，超出按 FIFO 丢弃头部。

## 7. 日志与可观测性

日志基础设施在 `src/observability.py`。两个 `ContextVar`（`request_id_var` / `session_id_var`）自动跨 `asyncio.create_task` 边界传播，所以一条 SSE producer 从 `POST /messages` 起跑到 10 分钟后写入最终消息，每行日志都带得回那次请求的 id。

### 7.1 行格式

text（开发 / 单机）：

```
2026-05-13T14:30:01 [sid=19c3e47…  req=a4b91f…] datavibe.streaming   INFO  continued turn started session_id=19c3e47… run_id=plat-7
```

`[sid=… req=…]` 是**固定槽位**，对应 `session_id_var` / `request_id_var`，未绑定时显示 `-`。槽位之外的变量字段一律走消息体的 `key=value`。

json（生产，`DATAVIBE_LOG_FORMAT=json`）：每行一个对象，必带字段 `ts`（ISO8601 UTC）/ `level` / `logger` / `msg` / `request_id` / `session_id`；异常带 `exc`。直接喂给 Loki / CloudWatch / Datadog。

### 7.2 Grep 工作流

按 session 追全链路（开发与生产都一样）：

```bash
# 开发
grep "sid=19c3e47" logs/datavibe.log

# 生产 JSON
jq 'select(.session_id=="19c3e477-8b55-4937-…")' logs/datavibe.log
```

按变量字段定位：

```bash
grep "workflow_done=True" logs/datavibe.log         # 找所有跑完的 turn
grep "user_id=1001" logs/datavibe.log                # 找特定用户的活动
grep "reason=quota_completed" logs/datavibe.log      # 找配额拒绝
```

### 7.3 Logger 命名

全部 `datavibe.<subsystem>`——`_OWN_LOGGERS = ("datavibe", "uvicorn", ...)` 一把锁定 level：

```
datavibe                 root
datavibe.agent.{client,runs,resources,streams}
datavibe.api.{sessions,messages,stream,resources,client,health}
datavibe.auth
datavibe.migrations
datavibe.pubsub
datavibe.ratelimit
datavibe.results
datavibe.streaming       producer + 翻译器 + thinking
```

绝对不要 `logging.getLogger(__name__)`——会解析成 `src.X.Y`，逃出 level 锁定。

### 7.4 消息体约定

变量字段一律 `key=value` 风格，**不要**嵌进散文。grep 友好是约束面：

```python
# ✅
logger.info("session deleted user_id=%d session_id=%s run_id=%s", ...)
logger.warning("session create rejected reason=quota_completed user_id=%d completed=%d cap=%d", ...)

# ❌
logger.info("user %d deleted session %s", user_id, session_id)
logger.info(f"rejecting: user {user.user_id} already at cap")
```

字符串值用 `%r` 加引号（`topic=%r`）；只要被嵌入消息的值可能含空格或特殊字符，都走 `%r`。

### 7.5 Level 用法

| Level | 用途 |
|---|---|
| `DEBUG` | 高频内部事件（平台短调用、SSE unsubscribe、新 turn 抢占式取消旧 producer）。生产关闭。 |
| `INFO` | 业务生命周期：session 创建/删除/归档、turn 启停、capture 落盘、用户完成报告。 |
| `WARNING` | 可恢复但运维需知：quota 拒绝、平台短暂 5xx 被吞、capture 单文件 404 跳过。 |
| `ERROR` | 不可恢复 + 用户已感知：streaming 端禁用、磁盘写失败、上游 4xx/5xx 串流中断。 |
| `EXCEPTION` | 未预期异常，自动带栈。 |

## 8. 已知约束 + 演进路径

短期不动、但条件成熟要重新决策的两件事：

### 8.1 单 worker → Redis pubsub

**何时回头**：并发 session 进两位数 / p95 受 CPU 拖累 / 业务要 HA 滚动升级。

**替换路径**：

- pubsub 换 Redis pub/sub（或 NATS），订阅者通过本地 channel 监听 Redis
- `_active_producers` 改 Redis `SETNX session_id leader_id` + TTL；抢锁失败的副本拒绝起 producer
- session 状态写入仍走数据库；pubsub 只做 fan-out

迁移成本中等：translator / producer 不动，只有 `pubsub.py` + 部署拓扑变化。

### 8.2 SQLite → Postgres

**何时回头**：上一项触发（HA 必须横扩） / 写 IO 受卷限制 p95 抖动 / 需要对 `session_state_json` 做查询统计。

**替换路径**：模型层已经够干净（pydantic + 行级映射），用 SQLAlchemy core 或 asyncpg 重写 `sessions.py` 的 ~12 个函数，路由层不动。**不要为这件未来事件提前抽象**。

### 8.3 中间产物可丢失

`warnings` 事件里推的 in-run 产物只走 SSE 广播，**不入库**——turn 异常中断时永久丢失。当前可接受（最终产物在 `done` 帧 capture），将来若出现"必须留中间快照"的需求，需要在 `translate_platform_frame` 的 `warnings` 分支同时写库。

### 8.4 自重启续跑

datavibe-backend 自己重启（部署 / OOM / crash）时，进程内的 producer task 与 `_inflight` 全丢，但平台那轮工作流仍在跑（compute 侧 auto-resume 成 batch）。`streaming/recovery.py::recover_run` 是「恢复一个 run」的唯一权威——轮询平台到终态后把 message + resources + session_state 对账回本地，三态返回 `RecoverOutcome`。三个触发点共用它：producer 流断 except、lifespan 启动 `reconcile_orphaned_turns()`、`/stream` 连接 lazy heal。孤儿判定 `is_orphaned_inflight` 必须排除 gate 暂停 / 等用户的会话。失败靠 lazy heal 重放 `error`，不持久化误导性 `session_state`。完整设计（含失败分流、去重锁、out-of-scope）见 `docs/superpowers/specs/2026-06-04-restart-turn-recovery-design.md`，迭代规范见 `../CLAUDE.md §4`。
