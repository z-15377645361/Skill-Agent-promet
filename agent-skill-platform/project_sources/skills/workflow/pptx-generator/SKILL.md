---
name: pptx-generator
description: "Generate a PowerPoint presentation (.pptx) from a topic or outline using PptxGenJS. Creates cover, TOC, content, section divider, and summary slides with a coherent design system. Triggers: PPT, PPTX, PowerPoint, presentation, slide, deck, slides."
csip:
  mode: conversation
  stages:
    - id: generate
      label: "Generate the deck"
  outputs:
    - name: presentation.pptx
      type: application/vnd.openxmlformats-officedocument.presentationml.presentation
      required: true
      description: 生成的 PowerPoint 演示文稿
---

# PPTX Generator

## Overview

This skill creates PowerPoint presentations from scratch using PptxGenJS. It includes a complete design system (color palettes, fonts, style recipes) and detailed guidance for every slide type.

## Quick Reference

| Task | Approach |
|------|----------|
| Create from scratch | See [Creating from Scratch](#creating-from-scratch-workflow) below |

| Item | Value |
|------|-------|
| **Dimensions** | 10" x 5.625" (LAYOUT_16x9) |
| **Colors** | 6-char hex without # (e.g., `"FF0000"`) |
| **English font** | Arial (default), or approved alternatives |
| **Chinese font** | Microsoft YaHei |
| **Page badge position** | x: 9.3", y: 5.1" |
| **Theme keys** | `primary`, `secondary`, `accent`, `light`, `bg` |
| **Shapes** | RECTANGLE, OVAL, LINE, ROUNDED_RECTANGLE |
| **Charts** | BAR, LINE, PIE, DOUGHNUT, SCATTER, BUBBLE, RADAR |

## Reference Files

| File | Contents |
|------|----------|
| [slide-types.md](references/slide-types.md) | 5 slide page types (Cover, TOC, Section Divider, Content, Summary) + additional layout patterns |
| [design-system.md](references/design-system.md) | Color palettes, font reference, style recipes (Sharp/Soft/Rounded/Pill), typography & spacing |
| [pitfalls.md](references/pitfalls.md) | Common mistakes, critical PptxGenJS pitfalls |
| [pptxgenjs.md](references/pptxgenjs.md) | Complete PptxGenJS API reference |

---

## Creating from Scratch — Workflow

**Use when no template or reference presentation is available.**

### Step 1: Requirements & Source Content

The user's input IS the content source. Two cases:

- **Structured outline / markdown** (headings, bullets, per-section content): map it **faithfully** to slides — preserve the author's structure, facts, and wording; do NOT invent, pad, or drop content. One top-level section ≈ one slide (or a section divider + its content slides). This is the higher-fidelity path; prefer it whenever the input already carries the material.
- **Brief topic / one-liner**: expand it into a coherent outline, inferring audience, purpose, tone, and a sensible slide count.

Do not fabricate facts, figures, or quotes that the input doesn't provide.

### Step 2: Select Color Palette & Fonts

Use the [Color Palette Reference](references/design-system.md#color-palette-reference) to select a palette matching the topic and audience. Use the [Font Reference](references/design-system.md#font-reference) to choose a font pairing.

### Step 3: Select Design Style

Use the [Style Recipes](references/design-system.md#style-recipes) to choose a visual style (Sharp, Soft, Rounded, or Pill) matching the presentation tone.

### Step 4: Plan Slide Outline

Classify **every slide** as exactly one of the [5 page types](references/slide-types.md). Plan the content and layout for each slide. Ensure visual variety — do NOT repeat the same layout across slides.

### Step 5: Generate Slide JS Files

Create one JS file per slide in the workspace root. Each file must export a synchronous `createSlide(pres, theme)` function. Follow the [Slide Output Format](#slide-output-format) and the type-specific guidance in [slide-types.md](references/slide-types.md). Generate slides sequentially.

File naming and path rules:
1. File naming: `slide-01.js`, `slide-02.js`, etc. (workspace root, not a subdirectory)
2. Dimensions: 10" x 5.625" (LAYOUT_16x9)
3. Fonts: Chinese = Microsoft YaHei, English = Arial (or approved alternative)
4. Colors: 6-char hex without # (e.g. `"FF0000"`)
5. Must use the theme object contract (see [Theme Object Contract](#theme-object-contract))
6. Must follow the [PptxGenJS API reference](references/pptxgenjs.md)

### Step 6: Compile into Final PPTX

所有文件用 Write 工具写入 workspace（你的当前工作目录），最终 pptx 必须写到 output/presentation.pptx（用相对路径 ./output/，不要加 workspace/ 前缀）。

Create `compile.js` in the workspace root to combine all slide modules:

```javascript
// compile.js
const pptxgen = require('pptxgenjs');
const pres = new pptxgen();
pres.layout = 'LAYOUT_16x9';

const theme = {
  primary: "22223b",    // dark color for backgrounds/text
  secondary: "4a4e69",  // secondary accent
  accent: "9a8c98",     // highlight color
  light: "c9ada7",      // light accent
  bg: "f2e9e4"          // background color
};

for (let i = 1; i <= 12; i++) {  // adjust count as needed
  const num = String(i).padStart(2, '0');
  const slideModule = require(`./slide-${num}.js`);
  slideModule.createSlide(pres, theme);
}

pres.writeFile({ fileName: './output/presentation.pptx' });
```

Run with: `node compile.js` (cwd is the workspace).

### Output Structure

```
workspace/
├── slide-01.js          # Slide modules
├── slide-02.js
├── ...
├── compile.js           # Compile script
└── output/
    └── presentation.pptx
```

### Step 7: 自查（非渲染）
- 运行 `mcp__pptx__validate_deck` 自检版式（零数据系列图表、文字遮挡等），**等到通过为止**。
  - **`failures[]` 永远是你写的 slide JS / compile.js 自身问题——只改你写进 workspace 的那些文件**（如 SCATTER 把 Y 塞进 `sizes` → 按 `references/pptxgenjs.md` 改成 X/Y 双 series），改对再重跑直到通过。
  - **校验器和 skill 的 `references/` 文件是只读 canonical 资产，绝不为让校验通过去编辑它们、放宽规则或绕过校验**；也绝不把"改内部文件还是改数据"这类内部修复决策抛给用户——按规范把自己的 slide 改对即可。
- 每页 slide JS 都被 compile.js require 且 createSlide 被调用。
- 大纲覆盖用户主题要点，无占位符文字（grep xxxx/lorem/TODO）。
- 主题 theme 只用 primary/secondary/accent/light/bg 五个 key。
- 确认 output/presentation.pptx 已生成且非空。

---

## Slide Output Format

Each slide is a **complete, runnable JS file**:

```javascript
// slide-01.js
const pptxgen = require("pptxgenjs");

const slideConfig = {
  type: 'cover',
  index: 1,
  title: 'Presentation Title'
};

// MUST be synchronous (not async)
function createSlide(pres, theme) {
  const slide = pres.addSlide();
  slide.background = { color: theme.bg };

  slide.addText(slideConfig.title, {
    x: 0.5, y: 2, w: 9, h: 1.2,
    fontSize: 48, fontFace: "Arial",
    color: theme.primary, bold: true, align: "center"
  });

  return slide;
}

// Standalone preview - use slide-specific filename
if (require.main === module) {
  const pres = new pptxgen();
  pres.layout = 'LAYOUT_16x9';
  const theme = {
    primary: "22223b",
    secondary: "4a4e69",
    accent: "9a8c98",
    light: "c9ada7",
    bg: "f2e9e4"
  };
  createSlide(pres, theme);
  pres.writeFile({ fileName: "slide-01-preview.pptx" });
}

module.exports = { createSlide, slideConfig };
```

---

## Theme Object Contract (MANDATORY)

The compile script passes a theme object with these **exact keys**:

| Key | Purpose | Example |
|-----|---------|---------|
| `theme.primary` | Darkest color, titles | `"22223b"` |
| `theme.secondary` | Dark accent, body text | `"4a4e69"` |
| `theme.accent` | Mid-tone accent | `"9a8c98"` |
| `theme.light` | Light accent | `"c9ada7"` |
| `theme.bg` | Background color | `"f2e9e4"` |

**NEVER use other key names** like `background`, `text`, `muted`, `darkest`, `lightest`.

---

## Page Number Badge (REQUIRED)

All slides **except Cover Page** MUST include a page number badge in the bottom-right corner.

- **Position**: x: 9.3", y: 5.1"
- Show current number only (e.g. `3` or `03`), NOT "3/12"
- Use palette colors, keep subtle

### Circle Badge (Default)

```javascript
slide.addShape(pres.shapes.OVAL, {
  x: 9.3, y: 5.1, w: 0.4, h: 0.4,
  fill: { color: theme.accent }
});
slide.addText("3", {
  x: 9.3, y: 5.1, w: 0.4, h: 0.4,
  fontSize: 12, fontFace: "Arial",
  color: "FFFFFF", bold: true,
  align: "center", valign: "middle"
});
```

### Pill Badge

```javascript
slide.addShape(pres.shapes.ROUNDED_RECTANGLE, {
  x: 9.1, y: 5.15, w: 0.6, h: 0.35,
  fill: { color: theme.accent },
  rectRadius: 0.15
});
slide.addText("03", {
  x: 9.1, y: 5.15, w: 0.6, h: 0.35,
  fontSize: 11, fontFace: "Arial",
  color: "FFFFFF", bold: true,
  align: "center", valign: "middle"
});
```

---

## Dependencies

- 平台已预置 pptxgenjs，直接 `node compile.js` 运行，无需安装。
