# datavibe-backend — Claude Code 指引

迭代/重构前先读这一页。规则按"不可妥协 → 一般约定 → 工具链"排序，违反会被 PR 卡住的优先放最前面。

---

## 0. 核心原则（不可妥协）

> **Platform 是 compute，datavibe 是 system of record。**

`agent-skill-platform` 跑 LLM/工作流（算力），datavibe-backend 独占持有"会话 + 消息 + 产物"的真理来源。**已完成会话的任何读路径都不应再依赖 platform 的可用性**。

完整论证、当前实现锚点、反模式 checklist：见 [`docs/ARCHITECTURE.md` §2.1](docs/ARCHITECTURE.md)。

### 加新功能/接口前先回答的三件事

| 数据性质 | 处理方式 |
|---|---|
| datavibe 独占（会话、消息、归档、quota、UI 偏好） | DB 一手持有，不碰 platform |
| platform 产物（报告文件、metrics） | SSE `done` 时镜像到本地（DB 行 + 磁盘） + 读路径**仅走本地** + 留 lazy 兜底首次访问 |
| in-flight 状态（stage、gate、思考流） | SSE 推送；**`done` 帧必须把可持久化的部分落地**，否则下次访问就退化成依赖 platform |

### 写新代码时的反模式自检

- ❌ "列接口在 DB 空时就 fallback 调 platform 直读" —— 把 platform 重新拉回读路径
- ❌ "后台定时 poll platform 同步状态" —— 不可靠 + 违分层；状态变化必须由 SSE 帧驱动
- ❌ "前端展示字段从 platform 实时拉" —— platform 抖一下 UI 就空
- ❌ "运行中产物只广播不入库，留到 done 时统一处理" —— turn 中断时中间产物永久丢失

### 当前实现锚点（迭代时跟着改）

- 报告产物：`session_resources` 表 + `DATAVIBE_RESULTS_DIR/{sid}/{rid}` 文件
- 触发写入：`src/streaming.py::translate_platform_frame` 的 `done` 分支 → `src/results.py::schedule_capture`
- 读路径：`src/api/resources.py`（完全脱平台，只在 DB 为空时调一次懒迁移）
- 删除清理：`src/api/sessions.py::api_delete_session` → `remove_results_dir`

---

## 1. 数据库 schema 演进

- 改 schema：**append** `Migration(version=N+1, ...)` 到 `src/migrations.py`
- **永远不要编辑已发布的 migration**——v3 之前有过一次"v2 折叠到 v1"的预上线整合，那是一次性特例，上线后不再适用
- 迁移必须幂等（DDL `IF NOT EXISTS` / `INSERT OR IGNORE`）
- 单语句 migration 不需要事务；多语句的用 `BEGIN; ... COMMIT;` 包裹

---

## 2. 测试

- 运行：`.venv/bin/pytest`
- 单文件：`.venv/bin/pytest tests/test_resources.py`
- `asyncio_mode = "auto"`（见 `pyproject.toml`），测试函数直接写 `async def`
- 每个测试前 `conftest.py` 的 autouse fixture 会清 DB；本地资源类测试用 `monkeypatch.setenv("DATAVIBE_RESULTS_DIR", str(tmp_path / "results"))` 隔离磁盘
- 跨用户访问的 ownership 校验**必须 404 而不是 403**——别 leak session 是否存在

---

## 3. 部署相关

- `DATAVIBE_DB` 和 `DATAVIBE_RESULTS_DIR` **必须同卷同生命周期**——split 卷会出现"DB 行在、文件不在"的 502
- 单 worker / 单 replica（pubsub 在进程内 dict，详见 [`docs/ARCHITECTURE.md` §2.2](docs/ARCHITECTURE.md)）
- 上线流程：`docs/DEPLOY.md`

---

## 4. SSE / streaming 注意点

- producer/subscriber 的注册顺序：spawn 助手必须**先注册 `_inflight` / pubsub 再 `asyncio.create_task`**，否则刚连上的订阅者会错过 `turn_resume`
- 后台 task（如 `schedule_capture`）**必须持强引用**（`_pending_tasks: set[asyncio.Task]` + `add_done_callback(discard)`），否则 asyncio 会 GC 掉协程
- `session_state.is_final` 是 "workflow 完成"的**单一真理源**，DB 不再存独立的 `done` 列（migration v3 已 drop）
- **Auto-stage 自动续话**：`streaming._should_auto_continue` 在 producer finally 中判定——若最后 state 是 `status=in_progress` + `gate_id=None` + `user_action_required=none` + `is_final=False`，自动 `spawn_continued_turn(session_id, run_id, "继续")` 推进下一 turn。覆盖 datavibe Stage 4/5 这类无 gate 的自动阶段，否则 frontend 不发起新请求 workflow 就死在 stage 边界。Platform `max_turns`（默认 150）兜底，最坏情况绕 150 圈终止；2026-05-13 chaos run O1 引入
- **`done` 事件携带 `auto_continue` flag + `terminal_reason`**：producer finally 通过 `_broadcast_turn_end` 发送 `done` 时把 `_should_auto_continue` 的结论 + 平台终态分类一起塞进 payload（`{"done": True, "auto_continue": <bool>, "terminal_reason": <str>?}`）。前端读到 `auto_continue=true` 时**不**关 SSE / 清 loading UI，让下一轮 spawn 的事件继续从同一连接流入；`false` 则按 `terminal_reason` 切对应终态 UI——`workflow_complete` / `awaiting_gate` / `awaiting_user` / `auto_continuing` / `invalid_marker` / `ambiguous`（语义见 agent-skill-platform `docs/05.api-runtime-protocol.md` §4.4.2，平台还会在 `invalid_marker` 路径上**先**发 `event:error code=csip_invalid_marker`）。`terminal_reason` 由 translator 在 `done` 帧捕获、stash 到 `_TurnState.terminal_reason`、producer 在广播时透传——平台未发送时字段省略（向后兼容老客户端）。**broadcast 必须早于 spawn**，否则新 producer 的 `phase` / `text_delta` 可能比 `done` 先到，前端事件顺序混乱。translator 的 `done` 分支只持久化 message + schedule_capture + capture terminal_reason，不再 broadcast `done`——唯一来源是 producer finally。2026-05-20 引入 auto_continue；2026-05-23 加 terminal_reason
- **自重启续跑**：datavibe-backend **自己**重启时，进程内的 producer task + `_inflight` 全没，但平台那轮还在跑（compute 侧 auto-resume 成 batch）。统一恢复机制是 `streaming/recovery.py::recover_run`（轮询平台到终态 → 落 message+resources+session_state+capture，返回 `RecoverOutcome.{DONE,FAILED,TIMEOUT}`）。**三个触发点共用这一套**：①producer 流断的 except 分支；②lifespan 启动后台 `reconcile_orphaned_turns()`（`list_unfinished_runs` 粗筛 → `is_orphaned_inflight` 精筛 → `spawn_recovery_turn`，Semaphore 限并发）；③`/stream` 连接时 lazy heal（兜住 reconcile 没扫到 / 曾超时的会话）。**孤儿判定 `is_orphaned_inflight` 命门**：必须排除 `gate_id` 非空 / `user_action_required != none` 的会话——它们 `is_final=False` 但是**合法停在 gate 等用户**，误恢复会白白轮询超时并干扰 gate 等待（判定逻辑与 `_should_auto_continue` 的 gate/user 检查同义）。**失败不持久化误导性 session_state**：`status=error` 会触发前端 stall 逻辑、`is_final=true` 会误触发「完成」gate，所以 FAILED/TIMEOUT 只广播 `error` 事件（live client 停 loading），状态层面「保持」原值，靠 lazy heal 重连再 poll 重现失败 / 多半已跑完转 DONE。首轮 pre-bind 孤儿（`platform_session_id=None`）不可 poll，排除——用户重发即可。**`recover_run` 的终态判定**：平台 `done`/`idle` 都立即收尾对账（`idle`=平台无在途 turn，真孤儿会标 `interrupted_resumable`/`running` 仍在轮询桶里；`idle` 多半是停机窗口内已跑完或陈旧孤儿，**当 done 处理**，顺带修了「跑完后 turn_status 转 idle 会丢结果」的缺口）；平台 `404`（run 已 TTL 清理）立即 `FAILED`，**不**当瞬时错误轮询到超时。设计全文见 `docs/superpowers/specs/2026-06-04-restart-turn-recovery-design.md`。2026-06-04 引入
- **「已思考」计时跨 auto-continue 必须累计**：`_TurnState.started_at_ms` 在 auto-continue spawn 时**继承链首 turn 的值**（`_spawn_with_inflight(..., started_at_ms=...)` ← `spawn_continued_turn(..., started_at_ms=state.started_at_ms)`，三处 auto-continue 落点都传），用户主动发新消息的续话（`api/messages.py`）**不传**=新计时。否则每个 auto-stage 阶段边界都重打戳，`turn_resume` 的 `elapsed_ms = now - started_at_ms` 只反映当前 auto-stage，前端刷新落在边界后「已思考」会跳回 ~0s——而实时模式靠忽略 `auto_continue` done 帧保持单一 `currentTurnStartedAt` 累计，二者必须对齐。geo 2026-06-09 引入，2026-06-11 移植
- **`done` 帧携带 `final_message_id` 供前端丢消息对账**：pubsub 是 fire-and-forget + 256 有界队列（`pubsub.broadcast` 满则 `put_nowait` 丢帧只 WARN），最终轮 `message` 帧可能被丢而 `done` 仍到达 → 前端 `done` 处理器关 SSE、思考框消失但回复不显示，旧逻辑只能手动刷新。修法：translator/recovery 落库后记 `state.final_message_id = msg.id`，`_broadcast_turn_end` 把它塞进 `done` payload（空正文终态=None 时**省略**，向后兼容）。前端 `done` 处理器按 id 对账：advertised id 不在本地 transcript → 置 `replyMissingAt` → watchdog 10s 后静默 `getSession` 重拉，失败再出「重试加载/刷新页面」卡片。**按 id 判定**而非 `deltaText` 启发式。这只兜「丢了能自愈」，没动底层丢帧设计——要根治需给 pubsub 加可靠投递，先看 `subscriber queue full` 日志频率再决定。geo 2026-06-09 引入，2026-06-11 移植
- **connect-replay 无 inflight 时发 `turn_idle` 对账帧**：`done`/`waiting` 是 fire-and-forget、断线不重放；客户端在断线窗口（设备休眠过夜）错过终态帧后 loading 闩锁永远挂起——「工作流执行中…40623s」假计时 + 确认按钮被 `currentTurnStartedAt != null` 禁用 + stall watchdog 反复误判重连。修法：`/stream` connect-replay 在 `get_inflight` 为空时（session_state / message 重放之后）发 `turn_idle`，前端 dispatcher 收到即 `stopLoadingUi`（**不**动 streamState——transient error 保留的 partial output 不能被 idle 重连清掉），datavibeApi 的 stall watchdog 同时置 `inflightTurn=false`。与 `turn_resume` 单次 connect 互斥；正常发消息不受影响（SSE 在 POST 返回后才开，inflight 已注册）。geo 2026-06-11 事故引入，同日移植

---

## 5. 日志约定

- Logger 命名一律 `logging.getLogger("datavibe.<subsystem>")`——**不要**用 `__name__`（会解析成 `src.X.Y`，逃出 level 锁定）
- 变量字段一律 `key=value` 风格，**不要**嵌进散文。`grep "session_id=abc"` / `grep "user_id=1001"` 是排查的常规手段
  - ✅ `logger.info("session deleted user_id=%d session_id=%s", uid, sid)`
  - ❌ `logger.info("user %d deleted session %s", uid, sid)`
  - 字符串值用 `%r` 加引号（防空格 / 特殊字符破坏 key=value 解析）
- session 边界 API 入口必须 `set_session(session_id)`——所有后续日志带 `[sid=…]`
- Level 用法详见 `docs/ARCHITECTURE.md §7.5`；高频内部事件（producer 抢占式取消、平台短调用）用 DEBUG，不上 INFO

## 6. SSO 中间件链顺序（不要随手挪）

请求流（外到内）：

```
request_id → security_headers → csrf → sso_rolling → cors → app
```

每一层都有具体理由，**挪动会出问题**：

- **RequestID 最外** —— 后续所有 middleware 的日志（含 `RollingCookieMiddleware` 的 `rolling: refresh failed` 警告）都带 `request_id`，能反查到具体请求
- **CSRF 必须在 RollingCookie 外** —— 跨站请求先 403，**不能**让攻击者白嫖一次 SSO `/oauth2/check-token` 调用 + 触发 refresh_token rotation（小 DoS 向量）
- **RollingCookie 在 CORS 外** —— 能正确读 cookie；同时业务 middleware 不被 CORS preflight 拦截
- **CORS 最内** —— preflight `OPTIONS` 直接短路返回，不走整链

写法上分两个钩子：`install_sso_routes` 只挂 `/sso/auth/*` 路由（时机晚没影响），`install_sso_rolling_refresh` 单独由 main.py 在固定位置调用。**不要把 `install_rolling_refresh` 塞回 `install_sso_routes`**——会被 Starlette LIFO 推成最外层，违反前两条约束（2026-05-28 出过，commit `7cd1f82` 修复，rationale 在 `src/auth.py` 和 `src/main.py` 注释里）。

dev_mode（`SSO_DEV_FAKE_USER_ID` 非 0）下 `install_sso_rolling_refresh` 自动跳过——SDK 合成假 token，rolling 无意义且会打没配置的上游。

顺序自检：

```bash
SSO_DEV_FAKE_USER_ID=0 .venv/bin/python -c \
  "import src.main; print([m.cls.__name__ for m in src.main.app.user_middleware])"
# 期望（index 0 = 最外）：
# ['RequestIDMiddleware', 'SecurityHeadersMiddleware', 'BaseHTTPMiddleware', 'RollingCookieMiddleware', 'CORSMiddleware']
```

如果不显式覆盖 `SSO_DEV_FAKE_USER_ID=0`，本地 `.env` 把它设成 1001（dev 假用户），中间件链里就**不会**有 `RollingCookieMiddleware`——这是预期行为。

---

## 7. 其他约定

- 跨用户访问统一返回 404，不返 403（不 leak session 存在性）
- 平台调用的 best-effort 类操作（`cancel_run`、`get_run_resources` 等）**必须 try/except `httpx.HTTPError`**，本地状态不能因为 platform 故障被卡住
- 改动模型 / 路由响应 shape 之前，先看 datavibe-frontend `src/types.ts` 和 `src/services/datavibeApi.ts` 是否需要同步
- 长 comment 写"为什么"，不写"是什么"；如果 comment 删掉读者会困惑，才留它

---

## 8. 质量门禁（quality gate）

四件套：**Ruff（lint+format）+ Pyright（类型）+ Semgrep（架构约束）+ pytest/coverage**，本地 git pre-commit 钩子左移、CI（`.github/workflows/project-health.yml`）兜底。配置全在 `pyproject.toml`。

CI 与本地都**直接调 `.venv/bin/*`**，绝不走 `uv run` / `uv sync`——后者会把 `install_private.sh` 装入的私有 SDK（`colab_sso`）当 extra 清掉，pyright 随即在 import 处全红。新增依赖用 `uv pip install --python .venv/bin/python <pkg>`，别 `uv sync`。

| 工具 | 本地命令 | 关键约定 |
|---|---|---|
| Ruff lint | `.venv/bin/ruff check src tests` | select 含 `S/B/N/SIM/RUF`；`RUF001-003`（中文易混淆 unicode）+ `SIM117`（嵌套 async-with 是 DB 惯例）有意豁免，见 `pyproject.toml` 注释 |
| Ruff format | `.venv/bin/ruff format src tests` | line-length 100，但 `E501` 关（长中文注释/SQL 不强折） |
| Pyright | `.venv/bin/pyright` | `standard` + 定点 `reportMissingParameterType`/`reportUnusedImport`=error。**不上 strict**：strict 实测从私有 SDK 渗出 ~688 条 `reportUnknown*`（非真 bug） |
| Semgrep | `uvx semgrep@1.165.0 --config .semgrep --error src` | 只放零误报的架构铁律（logger 命名 §5、配置走 Settings）。**用 uvx 跑、不进 .venv**——否则其传递依赖 pyjwt 会被 pip-audit 扫红（dev 工具不上线，semgrep 上游钉死 pyjwt~=2.12.0）。加规则前先确认不会误报存量代码 |
| pytest | `.venv/bin/pytest`（见 §2） | coverage `fail_under=80`（实测 86%） |

- **配置统一走 `src/config.py` 的 `Settings`（pydantic-settings）**：强类型 + 启动 fail-fast 校验。`results.py`/`observability.py`/`ratelimit.py`/`main.py` 的 `os.getenv` 是"按调用延迟重读"的有意特例（已在 semgrep 规则里豁免），新增配置别再散落 `os.getenv`。
- 本地提交钩子是 **source-tracked** 的：`scripts/git-hooks/pre-commit`（跑 ruff→format→semgrep→pyright→pytest），clone 后跑一次 `bash scripts/install-git-hooks.sh` 软链到 `.git/hooks/` 即生效（git 钩子不随 clone 自带，这一步必做一次）。**不要**再引入 pre-commit framework / `.pre-commit-config.yaml`——会和原生钩子双跑同样的检查。
