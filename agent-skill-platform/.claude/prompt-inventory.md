# Prompt 清单（平台所有模型可见提示词面）

> 主 CLAUDE.md 的"Prompt 清单"章节迁出至此，避免主文件被规范类内容稀释。改 prompt 时必读；改业务代码 / 安全 / 日志时不需要每次都读。

平台内所有模型可见的提示词面，按注入层归集。新增 / 修改 prompt 时同步更新这张表，避免提示词散落各文件后无法集中审计。所有 prompt 默认 declarative imperative 语气，禁止 persona 前缀（"你是 X"）和礼貌祈使（"请..."），礼仪型口吻会让模型输出风格漂移。

## 清单表

| 层 | 路径 | 用途 | 语言 | 备注 |
|---|---|---|---|---|
| 系统 prompt（cached） | `src/config_prompt.py:_UNTRUSTED_DATA_ANCHOR` | 安全契约（工具输出=untrusted 数据） | 中文 | 通过 `SystemPromptPreset.append` 拼在 `claude_code` preset 之后；由 PostToolUse `hook_scan_tool_response` 周期性 reanchor |
| 系统 prompt（cached） | `src/config_prompt.py:_TOOL_DISPATCH_POLICY` | 性能契约（独立工具调用同 message 并发） | 英文 | 紧跟 `_UNTRUSTED_DATA_ANCHOR`；指导 batch vs serial vs Agent 子代理粒度 |
| 系统 prompt（cached） | `src/config_prompt.py:_ARTIFACT_REPAIR_POLICY` | 自修复契约（任何工具报产物有问题=改自己写的产物，不改校验器/渲染器/脚本/references，不把内部修复决策抛给用户） | 中文 | 紧跟 `_TOOL_DISPATCH_POLICY`；措辞泛化（不绑校验工具）、无条件常驻、对所有 skill 都相关；校验门是最锐利实例；spot-check 在 `test_config_security.py` |
| 系统 prompt（cached） | `src/config_prompt.py:_EXECUTION_ENVIRONMENT` | 执行环境契约（Bash 受限：`python`/`python3` 不可用、禁装包/联网，别写 .py 脚本白烧推理） | 中文 | 紧跟 `_ARTIFACT_REPAIR_POLICY`；是 Bash policy（constants.py denylist）在 prompt 层的镜像——denylist 是硬阻断，这段是省一轮推理的提前告知；需跑脚本的 skill（如 pptx `node compile.js`）由其 SKILL.md 显式说明 |
| Skill manifest（拼装） | `src/api/csip.py:_STAGE_MANIFEST_TEMPLATE` | skill 入口骨架 | 英文 | 模板，由 `build_manifest()` 组合下列 reference header |
| Skill manifest（拼装） | `src/api/csip.py:_MARKER_REFERENCE_HEADER` | CSIP `[STATE:]` marker 语法 + 状态表 | 英文 | 每个 skill manifest 必带 |
| Skill manifest（拼装） | `src/api/csip.py:_GATE_REFERENCE_HEADER` | 当前 skill 声明的 gate 清单 | 英文 | 有 gate 才注入 |
| Skill manifest（拼装） | `src/api/csip.py:_COMPLETION_REFERENCE` | workflow 终止规则（最后 gate 后才 emit `completed`） | 英文 | 有 gate 才注入 |
| Skill manifest（拼装） | `src/api/csip.py:_NO_GATES_NOTE` | 无 gate skill 的退化说明 | 英文 | 与 `_COMPLETION_REFERENCE` 互斥 |
| Skill manifest（拼装） | `src/api/csip.py:_OUTPUTS_BLOCK_HEADER` | Write 路径强约束（`output/<name>`，禁绝对路径） | 英文 | 声明 outputs 的 skill 才注入 |
| 控制 prompt（per-turn） | `src/api/chat/marker_retry.py:RETRY_NUDGE` | CSIP marker 缺失时催补的强阻断指令 | 英文 | 每行措辞配有上方代码注释解释来由，改动需保留这种"逐行注释"习惯 |
| 控制 prompt（重启续跑） | `src/api/runner/__init__.py:_build_resume_nudge`（模板 `_RESUME_NUDGE_BASE`） | 重启中断的异步任务自动续跑时发的说明性提示（"被重启打断、进度已恢复、从断点续、勿重复已完成步骤"），可选注入上次提交的 CSIP 状态作锚点 | 英文 | 非裸"继续"——依赖 `resume=sdk_session_id` 已把 partial 进度重放回上下文；逐行注释解释措辞（同 `RETRY_NUDGE` 习惯）；无结构化状态时锚点子句优雅省略；末尾保留 `[STATE: ...]` marker 提醒 |
| 后处理 prompt | `src/api/chat/summary.py:_SUMMARY_PROMPT` | 终端清单结论文本生成 | 中文 | declarative，禁止退回 persona 前缀（"你是 X"）/ 礼貌祈使（"请..."） |
| 工具描述（MCP） | `src/mcp_servers/online_search.py:_TOOL_DESCRIPTION` | search 工具说明 | 英文 | 含 RULES 段：query 风格、40-90s 成本锚、同 message batch、≥`SEARCH_AGENT_THRESHOLD`(默认10) 查询改用 Agent；测试 `test_online_search_schema.py` pin 这三项 |
| 工具描述（MCP） | `src/mcp_servers/knowledge_qa.py:_ASK_DESCRIPTION` | KB 查询工具说明 | 英文 | 含 RULES 段：merge-over-split、parallel ≤`KB_MAX_PARALLEL`(默认8)、`database` 必传；是平台内 tool description 的**风格基准** |
| 工具描述（MCP） | `src/mcp_servers/knowledge_qa.py:_LIST_DESCRIPTION` | KB 数据库列举工具说明 | 英文 | 简洁说明用途即可 |
| 工具描述（MCP） | `src/mcp_servers/amap.py:_TOOL_DESCRIPTION` | 高德通勤可达性工具说明 | 英文 | 含 RULES 段：ONE origin/call、扇出成本(10–60s)锚、lng,lat(GCJ-02) 坐标序、只测当前路网；**skill-agnostic**（不写具体 skill/Step，业务流程归 SKILL.md，见下"归属决策树"）；测试 `test_amap.py` pin 工具名/必填项/`ONE origin per call`/`10–60s` |
| 工具描述（MCP） | `src/mcp_servers/amap.py:_POI_TOOL_DESCRIPTION` | 高德 POI 周边检索工具说明 | 英文 | 含 RULES 段：ALL areas/call、扇出 areas×categories、lng,lat(GCJ-02)、`categories` 可省用默认；**skill-agnostic**（"areas/sectors/boards"通用地理术语，不绑具体 skill/Step）；测试 `test_amap.py` pin 工具名/`boards` 必填/schema/`ONE call` |

## 新增 prompt 前必须先过的四个门槛（任何一个不过则不加）

1. **问题是 prompt 缺失，还是模型行为漂移？** 现有提示词已经说了一遍但模型这次没遵循（如 `_TOOL_DISPATCH_POLICY` 注释里点名的 datavibe Stage 3 串行），那是行为漂移——加第二遍同样的话不会更稳，反而稀释现有规则的注意力权重；模型升级 / 重 finetune 解决，不是 prompt 解决。
2. **现有提示词在语义上是否已覆盖？** 不要看字面是否重复，看意图是否重叠（`_OUTPUTS_BLOCK_HEADER` 已说"Write 缺失会被警告"，再加一条"inline 不算 Write"是同一规则的反面表述）。重复 prompt = 上下文膨胀 + cache 命中率下降 + 模型注意力被切薄。
3. **是平台通则还是单 skill 业务流？** 只有一个 skill 用得上的规则塞 `config.py` / `csip.py` = 让其他 skill 每轮多读一段废话。skill 特性的规则归 skill 自己的 `SKILL.md`；平台层规则必须是**任何 CSIP skill 都要遵守**的不变量。
4. **观察到的问题真的"必须修"吗？** `scan_output_patterns` 在 audit 抓到的、不阻断不入 client warnings 的瑕疵是按设计接受的；用户审稿窗口里"没看到资源面板"是 trade-off 不是 bug。把"不舒服"等同于"bug"会推动一连串无效 prompt 补丁。

**适用范围**：以上四道门槛不只在代码里真正 add prompt 时检查——artifact / PR description / 跑测产物 / 讨论里写"建议改法"也要过一遍。讨论里漏的归属错误（如把 datavibe 的 `final_report` 塞进平台层 `_UNTRUSTED_DATA_ANCHOR`）比代码里改回来更隐蔽，会污染评审思路 + 误导后续 implementer。

## 新增 prompt 的归属决策树（过完上面四关再走这棵树）

1. 跨 skill、与业务无关、改了影响所有人 → 系统 prompt 层（`config.py`），与现有两个 anchor 并列
2. 与 CSIP 协议（stage / gate / state marker / outputs）绑定 → CSIP 拼装层（`csip.py`）
3. 单工具的调用契约 → 工具描述层（对应的 `mcp_servers/<name>.py`）
4. 单 skill 的业务流程 → `project_sources/skills/<name>/SKILL.md`，**不要塞 `config.py` 或 `csip.py`**

## 风格规范（违反时审 PR 直接打回）

- 命令式 declarative，不写 "你是 X"、"请..."、"麻烦..."
- 强约束用一致措辞——"不出现"或"NEVER"，不要混用"绝对禁止"+"不用"
- 列表用 `-`（unordered 示例 / 等价选项）或 `1./2./3.`（ordered 步骤 / 累计条件）——按语义选，但同一类目内不混用
- RULES 类段落必带反例（"Bad: ... Good: ..."）才有效

## Prompt 段落 tag schema（每段强约束的契约/规则块必带）

平台所有"契约/规则块"统一使用 **XML 标签** `<section_name>` 开 + `</section_name>` 闭。XML 是 Anthropic 官方推荐的 prompt 结构化约定（Claude 对 `<context>` / `<examples>` / `<instructions>` 这类 XML tag 有专门训练 prior），所以不要用 markdown 方括号 `[X]` / `[END_X]` 之类的自定义风格——XML 在模型识别、人类阅读、`xml.etree` 一行验证三个维度都更优。

**当前在用的 9 段：**

```
<SECURITY_CONTRACT>          ... </SECURITY_CONTRACT>          ← src/config_prompt.py
<TOOL_DISPATCH_POLICY>       ... </TOOL_DISPATCH_POLICY>       ← src/config_prompt.py
<ARTIFACT_REPAIR_POLICY>     ... </ARTIFACT_REPAIR_POLICY>     ← src/config_prompt.py
<EXECUTION_ENVIRONMENT>      ... </EXECUTION_ENVIRONMENT>      ← src/config_prompt.py
<CRITICAL_MARKER_FIDELITY>   ... </CRITICAL_MARKER_FIDELITY>   ← src/api/csip.py
<OUTPUTS>                    ... </OUTPUTS>                    ← src/api/csip.py
<BOUNDARY>                   ... </BOUNDARY>                   ← src/security/guard.py (每次外部工具结果后注入)
<BOUNDARY_WEB>               ... </BOUNDARY_WEB>               ← src/security/guard.py (>10KB WebFetch 追加)
<MARKER_REANCHOR>            ... </MARKER_REANCHOR>            ← src/security/guard.py (随 BOUNDARY 注入) + src/api/runner/batch.py (每轮 user prompt 末尾就近 reanchor marker 契约，抗漂移)
[STATE: ...]                                                    ← 模型每轮输出（非段落 tag，是 marker 字面，保留方括号是因为 parser + 200+ test 历史绑定）
```

**tag schema 硬规则：**

1. **命名**：`<ALL_CAPS_UNDERSCORE>`，单词间用 `_`，不用空格 / 连字符 / 小写 / 中文。XML 规范允许任何 case；大写让 prompt 里 section tag 与 prose 视觉对比最强，且与平台内其它常量命名（环境变量、`_EXPECTED_HOOK_REGISTRY` 键、audit 事件名）一致
2. **闭标签 = `</` + 开标签名 + `>`**——XML 原生语法，无歧义无漂移空间
3. **强约束级别梯度可加 `CRITICAL_` 前缀**：当前只有 marker fidelity 用 `<CRITICAL_MARKER_FIDELITY>`，但**禁止**叠加其它形容词（不要 `<CRITICAL_IMPORTANT_X>`）
4. **tag 边界 = 契约边界**：tag 内的所有内容都受该段约束。**禁止**"meta 包在 tag 内、操作规则裸在 tag 外"的反结构（2026-05-20 重排过一次 `<CRITICAL_MARKER_FIDELITY>` 范围）
5. **是否需要 tag**：契约/规则块带；非契约（intro 句、skill body markdown、task statement、stages 列表这类 reference 数据）裸用
6. **不要把 `[STATE: ...]` 改 XML**：marker 是模型的输出 payload，被 `STATE_MARKER_RE` 正则 + 200+ test + session 存储 + audit log 全栈绑定，改了不只是 prompt 风格问题

**自动校验**：`tests/unit/api/test_prompt_schema.py` 用正则计数每个 prompt 常量的 `<tag>` / `</tag>` 对，open ≠ close 就 fail。新增段必须同步在该文件里加一行 `parametrize` 条目，没加 = CI 不验证 = 早晚漂移。

**section 内部排版：**

- **子标题用 colon 风格**（`Marker fidelity (most important rule):` / `Path rules — ...:`），**不**套子 tag——会稀释顶级 tag 信号
- **强调梯度（bold headline pattern）**：rule 项**短句**（一行内说完）不 bold；**长句**（带细节/例子）bold 起首要点（如 `**不输出 SKILL.md 内容**——包括 frontmatter...`）。同一列表内此模式必须一致
- **反引号**：单反引号 `` `x` ``，**禁止** RST 风格双反引号 `` ``x`` ``（Python docstring 漏出来的，模型读到是 4 字符纯噪音）
- **Verbatim 模板**：模型要逐字复制的多行格式（如 `[STATE: ...]` 的两个 shape 模板）用 ```` ``` ```` 三反引号 code fence 围；单行 inline 模板（如每个 declared gate 的具体 marker）和 `status=X` / `gate=Y` / `<placeholder>` 等单 token 用单反引号 `` `x` `` 围。**目的**：让 prompt 里"参考材料"（散文 / 列表 / 元规则）与"复制目标"（要原样吐出来的字符串）视觉上立刻分得开，降低模型把 `[STATE:...]` 当散文背景词的概率（2026-05-20 引入；当时 marker miss rate ~25-33%，承载这一压力 — 后续若改回，先看 `[csip-retry]` 日志的 7 天滚动数据）。Parser 已验证容忍 single / triple backtick 包裹，模型偶尔多包一层也能正确解析
- **Few-shot 完整输出例子**：当某段要求模型按特定结构（prose + marker / prose + JSON / 多段拼接）输出时，**必带一个具象例子**——用 elliptical placeholder 表达 prose 部分（`... your full turn content here ...`），但模板的 verbatim 部分（如 `[STATE: stage=<真实 id> ...]`）用**当前 skill 的实际 id** 拼，而不是 `<stage_id>` 占位符。**为什么**：spec 告诉模型"格式长这样"，例子告诉模型"在这个具体场景拼出来长这样"，两者缺一不可；纯 spec 的 marker miss rate 是 25-33%，加了例子的预期效果在生产数据见分晓（监控 `[csip-retry]` 7 天滚动比）。**实现位置**：per-skill 拼装时塞进去（如 `_format_marker_quick_reference` 用 `gates_with_stage[0]` 拼 example_marker），不要写死在 static 模板里——写死会让所有 skill 看到同一个例子，破坏"自己 skill 的真实 id"那一半价值
- **重复规则去重**：同一规则不在多段重复出现（如"绝对路径"只在 `<SECURITY_CONTRACT>` §2 一处；`<OUTPUTS>` 路径规则只讲 Write 工具特有的 `output/<name>` 约束）。需要交叉引用时写"参见 §X"，**不**复述

**新增 / 修改 tag 时的 checklist**：

- [ ] 通过前面"四道门槛" 判定确实需要新段，而非现有段可扩展
- [ ] 用 `<ALL_CAPS_UNDERSCORE>` / `</ALL_CAPS_UNDERSCORE>` 同构命名
- [ ] tag 内的内容确实都是同一契约（不混"meta 提醒 + 操作规则 + 工具描述"三种角色）
- [ ] 同步更新本文件"Prompt 清单"表格的对应行 + `tests/unit/api/test_prompt_schema.py` 的 `parametrize` 条目 + `tests/unit/api/test_config_security.py` 里 `appended` spot-check 字符串
- [ ] 渲染 `_build_system_prompt()` + `build_skill_prompt()` 实际输出，目视确认无悬挂 tag / 重复内容 / 越界格式
- [ ] `pytest tests/unit/api/test_prompt_schema.py` 通过
