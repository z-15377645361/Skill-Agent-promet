# LiteLLM POC — 开发期上游协议翻译工具

> **定位**：开发/调试用工具,不是生产组件。
> - **是**:本地试新模型、跑 marker hit rate eval、复现上游差异问题的脚手架。
> - **不是**:生产上游网关(生产走 `deploy/litellm.env` + `deploy/` 下的部署文件)。
> - **何时用**:本地开发 + 想换上游(qwen / deepseek / openrouter ...)对比时;CI/生产不依赖本目录。

把平台(Claude Agent SDK,讲 Anthropic `/v1/messages`)的请求,经 LiteLLM 代理翻译成 OpenAI 协议打到任意 OpenAI 兼容上游。**只动 env,不改平台代码。**

```
Claude Agent SDK / claude CLI ──Anthropic /v1/messages──▶ LiteLLM:4000 ──OpenAI /chat/completions──▶ Qwen (DashScope)
```

## 跑起来

首次使用(只做一次,项目用 uv,见仓库根 `.venv` / `pyproject.toml`):

```bash
cd litellm-poc
uv venv --python 3.12 .venv             # 隔离的 LiteLLM venv,不污染项目 .venv
uv pip install --python .venv/bin/python 'litellm[proxy]'
cp .env.example .env                    # 然后编辑 .env 填上游三变量
```

之后每次:

```bash
./run.sh                                # 起代理在 :4000;POC_API_KEY 未设时回退主仓 .env 的 DASHSCOPE_API_KEY
```

切上游只改 `.env` 三个变量(`POC_MODEL` / `POC_API_BASE` / `POC_API_KEY`),不动 `config.yaml`、不动平台。`cache_logger.py` 是 `→ ../deploy/cache_logger.py` 的 symlink(单一来源,改 deploy 那份本地自动跟随)。

## 让平台走代理(只动 env)

```bash
export ANTHROPIC_BASE_URL=http://localhost:4000
export ANTHROPIC_API_KEY=sk-noauth      # 代理未设 master_key,任意值即可
export ANTHROPIC_MODEL=claude-sonnet-4-6 # 被 config.yaml 的通配 PIN 到 POC_MODEL
```

## 验证结果(2026-05-27,qwen3.7-max)

| 层 | 测试 | 结果 |
|---|---|---|
| wire | Anthropic `/v1/messages` 文本 | ✅ 翻译回 `thinking`+`text` 块 |
| wire | tool-use 往返(tool_use → tool_result → 最终答复) | ✅ `stop_reason` 正确流转 |
| CLI | `claude -p` 文本(平台 SDK spawn 的就是它) | ✅ `success` |
| CLI | `claude -p` agentic 工具循环(Bash) | ✅ `num_turns:2`,无 permission denial |
| 平台 API | `/chat` 整链 + CSIP `[STATE:]` marker | ✅ 见下 |

### 平台 API + CSIP marker(2026-05-27,agent-skill-demo / conversation-style)

从 worktree 跑 `uvicorn api.app:app`(主 `.venv` 依赖,`REPO_ROOT`=worktree → DB/产物全隔离),`ANTHROPIC_BASE_URL` 指代理。完整三轮 workflow:

| 轮 | stage | status | gate | marker |
|---|---|---|---|---|
| start | clarify | in_progress | — | ✅ 一次命中 |
| chat#1 | draft | waiting_for_confirmation | gate_draft | ✅ gate 正确 |
| chat#2 | draft | **completed** (is_final) | — | ✅ 终态正确 |

**`csip-retry` 计数 = 0**,`warnings: []` 全程 —— 含两个最难 marker(gate 发出、completed 终态)零 miss、零补救。

### 复杂 skill 压测(2026-05-27,datavibe_v2 / datavibe-research-orchestrator,6 stage 多 gate)

LLM 走 LiteLLM(用 LLM 专用 key `sk-cf54...`,≠ 搜索 key);server 未设 DASHSCOPE/YSINSIGHT,故 online/kb MCP 不挂载、零搜索计费。6 轮 marker 结果:

| 轮 | stage | marker 结果 |
|---|---|---|
| start | requirement_clarification | ✅ 一次命中 |
| t2 | requirement_clarification | ✅ 一次命中 |
| t3 | research_outline (gate_summary, confirm) | ⚠️ 首发 miss → retry 救回(47s) |
| t4 | web_hypothesis_research | ⚠️ 首发 miss → retry 救回(10s) |
| t5 | (Stage 3 区) | ❌ `fallback_unstructured` — retry 也没救回(75s) |
| t6 | (Stage 3 区) | ❌ `fallback_unstructured` — retry 也没救回(89s) |

**首发命中率 2/6 ≈ 33%**;retry 后 4/6 拿到合法 marker,**2/6 硬失败落 `unstructured`**(workflow 状态推不动)。与 CLAUDE.md 记的 25-33% 历史 miss 率吻合 —— conversation-style 的 0-miss 不代表性。

**另一类问题(协议相关)**:t4 模型调原生 `WebSearch`(Anthropic 服务端工具),经 LiteLLM→qwen **不被执行**(qwen 端无 server-side tool),空转后又诱发 marker miss,workflow 在 Stage 3 卡死,未能走到后续 gate(`gate_hypothesis` / `gate_knowledge_fallback` choose 门 / `final_report`)。
- **服务端工具(原生 WebSearch / WebFetch)经代理失效**;**in-process MCP 工具(`mcp__online__search` / knowledge_qa)不走代理、不受影响**(配 DASHSCOPE 时平台会用 online MCP 顶替 WebSearch,那条腿能工作)。
- retry 代价高:单次 47-89s(每次都是一整轮重思考 + 6 万-12 万 token 上下文重发)。

### marker 命中率优化:reanchor 原型 ①+②(2026-05-27)

**根因**:`<CRITICAL_MARKER_FIDELITY>` 规则只在首条 user 消息发一次,不在 cached 系统 prompt。随对话/工具结果堆积漂移出注意力 → 命中率随复杂度下降。平台对 security 契约已用"工具结果后就近 reanchor `<BOUNDARY>`"解决同类漂移,marker 契约没享受同等待遇。修法是 **recency(贴近生成点),不是重复**("不要压缩丢失"措辞本就存在)。

**原型**(worktree 内,未提交):`security/guard.py` 加 `_MARKER_REANCHOR`(`<MARKER_REANCHOR>` tag)。① 拼进 PostToolUse 的 `additionalContext`(随 `<BOUNDARY>`,覆盖工具轮);② 拼进 `runner/batch.py:_run_turn` 的 user prompt(每轮,覆盖纯文本轮)。1 行精简,交叉引用完整规则不复述。

**干净 A/B**(qwen,每侧 10 短会话 × ~4 纯文本轮 = 40 轮;停在 Stage 3 前规避 WebSearch 混淆;同 proxy/model/协议):

| 指标 | before(无 reanchor) | after(①+②) |
|---|---|---|
| 首发命中率 | 48% (19/40) | **62% (25/40)** |
| miss 率(要 retry) | 52% | **38%** |
| retry 次数 | 21 | 15 |
| unstructured 硬失败 | 5 | 6(持平) |

首发命中 **+14 个百分点**,retry 少 ~29%。reanchor 治"忘了追加 marker"(漂移),治不了更深的"输出彻底不可解析"(unstructured 持平)。单跑一次/侧,方向明确但非定论;且短会话主要测 ②,①(工具轮 reanchor)效果待真实 search 跑验证。

**④ 长期方向(未做)**:把尾部文本 `[STATE:]` 换成必调的 `emit_state(stage,status,gate)` MCP 工具——tool-use 格式比尾部散文可靠得多、不会被"压缩丢弃"。但是大改(`STATE_MARKER_RE` + 200+ 测试 + session 存储 + audit 全绑文本 marker)。

## 已知坑(POC 实测确认)

1. ~~**Prompt caching 失效**~~ **已纠正(2026-05-28 实测):缓存没失效,是测错了字段;且方向也曾搞错。** 真相分两层:
   - **缓存在工作,是自动隐式缓存。** OpenAI 兼容上游(qwen/DashScope、DeepSeek、OpenAI)都自动缓存逐字节相同的 ≥1024 token 前缀,报在 `usage.prompt_tokens_details.cached_tokens`——和 OpenAI 原生缓存同机制,无需任何 `cache_control`。CLI 看到的 `cache_read_input_tokens: 0` 是 **LiteLLM 翻译回 Anthropic `/v1/messages` 响应时不回填 `cached_tokens`** 的可观测性缺口,不是真没缓存。实测同前缀连发两次:OpenAI 口 `cached_tokens` 0→1024/2048(1024 一块);Anthropic 口 usage 无 cached 字段——双双印证。
   - **`cache_control_injection_points` 不管用,已移除。** 一度以为注入 `cache_control` 能升"显式缓存"(10% / 5min 保证),但 `--detailed_debug` 抓出向 body 实测:litellm v1.86.1 在 `openai/` + `dashscope/` provider 前缀、`supports_prompt_caching: true` 三种配置下**都把 `cache_control` 剥掉**,发给 dashscope 的 body 从来不带它。它是 Anthropic 协议字段,对 OpenAI 协议上游空操作甚至报错(OpenRouter 会 400)。所以经 litellm 只有隐式缓存,显式拿不到。**唯一抓手 = 前缀稳定**(平台已满足),provider 无关。`cache_logger.py` 回调每轮打 `[cache-audit]` 看命中。验证见「缓存验证」。
2. **延迟高**:qwen3.7-max 重思考,单轮 ttft ~35s。缓存命中省输入侧 token 但不缩 TTFT(qwen 重思考是大头);换轻量模型可缓解。
3. **成本数字误导**:CLI 报的 `total_cost_usd` 按 claude 定价估算,不是真实 qwen 成本。
4. **CSIP marker 命中(小样本通过,非定论)**:qwen3.7-max 在 conversation-style 三轮 workflow 上 marker 0 miss(见上表)。但样本小(1 skill / 1 workflow / 3 轮),conversation-style 只有 2 stage;多 stage + 重工具的 skill(如 datavibe)、以及更弱/更便宜的模型仍需更大样本验证。CLAUDE.md 记过历史 25-33% miss,不能凭 3 轮判定稳定。

## 缓存验证

代理跑起来后,同一个大前缀(>1024 token 过显式门槛)连发两次,看第二次命中:

```bash
# OpenAI 口(cached_tokens 直接可见)
.venv/bin/python - <<'PY'
import json, urllib.request
PREFIX = "你是市场研究助手。" + "\n".join(f"规范第{i}条:..." for i in range(60))  # 凑 >1024 token
def call(u):
    req = urllib.request.Request("http://127.0.0.1:4000/chat/completions",
        data=json.dumps({"model":"claude-sonnet-4-6","max_tokens":20,
            "messages":[{"role":"system","content":PREFIX},{"role":"user","content":u}]}).encode(),
        headers={"content-type":"application/json","authorization":"Bearer sk-noauth"})
    d = json.load(urllib.request.urlopen(req))
    return (d["usage"].get("prompt_tokens_details") or {}).get("cached_tokens")
print("call#1 cached:", call("a"), " call#2 cached:", call("b"))  # call#2 应 >0
PY
```

或直接看审计日志:`grep cache-audit litellm.log` —— 暖轮的 `cached_tokens` >0 即命中。

## 文件

**入库的(开发脚手架,人人可用):**

- `config.yaml` — LiteLLM 配置,env 驱动通配 `*` 路由;`callbacks: cache_logger.handler`(缓存审计)。缓存本身自动,无需配置(见已知坑 #1)
- `cache_logger.py` — symlink `→ ../deploy/cache_logger.py`(单一来源)
- `run.sh` — 启动脚本,从主仓 `.env` 回退取 DASHSCOPE key
- `.env.example` — 上游三变量模板(`cp .env.example .env` 后编辑)
- `.gitignore` — 护住 `.env` / `.venv/` / `*.log` / `__pycache__/`
- `replay_datavibe.sh` — 固定话题 + feedback 序列回放 datavibe-research-orchestrator
- `tally_markers.sh` / `tally_sessions.sh` / `short_sessions.sh` — marker / session 命中率统计与短会话压测

**本地的(不入库,被内层 `.gitignore` 挡掉):**

- `.env` — 真实 key
- `.venv/` — 隔离的 LiteLLM 安装(不污染项目 `.venv`)
- `*.log` / `__pycache__/` — 运行时产物
