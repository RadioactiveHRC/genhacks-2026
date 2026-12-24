"""Where on the page to look for a number: the crops that Layer 2 and the label check draw.

Everything here is geometry, in the coordinates of the page as it is displayed.
"""

from __future__ import annotations

import re
from typing import Optional

import pymupdf

from .fields import Candidate, _same_line as same_line
from .printed import letters
from .tokens import RAW_FLAGS, Box, Token, area, intersect_area

DPI = 400
SMALL_DPI = 600       # for text under ~9 pt tall
TINY_H = 5.0          # below this height a token is "microscopic"


def disp(page: "pymupdf.Page", box: Box) -> Box:
    """Map a text box to the DISPLAYED page.

    Text coordinates are for the unrotated page, but rendering (and a human) see
    the displayed page. On a /Rotate 90 page (common for landscape tables) the two
    differ, so every crop is planned and padded in displayed coordinates.
    """
    if not page.rotation:
        return box
    r = (pymupdf.Rect(*box) * page.rotation_matrix).normalize()
    return (r.x0, r.y0, r.x1, r.y1)


def display_clip(page: "pymupdf.Page", box: Box) -> Optional[pymupdf.Rect]:
    r = pymupdf.Rect(*box) & page.rect  # `box` is already in displayed coordinates
    return None if r.is_empty or r.width < 1 or r.height < 1 else r


def is_vertical(box: Box, text: str) -> bool:
    """Text running up/down the page (margin notes, rotated table headers)."""
    w, h = box[2] - box[0], box[3] - box[1]
    return len(text) >= 3 and h > 1.8 * w


def pad(box: Box) -> Box:
    """Pad in proportion to the text size: fixed padding grabs neighbouring lines
    in 6-pt footnotes, and is too tight for big headings."""
    x0, y0, x1, y1 = box
    h = y1 - y0
    px, py = max(1.5, 0.35 * h), max(0.8, 0.2 * h)
    return (x0 - px, y0 - py, x1 + px, y1 + py)


def widen(box: Box, extra: float) -> Box:
    return (box[0] - extra, box[1], box[2] + extra, box[3])


def crop_boxes(cand: Candidate, page: "pymupdf.Page") -> list[Box]:
    """Where to look, in displayed coordinates. Tiny tokens get a normal-sized
    line band (see below)."""
    x0, y0, x1, y1 = disp(page, cand.token.bbox)
    if min(y1 - y0, x1 - x0) >= TINY_H or (y1 - y0 >= TINY_H and len(cand.token.agent_text) < 3):
        if is_vertical((x0, y0, x1, y1), cand.token.agent_text):
            w = x1 - x0  # pad across the line by the line's own thickness
            return [(x0 - max(0.8, 0.2 * w), y0 - max(1.5, 0.35 * w), x1 + max(0.8, 0.2 * w), y1 + max(1.5, 0.35 * w))]
        return [pad((x0, y0, x1, y1))]
    # A 0.6-pt fake number sits ON TOP of the visible value, so compare against
    # what a 10-pt version of the string would cover. We don't know whether the
    # visible value is left-aligned, right-aligned or centred, so try all three.
    cy = (y0 + y1) / 2
    width = max(x1 - x0, 0.6 * 10 * len(cand.token.agent_text))
    cx = (x0 + x1) / 2
    return [
        (x0 - 4, cy - 8, x0 + width + 4, cy + 8),
        (x1 - width - 4, cy - 8, x1 + 4, cy + 8),
        (cx - width / 2 - 4, cy - 8, cx + width / 2 + 4, cy + 8),
    ]


def label_region(cand: Candidate, page: "pymupdf.Page") -> Optional[Box]:
    """Right of the label, on the label's own line (for off-page / empty tokens)."""
    if cand.label_bbox is None:
        return None
    x0, y0, x1, y1 = disp(page, cand.label_bbox)
    if is_vertical((x0, y0, x1, y1), "abc"):
        return None  # a rotated label: "to the right" is not well defined
    cy, h = (y0 + y1) / 2, (y1 - y0) * 1.6
    return (x1 + 2, cy - h / 2, x1 + 262, cy + h / 2)


def digits_after_mask(cand: Candidate, page: "pymupdf.Page") -> Optional[Box]:
    """The part of a masked number ("****-****-6097") that can be read. Tesseract makes letters and
    digits of the asterisks and dots in front of it, and then gets the digits wrong too. Only for masks
    of several groups or with more than four digits; a short "****8780" is read with its mask."""
    grouped = len(re.findall(r"[*xX•]+", cand.token.agent_text)) > 1
    if not (cand.masked and (grouped or cand.masked > 4)) or is_vertical(disp(page, cand.token.bbox), cand.token.agent_text):
        return None
    x0, y0, x1, y1 = cand.token.bbox
    words = page.get_text("rawdict", clip=(x0 - 1, y0 - 1, x1 + 1, y1 + 1), flags=RAW_FLAGS)
    boxes = [c["bbox"] for block in words["blocks"] for line in block.get("lines", ())
             for span in line["spans"] for c in span["chars"] if c["c"].isdigit()]
    digits = sorted(b for b in boxes if x0 <= (b[0] + b[2]) / 2 <= x1 and y0 <= (b[1] + b[3]) / 2 <= y1)[-cand.masked:]
    if len(digits) < cand.masked:
        return None
    a0, b0, a1, b1 = disp(page, (digits[0][0], y0, digits[-1][2], y1))
    _, top, right, bottom = pad((a0, b0, a1, b1))
    return (a0 - 0.05 * (b1 - b0), top, right, bottom)


def page_scan(page: "pymupdf.Page", visible: Box) -> list[Box]:
    """The pictures that make up a scanned page, if this is one: together they cover half of the
    page or more. A scan can be one photo, a stack of strips, or a black and white mask."""
    boxes = [tuple(r) for kind, r in page.get_bboxlog() if kind in ("fill-image", "fill-imgmask")]
    return boxes if sum(intersect_area(b, visible) for b in boxes) >= 0.5 * area(visible) else []  # type: ignore[arg-type]


def on_scan(bbox: Box, scan: list[Box]) -> bool:
    return bool(scan) and sum(intersect_area(bbox, b) for b in scan) >= 0.8 * max(area(bbox), 1e-6)


def own_place(cand: Candidate, page: "pymupdf.Page") -> Optional[Box]:
    """Where the number itself stands, if that is on the displayed page. Text off the page, or
    with no width, has no place of its own."""
    box = disp(page, cand.token.bbox)
    clip = display_clip(page, box)
    return box if clip is not None and clip.width >= 0.5 * (box[2] - box[0]) else None


def line_height(cand: Candidate) -> float:
    """Text size = the short side of the box (works for rotated text too)."""
    x0, y0, x1, y1 = cand.token.bbox
    w, h = x1 - x0, y1 - y0
    return min(w, h) if len(cand.token.agent_text) >= 3 else h


def dpi_for(cand: Candidate) -> int:
    return DPI if line_height(cand) >= 9 else SMALL_DPI  # small print needs more pixels per glyph


def rotations(page: "pymupdf.Page", cand: Candidate) -> tuple[int, ...]:
    """Vertical text is OCR'd after turning the crop both ways."""
    return (90, 270) if is_vertical(disp(page, cand.token.bbox), cand.token.agent_text) else (0,)


def is_own_label(cand: Candidate, tokens: list[Token]) -> bool:
    """Is this the label an agent reads in front of the value?

    A value with no place on the page gets the nearest earlier "Something:" of the text. With
    "Credit limit: $9,300.00  Total Due" and then an off-page $9,300.00, that is "Credit limit",
    whose printed number would confirm it, while the agent reads "Total Due $9,300.00"."""
    if cand.label_bbox is None or same_line(cand.label_bbox, cand.token.bbox):
        return True
    before = tokens[: cand.token.index]
    at = max((i for i, t in enumerate(before) if t.bbox == cand.label_bbox), default=-1)
    between = [w for w in (letters(t.agent_text) for t in before[at + 1:]) if any(ch.isalpha() for ch in w)]
    own = [w for w in map(letters, cand.label.split()) if w]
    # A page that was cropped can repeat the line it still shows: "Total Due" twice, one number.
    return at < 0 or not between or between[-len(own):] == own
