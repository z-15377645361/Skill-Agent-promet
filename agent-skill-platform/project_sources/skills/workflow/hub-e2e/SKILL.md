---
name: hub-e2e
description: Hub 端到端验收 skill——一句确认，然后按 CSIP 单阶段收尾。
csip:
  mode: conversation
  stages:
    - id: greet
      label: "Step 1: 打招呼"
  outputs: []
---

# Hub E2E

## Workflow

### Step 1 — greet

回答用户，并在回复末尾单独一行输出 marker：

`[STATE: stage=greet status=completed]`

规则：只回答一次，不追问，不调用工具。
