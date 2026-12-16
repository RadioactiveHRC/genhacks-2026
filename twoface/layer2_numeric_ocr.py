"""Layer 2: read ONLY the financial tokens' pixels with Tesseract.

We never OCR a whole page.  Each token gets a small crop rendered at 400 DPI,
which keeps memory tiny and OCR accurate (psm 7 = "one line of text").
"""

from __future__ import annotations

import io
from dataclasses import dataclass, field
from typing import Optional

import pymupdf
from PIL import Image, ImageOps

from .fields import Candidate, extract_value
from .tokens import Box

DPI = 400
SMALL_DPI = 600       # for text under ~9 pt tall
TINY_H = 5.0          # below this height a token is "microscopic"
INK_FRACTION = 0.015  # dark pixels needed to say "something is printed here"
_WHITELIST = {
    "amount": "0123456789$,.-()",
    "account": "0123456789*",
    "routing": "0123456789*",
    "number": "0123456789*",
    "date": "0123456789/-",
}


@dataclass
class OcrResult:
    text: str = ""
    value: Optional[str] = None     # first well-shaped value of the token's kind
    conf: float = 0.0
    ink: bool = False               # was anything printed in the crop?
    source: str = "crop"            # "crop" | "label" | "none"
    png: Optional[bytes] = None     # the crop, for the Layer-3 tiebreaker
    error: bool = False


def _clip_box(box: Box, page_rect: pymupdf.Rect) -> Optional[pymupdf.Rect]:
    r = pymupdf.Rect(*box) & page_rect
    return None if r.is_empty or r.width < 1 or r.height < 1 else r


def _prepare(page: "pymupdf.Page", clip: pymupdf.Rect, dpi: int = DPI) -> tuple[Image.Image, bool]:
    pix = page.get_pixmap(dpi=dpi, clip=clip, colorspace=pymupdf.csGRAY, alpha=False)
    img = Image.frombytes("L", (pix.width, pix.height), pix.samples)
    # Light text on a dark band: invert so Tesseract sees dark-on-light.
    histogram = img.histogram()
    total = sum(histogram) or 1
    mean = sum(i * c for i, c in enumerate(histogram)) / total
    if mean < 110:
        img = ImageOps.invert(img)
    dark = sum(histogram[:128]) if mean >= 110 else sum(histogram[128:])
    ink = dark / total >= INK_FRACTION
    img = ImageOps.expand(img, border=20, fill=255)
    return img, ink


# psm 7 = "one text line" is right for almost every crop. Some short tokens
# (e.g. a masked account "****6097") make Tesseract's line finder give up and
# return nothing, while psm 8 ("one word") / 13 ("raw line") read them fine. We
# only fall back when psm 7 returned nothing, so normal crops cost one call.
_PSM_ORDER = (7, 8, 13)


def _tesseract(img: Image.Image, kind: str, fallbacks: bool = True) -> tuple[str, float]:
    import pytesseract
    from pytesseract import Output

    whitelist = _WHITELIST.get(kind, _WHITELIST["number"])
    for psm in (_PSM_ORDER if fallbacks else _PSM_ORDER[:1]):
        cfg = f"--psm {psm} -c tessedit_char_whitelist={whitelist}"
        data = pytesseract.image_to_data(img, config=cfg, output_type=Output.DICT)
        words, confs = [], []
        for t, c in zip(data["text"], data["conf"]):
            if t.strip():
                words.append(t.strip())
                try:
                    confs.append(float(c))
                except ValueError:
                    pass
        if words:
            return "".join(words), (sum(confs) / len(confs) if confs else 0.0)
    return "", 0.0


def _png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _ocr_box(page: "pymupdf.Page", box: Box, kind: str, dpi: int = DPI) -> OcrResult:
    clip = _clip_box(box, page.rect)
    if clip is None:
        return OcrResult(source="none")
    img, ink = _prepare(page, clip, dpi)
    # A blank crop (no ink) can't hide a value, so don't spend fallback calls on it.
    text, conf = _tesseract(img, kind, fallbacks=ink)
    return OcrResult(text=text, value=extract_value(kind, text), conf=conf, ink=ink, png=_png(img))


def _crop_boxes(cand: Candidate) -> list[Box]:
    """Where to look. Tiny tokens get a normal-sized line band (see below)."""
    x0, y0, x1, y1 = cand.token.bbox
    if y1 - y0 >= TINY_H:
        # Small print is packed tight: a narrower pad keeps neighbours' letters out.
        px = 4 if (y1 - y0) >= 9 else 1.5
        return [(x0 - px, y0 - 3, x1 + px, y1 + 3)]
    # A 0.6-pt fake number sits ON TOP of the visible value, so compare against
    # what a 10-pt version of the string would cover.  We don't know whether the
    # visible value is left-aligned, right-aligned or centred, so try all three.
    cy = (y0 + y1) / 2
    width = max(x1 - x0, 0.6 * 10 * len(cand.token.agent_text))
    cx = (x0 + x1) / 2
    return [
        (x0 - 4, cy - 8, x0 + width + 4, cy + 8),
        (x1 - width - 4, cy - 8, x1 + 4, cy + 8),
        (cx - width / 2 - 4, cy - 8, cx + width / 2 + 4, cy + 8),
    ]


def _label_region(cand: Candidate) -> Optional[Box]:
    """Right of the label, on the label's own line (for off-page / empty tokens)."""
    if cand.label_bbox is None:
        return None
    x0, y0, x1, y1 = cand.label_bbox
    cy, h = (y0 + y1) / 2, (y1 - y0) * 1.6
    return (x1 + 2, cy - h / 2, x1 + 262, cy + h / 2)


def read_candidate(page: "pymupdf.Page", cand: Candidate) -> OcrResult:
    """OCR what a human sees where `cand` sits (with label-anchored recovery)."""
    try:
        # Small print (footnotes) needs more pixels per glyph for Tesseract.
        h = cand.token.bbox[3] - cand.token.bbox[1]
        dpi = DPI if h >= 9 else SMALL_DPI
        results = [_ocr_box(page, box, cand.kind, dpi) for box in _crop_boxes(cand)]
        with_value = [r for r in results if r.value]
        if with_value:
            return max(with_value, key=lambda r: r.conf)
        # Nothing readable at the token's own spot: remember if ink was there.
        best = OcrResult(source="none", ink=any(r.ink for r in results))
        region = _label_region(cand)
        if region is not None:
            rec = _ocr_box(page, region, cand.kind)
            if rec.value:
                rec.source = "label"
                return rec
        return best
    except Exception:
        # Tesseract missing or crashed: say "unknown", never "nothing visible".
        return OcrResult(source="none", ink=True, error=True)
