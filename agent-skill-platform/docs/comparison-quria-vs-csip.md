# 备忘：CSIP prose marker vs quria「应用持有状态」范式对比

> **定位**：一次外部项目对比讨论（2026-05-30）的结论沉淀。与 [`91.design-rationale.md §15/§16`](91.design-rationale.md) 同源，可视作 §15 的**补强论据**。
> **核心价值**：锁死一条看似诱人、实则在本架构下走不通的"优化"——避免未来（含 AI agent / 人类）重复提"用独立结构化抽取替代 prose marker"。
> **对比对象**：`quria`（爱访谈 InterviewAI，FastAPI + LangGraph 的访谈后端，与本平台无代码关系，仅作范式参照）。

---

## TL;DR

- **两者是相反取舍，各自自洽**：quria 用「应用持有控制循环 + 代码驱动状态」换确定性；platform 用「Agent SDK 持有循环 + prose marker」换通用性。
- platform 的 **marker 丢失**（§15.4 不可恢复 ~13%）+ **工具 spam**，是该范式的**固有代价，不是 bug**——§15/§16 已锁定为已接受 trade-off。
- **想借鉴 quria「把状态判定做成应用控制的结构化单发」——在 platform 上走不通。根因是"记忆归属"不同**：platform 把会话记忆交给了 SDK 的 CLI transcript，自己零状态。
- **结论：在保留 Agent SDK 的前提下，prose marker 基本就是最优解。** 真要换，得连"谁持有记忆"一起换掉（应用自持有 + 自编排，弃用 SDK autonomous loop）——那是重写成另一个架构，不是优化。

---

## 1. 范式对比

| 维度 | quria | platform（CSIP） |
|---|---|---|
| 谁驱动流程 | **应用持有控制循环**：编排代码决定本轮调几次 LLM、每次拿什么 | **SDK/模型持有控制循环**：Claude Agent SDK 的 autonomous 多轮 loop，模型自己决定调多少工具、何时 stop |
| 状态怎么来 | **代码驱动**：LLM 只产出结构化 `should_ask`（function_calling 强 schema），进度由确定性 reducer 算 | **LLM 驱动**：模型在散文末尾 emit `[STATE: ...]`，平台正则解析文本拿状态 |
| 状态 vs 话术 | **物理隔离**（话术自由文本流式，状态走结构化通道） | **同一段自然语言里**（marker 嵌在 prose 末行） |
| **记忆归属** | **应用自持有**：LLM 无记忆，历史由 quria 拼好每次单发 | **委托给 SDK**：context 全在 CLI transcript(jsonl)，平台零状态（[`02 §2.1`](02.csip-protocol.md)） |
| 业务形态 | 单一封闭业务，状态机**硬编码进代码** | 通用运行时，状态机定义权在 **skill 作者的 frontmatter** |

---

## 2. 两个痛点的根因（简）

- **marker 丢失**：状态靠模型在散文里**自觉** emit，模型会沉默/refusal/长 thinking 漏写 → `no_marker`。生产首发命中 ~77%、不可恢复 ~13%（§15.4 / `scripts/marker_health.py`）。所有 miss 都 recoverable（retry nudge → 降级 `unstructured`），§16.4 定为已接受。
- **工具 spam**：Anthropic tool_use 协议**没有原生 turn-end 语义**，模型把 `report_state` 当 checkpoint 调完继续做 → 单 turn 刷满 `max_turns`（§15.2/§15.3）。已把 tool_use 降为 audit-only、prose 当唯一主通道，加 `MAX_TURNS` + `max_budget_usd` + spam detector + `interrupt()` 兜底。

---

## 3. 为什么不能借鉴 quria（本次讨论新增，要锁死的点）

曾设想：让 autonomous loop 照常干活，**turn 结束后平台单独调一次 function_calling，从已知 `StageCatalog` 里抽取 `{stage, status, gate}`**，替代"指望模型自觉 emit marker"。看似 quria 范式、且 §15 没覆盖（turn 后抽取 ≠ turn 内 tool 通道）。**但它有致命缺陷：**

**quria 的方案之所以干净，前提是「应用自持有记忆」**——它攥着完整历史、LLM 无记忆，所以"判断状态"和"生成对话"读的是**同一份应用控制的历史，天然一致**。

**platform 不持有记忆**（在 SDK 的 transcript 里），于是独立抽取调用陷入两难：
- **不带历史** → 只看这一轮输出，缺上下文，多轮才能确定的状态判不准；
- **带历史** → 平台得自己复制一份历史喂它，但这份是**外部可观测的清洗文本，不等于 SDK 内部真实 transcript**（缺 thinking、缺 tool 的输入输出）→ 抽取的状态可能和模型实际所处状态对不上 → **双系统记忆不一致**；并且等于平台要**维护第二份记忆，违背零状态定位**。

**反证**：正因为记忆在那个有记忆的会话里，状态判断**无法干净地从会话里剥出来单独做**，只能让**会话自己报** = prose marker。**这恰好是对 platform 现有设计正确性的又一独立佐证。**

---

## 4. 什么时候才值得动（留口子）

- 唯一能真正套用 quria 范式的路：**应用自持有记忆 + 按 stage 显式编排**（每 stage 一个受限 loop，stage 间平台结构化推进），**不走 SDK autonomous loop**。代价：放弃 Agent SDK 的核心价值 + 平台与单一 skill 深度耦合（[`§16.2`](91.design-rationale.md) 警惕的）。**仅当某 skill 的可靠性是商业生命线时才评估，且只对那一个 skill。**
- **工具 spam**：quria 无更优解可借鉴（其自身的提纲 ReAct agent 同样有此风险，也只能靠 recursion_limit）；platform 现有 `max_turns` / `max_budget_usd` / spam detector 已近上限。

---

## 5. 不要再走的弯路（防复读条款）

> ❌ **"用 turn 后独立结构化抽取（function_calling）替代/补强 prose marker"** —— 本架构下记忆不在 platform 手里，抽取上下文必与 SDK 会话不一致（§3）。2026-05-30 讨论已否定。
>
> 想推翻：先证明 platform 已改为「应用自持有记忆」，否则此路不通——届时讨论的也不再是"优化 marker"，而是"是否弃用 Agent SDK"。
