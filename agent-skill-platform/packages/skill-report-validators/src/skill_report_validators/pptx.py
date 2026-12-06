"""Deck validation core — ``mcp__pptx__validate_deck``.

Static-analyses a compiled ``.pptx`` (OOXML zip) and reports the layout faults
that otherwise ship silently because nothing renders the deck before delivery:
content placed off the slide canvas, text boxes stacked on top of each other,
leftover placeholder text, and (advisory) text that overflows its box.

Why validate the compiled .pptx and not the slide JS: the .pptx is the artifact
the user opens, and its geometry is declarative (every shape carries an absolute
``<a:off>``/``<a:ext>`` in EMU). Reading that is the PPTX analog of how
``figures`` SSR-renders the real figure-spec — we check the thing that ships, not
the code that produced it, so a passing check matches what opens.

Why pure stdlib (zipfile + ElementTree) and no Node: unlike ``figures`` (which
needs echarts to render), parsing OOXML geometry needs nothing beyond the
standard library, so this server never self-disables.

Severity split (tuned on real decks — see the design notes in the PR):
  * **failure** (block; the skill must fix before delivering): off-slide,
    text-on-text overlap, placeholder text, empty charts (a chart part with
    zero data series). These are zero-false-positive on a real deck — every hit
    is genuinely invisible/broken content.
  * **warning** (advisory only): text overflow and text-on-shape overlap.
    PowerPoint does not clip text boxes, so an overflowing single line spills
    harmlessly; box-overflow estimation is inherently fuzzy (no font metrics),
    so it informs but never blocks — otherwise a must-pass loop never converges.
    Overflow is split by shrink-to-fit: ``overflow_no_autofit`` (no
    ``fit:"shrink"`` → text really spills and covers what is below; the
    actionable, higher-signal case) vs ``overflow`` (autofit may rescale it).
"""

from __future__ import annotations

import io
import logging
import math
import posixpath
import re
import zipfile
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET  # Element type + ParseError only

# defusedxml for the actual parse: the .pptx is model-generated content, so its
# XML is untrusted (entity-expansion / billion-laughs). Same precedent as
# ``online_search`` parsing external RSS. Returns stdlib Element / raises ParseError.
from defusedxml.ElementTree import fromstring as xml_fromstring

logger = logging.getLogger(__name__)

_SERVER_NAME = "pptx"
_TOOL_NAME = "validate_deck"

TOOL_NAMES: tuple[str, ...] = (f"mcp__{_SERVER_NAME}__{_TOOL_NAME}",)

_DEFAULT_DECK = "output/presentation.pptx"

_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_P = "http://schemas.openxmlformats.org/presentationml/2006/main"
_C = "http://schemas.openxmlformats.org/drawingml/2006/chart"
_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
_NS = {"a": _A, "p": _P}

_EMU_PER_INCH = 914400
_EMU_PER_PT = 12700
_DEFAULT_FONT_PT = 18.0  # pptxgenjs default when a run carries no explicit sz

# Default text-box insets (EMU): 0.1in left/right, 0.05in top/bottom.
_INS_LR_DEFAULT = 91440
_INS_TB_DEFAULT = 45720

# Tuning constants (validated against a 53-slide real deck):
_OFFSLIDE_MIN_FRAC = 0.25  # fraction of a shape that must be off-canvas to flag
_OVERLAP_MIN_FRAC = 0.5  # fraction of the SMALLER box that must be covered
_OVERFLOW_MIN_LINES = 2  # single line never clips in PowerPoint → ignore
_OVERFLOW_MIN_RATIO = 1.5  # needed-height / available-height before we warn
_MAX_REPORTED = 40  # cap each list; a broken table can emit dozens of one fault

_PLACEHOLDER_RE = re.compile(
    r"\b(lorem|ipsum|todo|tbd|placeholder|xxxx+)\b", re.IGNORECASE
)

_TOOL_DESCRIPTION = (
    "Validate a compiled PowerPoint deck (.pptx) for layout faults by static-"
    "analysing its OOXML geometry (no rendering). Call this AFTER `node compile.js` "
    "produces the deck and BEFORE finishing; fix every `failures` entry and "
    "recompile until ok=true.\n"
    "\n"
    "Pass `path`: the deck path relative to your workspace (default "
    f"'{_DEFAULT_DECK}'). Returns {{ok, slides, failure_count, warning_count, "
    "failures:[...], warnings:[...]}}. FAILURES block delivery — they are content "
    "the viewer cannot see or read: `off_slide` (a shape/text extends past the "
    "slide canvas), `overlap_text` (two text boxes stack on each other), "
    "`placeholder` (lorem/TODO/xxxx left in), `empty_chart` (a chart with no "
    "data series — it renders blank; usually a wrong addChart() data shape, e.g. "
    "a SCATTER built like a BUBBLE). WARNINGS are advisory and do not block: "
    '`overflow_no_autofit` (text exceeds its box and has no `fit:"shrink"`, so it '
    "spills over and covers what is below — add shrink-to-fit or enlarge the box) "
    "and `overflow` (exceeds the box but autofit may rescale it)."
)

# Public aliases for consumers
SERVER_NAME = _SERVER_NAME
TOOL_NAME = _TOOL_NAME
TOOL_DESCRIPTION = _TOOL_DESCRIPTION
DEFAULT_DECK = _DEFAULT_DECK
MAX_REPORTED = _MAX_REPORTED
PATH_INPUT_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        "path": {
            "type": "string",
            "description": f"Deck path relative to the workspace. Default '{_DEFAULT_DECK}'.",
        }
    },
}


# ── OOXML parsing ──────────────────────────────────────────────────────────


def _int_attr(el: ET.Element | None, name: str) -> int | None:
    if el is None:
        return None
    v = el.get(name)
    return int(v) if v is not None and v.lstrip("-").isdigit() else None


def _slide_size(z: zipfile.ZipFile) -> tuple[int, int]:
    root = xml_fromstring(z.read("ppt/presentation.xml"))
    sz = root.find("p:sldSz", _NS)
    cx = _int_attr(sz, "cx") or 0
    cy = _int_attr(sz, "cy") or 0
    return cx, cy


def _text_of(txbody: ET.Element) -> str:
    return "".join(t.text or "" for t in txbody.findall(".//a:t", _NS))


def _max_font_pt(txbody: ET.Element) -> float:
    sizes: list[float] = []
    for rpr in (*txbody.findall(".//a:rPr", _NS), *txbody.findall(".//a:defRPr", _NS)):
        v = rpr.get("sz")
        if v is not None and v.isdigit():
            sizes.append(int(v) / 100)
    return max(sizes) if sizes else _DEFAULT_FONT_PT


def _has_autofit(txbody: ET.Element) -> bool:
    bp = txbody.find("a:bodyPr", _NS)
    if bp is None:
        return False
    return (
        bp.find("a:normAutofit", _NS) is not None
        or bp.find("a:spAutoFit", _NS) is not None
    )


def _body_insets(txbody: ET.Element) -> tuple[int, int, str]:
    """Return (left+right insets, top+bottom insets, wrap-mode) in EMU."""
    bp = txbody.find("a:bodyPr", _NS)
    if bp is None:
        return _INS_LR_DEFAULT, _INS_TB_DEFAULT, "square"
    lr = (_int_attr(bp, "lIns") or 91440) + (_int_attr(bp, "rIns") or 91440)
    tb = (_int_attr(bp, "tIns") or 45720) + (_int_attr(bp, "bIns") or 45720)
    return lr, tb, bp.get("wrap", "square") or "square"


def _shapes(sptree: ET.Element | None) -> list[dict[str, Any]]:
    """Every shape/picture/frame carrying an explicit transform, as flat dicts."""
    out: list[dict[str, Any]] = []
    if sptree is None:
        return out
    for tag in ("p:sp", "p:pic", "p:graphicFrame"):
        for sp in sptree.findall(tag, _NS):
            xfrm = sp.find(".//a:xfrm", _NS)
            if xfrm is None:
                continue
            x = _int_attr(xfrm.find("a:off", _NS), "x")
            y = _int_attr(xfrm.find("a:off", _NS), "y")
            cx = _int_attr(xfrm.find("a:ext", _NS), "cx")
            cy = _int_attr(xfrm.find("a:ext", _NS), "cy")
            if None in (x, y, cx, cy):
                continue
            nv = sp.find(".//*[@name]")
            out.append(
                {
                    "name": nv.get("name") if nv is not None else tag,
                    "x": x,
                    "y": y,
                    "cx": cx,
                    "cy": cy,
                    "tx": sp.find("p:txBody", _NS),
                }
            )
    return out


def _slide_chart_parts(z: zipfile.ZipFile, slide_name: str) -> list[str]:
    """Chart XML part names (``ppt/charts/chartN.xml``) referenced by a slide.

    Charts live in their own OOXML part and are wired to the slide through its
    ``_rels`` file; the slide XML only carries an ``r:id``. We resolve those
    relationships so an empty chart can be reported against the slide it sits on.
    """
    rels_name = posixpath.join(
        posixpath.dirname(slide_name), "_rels", posixpath.basename(slide_name) + ".rels"
    )
    try:
        rels = xml_fromstring(z.read(rels_name))
    except (KeyError, ET.ParseError):
        return []
    parts: list[str] = []
    for rel in rels.findall(f"{{{_REL}}}Relationship"):
        if not (rel.get("Type") or "").endswith("/chart"):
            continue
        target = rel.get("Target") or ""
        # Targets are absolute ("/ppt/charts/chart6.xml") or relative to the
        # slide dir ("../charts/chart6.xml"); normalise both to a zip part name.
        if target.startswith("/"):
            parts.append(target.lstrip("/"))
        else:
            parts.append(
                posixpath.normpath(
                    posixpath.join(posixpath.dirname(slide_name), target)
                )
            )
    return parts


def _chart_series_count(z: zipfile.ZipFile, part: str) -> int | None:
    """Number of ``<c:ser>`` series in a chart part. None if it can't be read.

    A chart with zero series renders as a blank frame — the most common cause is
    feeding ``addChart()`` the wrong data shape (e.g. a SCATTER built with a
    single series + a ``sizes`` field, which pptxgenjs silently drops). This is
    invisible to the geometry checks because the frame itself is positioned fine.
    """
    try:
        root = xml_fromstring(z.read(part))
    except (KeyError, ET.ParseError):
        return None
    return len(root.findall(f".//{{{_C}}}ser"))


# ── checks ─────────────────────────────────────────────────────────────────


def _char_advance_pt(ch: str, font_pt: float) -> float:
    """Rough per-char advance: CJK/fullwidth ~1em, narrow latin ~0.28em, else ~0.5em."""
    if ord(ch) >= 0x2E80:
        return font_pt
    if ch in " .,:;'!|il":
        return font_pt * 0.28
    return font_pt * 0.5


def _overflow_ratio(shape: dict[str, Any]) -> dict[str, Any] | None:
    """Estimate needed-vs-available text height. None when there's no wrapped text."""
    tx: ET.Element | None = shape["tx"]
    if tx is None or not _text_of(tx).strip():
        return None
    paras = tx.findall("a:p", _NS)
    if not paras:
        return None
    font_pt = _max_font_pt(tx)
    lr_ins, tb_ins, wrap = _body_insets(tx)
    usable_w_pt = (shape["cx"] - lr_ins) / _EMU_PER_PT
    avail_h_pt = (shape["cy"] - tb_ins) / _EMU_PER_PT
    if usable_w_pt <= 0 or avail_h_pt <= 0:
        return None

    lines = 0
    for p in paras:
        run = "".join(t.text or "" for t in p.findall(".//a:t", _NS))
        if not run or wrap == "none":
            lines += 1
            continue
        width_pt = sum(_char_advance_pt(c, font_pt) for c in run)
        lines += max(1, math.ceil(width_pt / usable_w_pt))

    needed_h_pt = lines * font_pt * 1.2
    return {
        "lines": lines,
        "ratio": round(needed_h_pt / avail_h_pt, 2),
        "font_pt": font_pt,
        "autofit": _has_autofit(tx),
    }


def _outside_fraction(shape: dict[str, Any], sw: int, sh: int) -> float:
    """Fraction of a shape's area that falls outside the canvas (0 = fully inside).

    Area-based so a thin overhang (intentional bleed) reads as ~0 while a shape
    pushed mostly/entirely off-canvas reads near 1.
    """
    vis_w = max(0, min(shape["x"] + shape["cx"], sw) - max(shape["x"], 0))
    vis_h = max(0, min(shape["y"] + shape["cy"], sh) - max(shape["y"], 0))
    area = shape["cx"] * shape["cy"]
    if area <= 0:
        return 0.0
    return 1 - (vis_w * vis_h) / area


def _overlap_frac(a: dict[str, Any], b: dict[str, Any]) -> float:
    """Intersection area as a fraction of the SMALLER box (0 when disjoint)."""
    ix = max(0, min(a["x"] + a["cx"], b["x"] + b["cx"]) - max(a["x"], b["x"]))
    iy = max(0, min(a["y"] + a["cy"], b["y"] + b["cy"]) - max(a["y"], b["y"]))
    inter = ix * iy
    if inter <= 0:
        return 0.0
    smaller = min(a["cx"] * a["cy"], b["cx"] * b["cy"])
    return inter / smaller if smaller else 0.0


def _is_text(shape: dict[str, Any]) -> bool:
    return shape["tx"] is not None and _text_of(shape["tx"]).strip() != ""


def _in(emu: int) -> float:
    return round(emu / _EMU_PER_INCH, 2)


def validate_deck_bytes(data: bytes) -> dict[str, Any]:
    """Pure validator: parse a .pptx from bytes and return the verdict dict.

    Kept free of MCP/path concerns so it is unit-testable against fixture decks.
    The bytes are wrapped in io.BytesIO so no temp file is needed.
    """
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, OSError) as exc:
        return {"ok": False, "error": f"not a readable .pptx: {exc}"}

    with z:
        try:
            sw, sh = _slide_size(z)
        except (KeyError, ET.ParseError) as exc:
            return {"ok": False, "error": f"unreadable presentation.xml: {exc}"}
        if sw <= 0 or sh <= 0:
            return {"ok": False, "error": "missing or invalid slide size"}
        slide_names = sorted(
            (n for n in z.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
            key=lambda n: int(re.findall(r"\d+", n)[-1]),
        )
        failures: list[dict[str, Any]] = []
        warnings: list[dict[str, Any]] = []

        for n in slide_names:
            sidx = int(re.findall(r"\d+", n)[-1])
            try:
                root = xml_fromstring(z.read(n))
            except ET.ParseError as exc:
                failures.append(
                    {
                        "slide": sidx,
                        "kind": "parse_error",
                        "name": n,
                        "detail": str(exc),
                    }
                )
                continue
            shapes = _shapes(root.find(".//p:cSld/p:spTree", _NS))

            # Empty charts — a chart part with zero data series renders as a
            # blank frame. Geometry checks miss it (the frame is positioned
            # fine), so descend into the referenced chart parts here.
            for part in _slide_chart_parts(z, n):
                if _chart_series_count(z, part) == 0:
                    failures.append(
                        {
                            "slide": sidx,
                            "kind": "empty_chart",
                            "name": posixpath.basename(part),
                            "detail": (
                                "chart has no data series — it renders blank. "
                                "Check the data passed to addChart(): a SCATTER "
                                "needs separate X and Y value series, not one "
                                "series with a `sizes` field (that is BUBBLE)."
                            ),
                        }
                    )

            for s in shapes:
                # off-slide — area-based, not edge-based. A small overhang is
                # intentional design (full-bleed backgrounds, decorative shapes
                # peeking off the edge), so flagging *any* overhang would make
                # the must-fix loop fight legitimate bleed and never converge.
                # We flag only when most of the shape is genuinely lost.
                outside = _outside_fraction(s, sw, sh)
                if outside > _OFFSLIDE_MIN_FRAC:
                    failures.append(
                        {
                            "slide": sidx,
                            "kind": "off_slide",
                            "name": s["name"],
                            "detail": f"{round(outside * 100)}% of it is off the {_in(sw)}x{_in(sh)}in canvas",
                        }
                    )
                # placeholder text
                if s["tx"] is not None:
                    t = _text_of(s["tx"])
                    m = _PLACEHOLDER_RE.search(t)
                    if m:
                        failures.append(
                            {
                                "slide": sidx,
                                "kind": "placeholder",
                                "name": s["name"],
                                "detail": f"placeholder text {m.group(0)!r} in {t[:40]!r}",
                            }
                        )
                # overflow (advisory). Split by autofit: a box with shrink-to-fit
                # (`fit:"shrink"`) will be rescaled by PowerPoint, so its overflow
                # is benign; a box WITHOUT it genuinely spills past its edge and
                # covers whatever sits below — higher signal, distinct kind so the
                # model knows the actionable fix (add fit:"shrink"). Both stay
                # warnings: the estimate is fuzzy (no font metrics), so blocking on
                # it would fight legitimate single-overhang text and never converge.
                est = _overflow_ratio(s)
                if (
                    est is not None
                    and est["lines"] >= _OVERFLOW_MIN_LINES
                    and est["ratio"] > _OVERFLOW_MIN_RATIO
                ):
                    base = (
                        f"~{est['lines']} lines at {est['font_pt']}pt, "
                        f"~{est['ratio']}x the box height"
                    )
                    if est["autofit"]:
                        warnings.append(
                            {
                                "slide": sidx,
                                "kind": "overflow",
                                "name": s["name"],
                                "detail": base + " (autofit may shrink)",
                            }
                        )
                    else:
                        warnings.append(
                            {
                                "slide": sidx,
                                "kind": "overflow_no_autofit",
                                "name": s["name"],
                                "detail": (
                                    base + " — no shrink-to-fit, so the text spills "
                                    "past the box and covers what is below; add "
                                    '`fit:"shrink"` or enlarge the box.'
                                ),
                            }
                        )

            # Text-on-text overlap only. Text-on-shape (text over a background
            # card) is the dominant *legitimate* PPT pattern — on a real deck it
            # fires ~20x per slide, so flagging it (even as a warning) is pure
            # noise we can't cheaply separate from a true collision without
            # z-order/fill analysis. Left out deliberately.
            texts = [s for s in shapes if _is_text(s)]
            for i in range(len(texts)):
                for j in range(i + 1, len(texts)):
                    frac = _overlap_frac(texts[i], texts[j])
                    if frac >= _OVERLAP_MIN_FRAC:
                        failures.append(
                            {
                                "slide": sidx,
                                "kind": "overlap_text",
                                "name": f"{texts[i]['name']} × {texts[j]['name']}",
                                "detail": f"{round(frac * 100)}% overlap",
                            }
                        )

        result: dict[str, Any] = {
            "ok": not failures,
            "slides": len(slide_names),
            "failure_count": len(failures),
            "warning_count": len(warnings),
            "failures": failures[:_MAX_REPORTED],
            "warnings": warnings[:_MAX_REPORTED],
        }
        if len(failures) > _MAX_REPORTED or len(warnings) > _MAX_REPORTED:
            result["note"] = (
                f"lists truncated to {_MAX_REPORTED} each; see failure_count / "
                "warning_count for totals"
            )
        return result


def validate_deck_file(path: Path) -> dict[str, Any]:
    """Thin wrapper: read file bytes then delegate to validate_deck_bytes."""
    try:
        data = path.read_bytes()
    except OSError as exc:
        return {"ok": False, "error": f"not a readable .pptx: {exc}"}
    return validate_deck_bytes(data)


def _err(msg: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": f"Error: {msg}"}], "is_error": True}


err = _err
