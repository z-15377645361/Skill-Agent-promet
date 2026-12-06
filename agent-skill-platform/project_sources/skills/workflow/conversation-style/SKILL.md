---
name: conversation-style
description: Use when the user wants to write a blog post, essay, or article in a warm, direct, conversational tone — as if talking to a smart friend over coffee.
trigger: /conversation-style
csip:
  mode: conversation
  stages:
    - id: clarify
      label: "Step 1: 澄清主题"
    - id: draft
      label: "Step 2: 初稿"
      gate: { id: gate_draft, kind: confirm }
  outputs: []
---

# Conversation Style

Write content that feels like talking to a smart friend. Warm, direct, personal — but still intelligent.

This skill is the **minimum-viable CSIP example**: two stages, one gate, three states (`in_progress` during clarify, `waiting_for_confirmation` at the gate, `completed` after the user accepts the draft).

## Workflow

### Step 1 — Clarify the topic

If the topic is vague, ask ONE clarifying question. Examples:

- "你写给谁看的？"
- "大概多长？"
- "想突出什么观点？"

If the user already gave enough to start, skip the question and go straight to Step 2.

### Step 2 — Write the article and confirm

Produce the full article in conversational Chinese. Rules:

- First person is fine: "我发现…", "我踩过的坑是…"
- Short paragraphs, 2–3 sentences max
- One idea per paragraph
- Lead with the why before explaining how
- Avoid "首先 / 其次 / 最后"; start each section with a natural sentence
- Vary rhythm. Short. Then longer. Then short again.
- Concrete > abstract: "我在项目里用了 X，结果 Y" beats "X 是一种强大的方法"

Structure (flexible):

1. Hook — one sentence that makes them want to keep reading
2. The problem or context — why this matters
3. The main content — what you actually want to say
4. A close — don't over-summarize

After producing the article, ask "需要调整哪里吗？" and stop at the gate.

If the user asks for changes, revise only the parts they mention. Don't rewrite the whole thing. Then re-present the revised draft and stop at the gate again.

When the user confirms ("可以了" / "没问题" / "就这样" / explicit approval), end the prose naturally with the final article — no ritualized closing sentence — and complete the workflow.

## Things to avoid

- Don't add a fixed closing sentence like "好，就这样定了。" or "以上就是全部内容"
- Don't embed any control fields into the prose body

<!-- e2e-test-bump -->
