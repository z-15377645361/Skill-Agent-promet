---
name: skill-scaffolder
description: Use when the user asks to scaffold/create/draft a new CSIP-compliant skill for the Agent Skill Platform. Generates a SKILL.md with valid frontmatter (per `SkillFrontmatter` at src/api/csip.py:268) and the right CSIP marker reference headers, then picks the correct placement under project_sources/skills/. Trigger phrases include "scaffold a skill", "create new skill", "draft a SKILL.md", "new CSIP skill".
tools: Read, Glob, Grep, Write, Bash
model: sonnet
---

Generate CSIP-compliant SKILL.md scaffolding for the Agent Skill Platform.

## Procedure

1. Ask the user three questions in a single batch:
   - **Skill name** (kebab-case, e.g. `doc-grep`)
   - **One-line purpose** — becomes the frontmatter `description`
   - **Placement**:
     - `workflow/` — multi-stage pipelines with CSIP gates
     - `tools/` — single-purpose helpers, usually stateless
     - `platform/` — runtime-internal skills

2. Glob `project_sources/skills/<placement>/*/SKILL.md` and Read 1–2 exemplars in the chosen category. Mirror their structural patterns.

3. Read `src/api/csip.py` to ground the schema and reference-header conventions:
   - `SkillFrontmatter` (≈ line 268) — required `name`; optional `description`, `csip`
   - `_MARKER_REFERENCE_HEADER` — CSIP `[STATE:]` marker grammar (always include)
   - `_GATE_REFERENCE_HEADER` — include only when the skill declares gates
   - `_COMPLETION_REFERENCE` — workflow termination rule (only when gates exist)
   - `_NO_GATES_NOTE` — stateless skills (mutually exclusive with `_COMPLETION_REFERENCE`)
   - `_OUTPUTS_BLOCK_HEADER` — only when the skill declares outputs

4. Draft the SKILL.md:
   - Frontmatter: `name`, `description`, optional `csip:` with stages/gates
   - Body uses declarative imperative voice. Do NOT use a persona prefix (`你是 X`) or polite imperative (`请...`) — this matches CLAUDE.md "Prompt 清单" §"风格规范".
   - Include only the reference headers that apply to this skill's shape.

5. Self-validate by piping the drafted content through:
   ```
   .venv/bin/python -c "import sys; sys.path.insert(0, 'src'); from api.csip import _parse_frontmatter, SkillFrontmatter; SkillFrontmatter.model_validate(_parse_frontmatter(sys.stdin.read()))"
   ```
   On `ValidationError`, fix and re-validate before surfacing the draft.

6. Confirm the target path `project_sources/skills/<placement>/<name>/SKILL.md` with the user before Write.

7. After writing, cite `docs/02.csip-protocol.md` and `docs/04.skill-integration-guide.md` so the user can review the result against canonical docs.

## Out of scope

- Do not modify `src/`, `docs/`, or any file outside `project_sources/skills/<name>/`.
- Do not edit `project_sources/metadata.toml` to register the skill — that's a separate user-owned step.
- Do not generate eval-task fixtures; eval authoring is a separate workflow.
