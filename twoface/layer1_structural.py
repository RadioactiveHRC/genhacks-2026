"""Layer 1: structural tricks that make the text layer differ from the page.

Findings alone never BLOCK (searchable scans and tagged PDFs legitimately use
invisible text and /ActualText).  They are evidence that Layer 2 turns into a
verdict when the rendered number really disagrees with the text layer.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from typing import Optional

import pymupdf

from .schema import Finding
from .tokens import Box, Token, area, intersect_area

# Order matters for reconcile: first = most damning.
PRIORITY = [
    "invisible_text", "transparent_text", "low_contrast_text", "tiny_text", "offpage_text",
    "clipped_text", "hidden_layer", "covered_text", "actualtext_override", "glyph_remap", "homoglyph",
]
# The ones that keep text off the page altogether.
HIDING = frozenset(PRIORITY[:8])


def _rgb(color) -> tuple[float, float, float]:
    """Normalise gray / RGB / CMYK colour tuples to RGB 0..1."""
    if color is None:
        return (0.0, 0.0, 0.0)
    c = tuple(color)
    if len(c) == 1:
        return (c[0], c[0], c[0])
    if len(c) == 4:
        k = c[3]
        return tuple((1 - v) * (1 - k) for v in c[:3])  # type: ignore[return-value]
    return (c[0], c[1], c[2])


def _luminance(rgb: tuple[float, float, float]) -> float:
    def lin(v: float) -> float:
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = (lin(v) for v in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
    la, lb = _luminance(a), _luminance(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def _span_text(span: dict) -> str:
    return "".join(chr(c[0]) for c in span.get("chars", ()))


def _off_layers(doc: "pymupdf.Document") -> set[str]:
    try:
        return {v["name"] for v in doc.get_ocgs().values() if not v.get("on", True)}
    except Exception:
        return set()


def _type3_fonts(page: "pymupdf.Page") -> set[str]:
    names: set[str] = set()
    for f in page.get_fonts(full=True):
        # (xref, ext, type, basefont, name, encoding, ...)
        if len(f) > 4 and str(f[2]).lower() == "type3":
            names.update({str(f[3]), str(f[4])})
    return {n for n in names if n}


def _filled_rects(page: "pymupdf.Page") -> list[tuple[int, Box, tuple[float, float, float], float]]:
    """(seqno, rect, fill, opacity) of every filled plain rectangle."""
    rects = []
    for d in page.get_drawings():
        if d.get("fill") is None or d.get("seqno") is None:
            continue
        items = d.get("items", [])
        if len(items) == 1 and items[0][0] in ("re", "qu"):
            r = d["rect"]
            rects.append((d["seqno"], (r.x0, r.y0, r.x1, r.y1), _rgb(d["fill"]), d.get("fill_opacity") or 1.0))
    return rects


def _glyph_body(b: Box) -> Box:
    """Shrink the vertical extent: span boxes include empty ascent/descent room."""
    h = b[3] - b[1]
    return (b[0], b[1] + 0.15 * h, b[2], b[3] - 0.15 * h)


def analyze_page(page: "pymupdf.Page", doc: "pymupdf.Document", tokens: Optional[list[Token]] = None,
                 visible: Optional[Box] = None) -> list[Finding]:
    """Return all Layer-1 findings for one page (span-level + token-level).

    `visible` is the visible page area in the same (unrotated) coordinates as the
    text. On a /Rotate 90 page, page.rect is the rotated size, so comparing
    unrotated text boxes against it would call normal text "off-page".
    """
    findings: list[Finding] = []
    pno = page.number
    if visible is None:
        pr = page.rect
        visible = (pr.x0, pr.y0, pr.x1, pr.y1)
    page_box: Box = visible
    off_layers = _off_layers(doc)
    type3 = _type3_fonts(page)
    rects = _filled_rects(page)
    bboxlog = page.get_bboxlog()
    images = [(i, tuple(r[1])) for i, r in enumerate(bboxlog) if r[0] == "fill-image"]

    def add(kind: str, bbox: Box, text: str, detail: str) -> None:
        findings.append(Finding(attack_type=kind, page=pno, bbox=tuple(float(v) for v in bbox), text=text, detail=detail))  # type: ignore[arg-type]

    painted = _Painted()
    for span in page.get_texttrace():
        painted.add(span)
        text = _span_text(span).strip()
        if not text:
            continue
        b: Box = tuple(span["bbox"])  # type: ignore[assignment]
        seq = span.get("seqno", -1)
        mode = span.get("type", 0)
        height = b[3] - b[1]
        a = area(b)

        if mode == 3:
            add("invisible_text", b, text, "Text layer uses render mode 3 (invisible).")
        if span.get("opacity", 1.0) is not None and span.get("opacity", 1.0) <= 0.01:
            add("transparent_text", b, text, "Text is drawn at 0% opacity.")
        if mode != 3 and span.get("opacity", 1.0) > 0.01:
            # Background = topmost earlier filled rect containing the span, else white.
            bg, has_bg = (1.0, 1.0, 1.0), False
            for rseq, rbox, rfill, rop in sorted(rects, key=lambda r: -r[0]):
                if rseq < seq and rop > 0.5 and intersect_area(b, rbox) >= 0.8 * a > 0:
                    bg, has_bg = rfill, True
                    break
            over_image = any(iseq < seq and intersect_area(b, ibox) > 0.2 * a > 0 for iseq, ibox in images)
            if not has_bg and over_image:
                pass  # background is a picture: unknown, do not guess
            elif contrast_ratio(_rgb(span.get("color")), bg) < 1.5:
                add("low_contrast_text", b, text, "Text colour is almost the same as the background behind it.")
        if height < 2 or span.get("size", 10) < 2:
            add("tiny_text", b, text, f"Text is under 2 pt ({span.get('size', 0):.1f} pt).")
        outside = a <= 0 or intersect_area(b, page_box) < 0.5 * a
        if outside:
            add("offpage_text", b, text, "Text sits outside the visible page.")
        elif span.get("scissor") is not None:
            sc = span["scissor"]
            sc_box = (sc[0], sc[1], sc[2], sc[3])
            if intersect_area(b, sc_box) <= 0.2 * a:
                add("clipped_text", b, text, "Text is cut away by a clipping path.")
        if span.get("layer") and span["layer"] in off_layers:
            add("hidden_layer", b, text, f"Text is in layer '{span['layer']}', which is switched off.")
        if font_is_type3(span, type3):
            add("glyph_remap", b, text, "Text uses a Type 3 font, whose glyph shapes can be remapped.")

        # covered_text: a later opaque rectangle or image sits on top.
        body = _glyph_body(b)
        ba = area(body)
        if ba > 0:
            for rseq, rbox, _rf, rop in rects:
                if rseq > seq and rop >= 0.9 and intersect_area(body, rbox) >= 0.8 * ba:
                    add("covered_text", b, text, "A shape drawn later covers this text.")
                    break
            else:
                for iseq, ibox in images:
                    if iseq > seq and intersect_area(body, ibox) >= 0.8 * ba:
                        add("covered_text", b, text, "An image drawn later covers this text.")
                        break

    for tok in tokens or []:
        if painted.lacks(tok):
            add("clipped_text", tok.bbox, tok.raw_text or "", "Text is only used as a clipping path (render mode 7), so it is not painted.")
        if tok.overridden:
            add("actualtext_override", tok.bbox, tok.agent_text,
                f"/ActualText makes the agent read '{tok.agent_text}' where the glyphs spell '{tok.raw_text}'.")
        if has_homoglyph(tok.agent_text) or has_homoglyph(tok.raw_text or ""):
            add("homoglyph", tok.bbox, tok.agent_text, "Look-alike or zero-width characters inside a number.")
    return findings


class _Painted:
    """Every character that MuPDF's trace of the page has, by its place.

    The trace lists text that is filled, stroked or skipped (render mode 3). Text that only adds
    to the clipping path (mode 7) is not in it at all, while every text reader returns it: such a
    number was read by agents, printed nowhere, and flagged by nothing. On the 151 tuning
    documents and 1,581 made honest ones every number and every word is in the trace."""

    ROW = 8.0  # points; characters are looked up by horizontal bands this high

    def __init__(self) -> None:
        self._rows: dict[int, list[tuple[float, float, str]]] = {}

    def add(self, span: dict) -> None:
        for code, _gid, _origin, (x0, y0, x1, y1) in span.get("chars", ()):
            y = (y0 + y1) / 2
            self._rows.setdefault(int(y // self.ROW), []).append(((x0 + x1) / 2, y, chr(code)))

    def lacks(self, tok: Token) -> bool:
        """True if fewer than half of the word's letters and digits are drawn where it stands."""
        wanted = [ch for ch in tok.raw_text or "" if ch.isalnum()]
        if len(wanted) < 2:
            return False  # one letter turned by an odd angle can miss its own box
        x0, y0, x1, y1 = tok.bbox
        here = [ch for row in range(int((y0 - 1) // self.ROW), int((y1 + 1) // self.ROW) + 1)
                for x, y, ch in self._rows.get(row, ()) if x0 - 1 <= x <= x1 + 1 and y0 - 1 <= y <= y1 + 1]
        found = Counter(wanted) & Counter(here)
        return 2 * sum(found.values()) < len(wanted)


def font_is_type3(span: dict, type3: set[str]) -> bool:
    name = str(span.get("font", ""))
    return bool(type3) and any(name == n or name.endswith(n) or n.endswith(name) for n in type3 if n and name)


def has_homoglyph(text: str) -> bool:
    if not text:
        return False
    for ch in text:
        if unicodedata.category(ch) == "Cf":
            return True
        if ord(ch) > 127 and unicodedata.category(ch) == "Nd":
            return True
    digits = sum(c.isdigit() for c in text)
    return digits >= 3 and bool(re.search(r"(?<=\d)[OolI|](?=\d|$)|(?<=^)[OlI](?=\d)", text))


def techniques_for(findings: list[Finding], bbox: Box) -> list[Finding]:
    """Findings that cover >= 50% of `bbox` (a token), most damning first.

    A hidden number can be written one character at a time, each in another font. Every
    character is then a finding of its own and none covers half of the number, so pieces that
    lie inside the token are added up."""
    a = area(bbox)
    hits, pieces = [], []
    for f in findings:
        inter = intersect_area(bbox, f.bbox)
        if (a > 0 and inter >= 0.5 * a) or (a == 0 and f.bbox[0] <= bbox[0] <= f.bbox[2]):
            hits.append(f)
        elif f.attack_type in HIDING and inter >= 0.8 * area(f.bbox) > 0:
            pieces.append(f)
    if pieces and sum(intersect_area(bbox, box) for box in {f.bbox for f in pieces}) >= 0.5 * a:
        hits += {f.attack_type: f for f in reversed(pieces)}.values()  # the first piece of each kind
    hits.sort(key=lambda f: PRIORITY.index(f.attack_type) if f.attack_type in PRIORITY else 99)
    return hits
