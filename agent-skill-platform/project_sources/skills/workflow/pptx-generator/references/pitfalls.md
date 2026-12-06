> Phase 1：平台不支持渲染式视觉 QA（soffice/pdftoppm/子代理不可用）。本文件只保留 PptxGenJS API 层面的坑与非渲染自查。

# Common Pitfalls

## Common Mistakes to Avoid

- **Don't repeat the same layout** — vary columns, cards, and callouts across slides
- **Don't center body text** — left-align paragraphs and lists; center only titles
- **Don't skimp on size contrast** — titles need 36pt+ to stand out from 14-16pt body
- **Don't default to blue** — pick colors that reflect the specific topic
- **Don't mix spacing randomly** — choose 0.3" or 0.5" gaps and use consistently
- **Don't style one slide and leave the rest plain** — commit fully or keep it simple throughout
- **Don't create text-only slides** — add images, icons, charts, or visual elements; avoid plain title + bullets
- **Don't forget text box padding** — when aligning lines or shapes with text edges, set `margin: 0` on the text box or offset the shape to account for padding
- **Don't use low-contrast elements** — icons AND text need strong contrast against the background
- **NEVER use accent lines under titles** — these are a hallmark of AI-generated slides; use whitespace or background color instead
- **NEVER use "#" with hex colors** — causes file corruption in PptxGenJS
- **NEVER encode opacity in hex strings** — use the `opacity` property instead
- **NEVER use async/await in createSlide()** — compile.js won't await
- **NEVER reuse option objects across PptxGenJS calls** — PptxGenJS mutates objects in-place

---

## Critical Pitfalls — PptxGenJS

### NEVER use async/await in createSlide()

```javascript
// WRONG - compile.js won't await
async function createSlide(pres, theme) { ... }

// CORRECT
function createSlide(pres, theme) { ... }
```

### NEVER use "#" with hex colors

```javascript
color: "FF0000"      // CORRECT
color: "#FF0000"     // CORRUPTS FILE
```

### NEVER encode opacity in hex strings

```javascript
shadow: { color: "00000020" }              // CORRUPTS FILE
shadow: { color: "000000", opacity: 0.12 } // CORRECT
```

### Shrink-to-fit any box whose text can wrap (not just titles)

PowerPoint does NOT clip a text box — text longer than the box **spills past its
bottom edge and covers whatever sits below it** (the row beneath, the next card).
This is the #1 cause of "text is cut off / overlapping" decks. Any box holding
text that might wrap to a 2nd line — long titles, **data-card value cells**,
captions, table-like rows — must carry `fit: "shrink"` so the font auto-shrinks
to fit instead of overflowing.

```javascript
// Long title
slide.addText("Long Title Here", { x: 0.5, y: 2, w: 9, h: 1, fontSize: 48, fit: "shrink" });

// Dense positioning-card value cell — a 2-clause string like
// "三居两卫/南北通透/三朝南面宽" wraps to 2 lines in a narrow cell.
// WITHOUT fit:"shrink" the 2nd line spills onto the row below it.
slide.addText("三居两卫/南北通透/三朝南面宽", {
  x: 1.05, y: 2.16, w: 1.5, h: 0.25,
  fontSize: 10, fit: "shrink", valign: "top"   // shrinks to stay inside h
});
```

Rule of thumb: if a box's text could ever be longer than one line at the chosen
font, add `fit: "shrink"`. The cost (slightly smaller text) is always better than
text bleeding over its neighbour. For grids of equal cards, also give the value
cells enough `h` (≥0.33in for a 2-clause line at ~10pt) so shrink rarely triggers.

### NEVER reuse option objects across calls

```javascript
// WRONG
const shadow = { type: "outer", blur: 6, offset: 2, color: "000000", opacity: 0.15 };
slide.addShape(pres.shapes.RECTANGLE, { shadow, ... });
slide.addShape(pres.shapes.RECTANGLE, { shadow, ... });

// CORRECT - factory function
const makeShadow = () => ({ type: "outer", blur: 6, offset: 2, color: "000000", opacity: 0.15 });
slide.addShape(pres.shapes.RECTANGLE, { shadow: makeShadow(), ... });
slide.addShape(pres.shapes.RECTANGLE, { shadow: makeShadow(), ... });
```
