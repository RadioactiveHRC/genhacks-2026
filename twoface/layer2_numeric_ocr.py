"""Layer 2: read ONLY the financial tokens' pixels with Tesseract.

We never OCR a whole page. Each token gets a small crop rendered at 400-600 DPI,
which keeps memory tiny and OCR accurate (psm 7 = "one line of text").

Two jobs:
1. `read_candidate`: what does a human see where the agent's number sits?
2. `reread`: before we call a number a liar, try harder to read the agent's
   value (other DPI, binarized, wider crop). Real attacks never "re-read" as the
   fake value; OCR noise on honest documents usually does. This one rule removes
   most false alarms on real-world tables and scans.
"""

from __future__ import annotations

import io
import os
import sys
import tempfile
from dataclasses import dataclass, field
from typing import Optional

import pymupdf
from PIL import Image, ImageDraw, ImageOps

from .errors import SettingError
from .fields import Candidate, extract_value, normalize, values_in, well_formed
from .render import MAX_CROP_PIXELS, render_capped
from .tokens import Box

DPI = 400
SMALL_DPI = 600       # for text under ~9 pt tall
TINY_H = 5.0          # below this height a token is "microscopic"
INK_FRACTION = 0.015  # dark pixels needed to say "something is printed here"

# What one document may spend on OCR. A document chooses how many numbers it has and how
# they are drawn, so without a limit a 2 KB upload can keep Tesseract busy for a minute: a
# number under 5 pt tall that cannot be confirmed costs 18 runs or more (3 when it reads
# correctly), and one PDF is checked at a time. The limits count work, not seconds, so a
# verdict never depends on how fast or busy the machine is.
# Both are about twice what the busiest of the 151 tuning documents needs (293 runs for a
# page of 279 numbers; 11.4 million pixels for a dense 7 pt table). The hold-out set played
# no part in choosing them.
MAX_OCR_RUNS = 600            # Tesseract runs per document
MAX_OCR_PIXELS = 25_000_000   # pixels handed to Tesseract per document
TESSERACT_TIMEOUT = 20        # seconds for one run. A backstop only: a normal run takes about 0.05 s.
                              # A run that reaches it ends OCR for the document, like a spent budget.
NOT_CHECKED = "Not compared with the page: TwoFace had already done as much checking as it does for one document."
# Tesseract was missing or crashed on this number, on the first look or part-way through the
# second. The comparison was not finished, so the field is REVIEW, never a mismatch.
OCR_FAILED = "OCR failed while reading this number, so the comparison with the page was not finished."
# OCR is switched off (TWOFACE_LAYERS). It starts like NOT_CHECKED on purpose: the web app
# prints "not compared" for a field whose evidence starts with these words.
OCR_OFF = "Not compared with the page: OCR is switched off."
RULE_MEAN = 80        # a pixel column/row this dark on average is a table rule, not a digit
_WHITELIST = {
    "amount": "0123456789$,.-()",
    "account": "0123456789*",
    "routing": "0123456789*",
    "number": "0123456789*",
    "date": "0123456789/-",
}



def _keep_tesseract_temp_files_findable() -> None:
    """Make sure Tesseract can open the temp image pytesseract writes for it, on macOS too.

    Leptonica (Tesseract's image library) rewrites any path that starts with /tmp/ to the
    per-user temp folder on Apple platforms. Python falls back to /tmp when TMPDIR is unset,
    which is how MCP clients start servers (the official SDK passes only HOME, LOGNAME, PATH,
    SHELL, TERM and USER). Tesseract then looked in the wrong folder and every crop came back
    unreadable. /private/tmp is the same folder under a name Leptonica leaves alone.
    """
    global _our_temp_folder
    if sys.platform != "darwin":
        return
    if _our_temp_folder is not None and tempfile.tempdir == _our_temp_folder:
        tempfile.tempdir = None  # our own earlier choice, not the program's: decide again
    _our_temp_folder = None
    unset = tempfile.tempdir is None
    tmp = tempfile.gettempdir()
    if tmp == "/tmp" or tmp.startswith("/tmp/"):  # the only paths Leptonica rewrites
        tempfile.tempdir = _our_temp_folder = os.path.realpath(tmp)
    elif unset:
        # gettempdir() remembers its answer. Nothing needed changing, so forget it again: a
        # program that sets TMPDIR after importing twoface is still obeyed.
        tempfile.tempdir = None


# Called when twoface is imported and again before each document's OCR (engine.verify_pdf):
# TMPDIR can change in between, and a later "/tmp" would otherwise leave every crop unreadable.
_our_temp_folder: Optional[str] = None  # the folder chosen here, to tell it from the program's own choice
_keep_tesseract_temp_files_findable()


@dataclass
class OcrResult:
    text: str = ""
    value: Optional[str] = None     # first well-shaped value of the token's kind
    conf: float = 0.0
    ink: bool = False               # was anything printed in the crop?
    source: str = "crop"            # "crop" | "label" | "reread" | "none"
    png: Optional[bytes] = None     # the crop, for the Layer-3 tiebreaker
    error: bool = False
    skipped: bool = False           # not read, or not read to the end: the document's OCR budget was spent
    all_values: list[str] = field(default_factory=list)  # every value seen in the crop
    alt_values: list[str] = field(default_factory=list)  # values seen by re-reads (for agreement)
    whole: Optional[str] = None     # the whole number, when `value` is a cut-off piece of it (whole_number)


class OcrBudgetSpent(Exception):
    """This document has used all the OCR it may use."""


class OcrBudget:
    """What one document may still spend on OCR: Tesseract runs, and pixels handed to them.

    One budget per call of `verify_pdf`, passed down to every Tesseract run. (Not a module
    variable: the MCP server checks documents on several threads.) Once a run is refused,
    every later one is refused too, so a document is checked up to a point and not in patches.
    """

    def __init__(self, runs: Optional[int] = None, pixels: Optional[int] = None) -> None:
        self.runs = MAX_OCR_RUNS if runs is None else runs
        self.pixels = MAX_OCR_PIXELS if pixels is None else pixels
        self.spent = False

    def take(self, pixels: int) -> None:
        """Pay for one Tesseract run on a picture of `pixels` pixels, or raise OcrBudgetSpent."""
        if self.spent or self.runs < 1 or self.pixels < pixels:
            self.spent = True
            raise OcrBudgetSpent
        self.runs -= 1
        self.pixels -= pixels


def not_checked() -> OcrResult:
    """The reading of a field that the budget did not reach. `ink=True`: we do not know that
    nothing is printed there."""
    return OcrResult(source="none", ink=True, skipped=True)


# --- geometry -------------------------------------------------------------------

def _disp(page: "pymupdf.Page", box: Box) -> Box:
    """Map a text box to the DISPLAYED page.

    Text coordinates are for the unrotated page, but rendering (and a human) see
    the displayed page. On a /Rotate 90 page (common for landscape tables) the two
    differ, so every crop is planned and padded in displayed coordinates.
    """
    if not page.rotation:
        return box
    r = (pymupdf.Rect(*box) * page.rotation_matrix).normalize()
    return (r.x0, r.y0, r.x1, r.y1)


def _display_clip(page: "pymupdf.Page", box: Box) -> Optional[pymupdf.Rect]:
    r = pymupdf.Rect(*box) & page.rect  # `box` is already in displayed coordinates
    return None if r.is_empty or r.width < 1 or r.height < 1 else r


def _is_vertical(box: Box, text: str) -> bool:
    """Text running up/down the page (margin notes, rotated table headers)."""
    w, h = box[2] - box[0], box[3] - box[1]
    return len(text) >= 3 and h > 1.8 * w


def _pad(box: Box) -> Box:
    """Pad in proportion to the text size: fixed padding grabs neighbouring lines
    in 6-pt footnotes, and is too tight for big headings."""
    x0, y0, x1, y1 = box
    h = y1 - y0
    px, py = max(1.5, 0.35 * h), max(0.8, 0.2 * h)
    return (x0 - px, y0 - py, x1 + px, y1 + py)


def _widen(box: Box, extra: float) -> Box:
    return (box[0] - extra, box[1], box[2] + extra, box[3])


# --- image prep -----------------------------------------------------------------

def _remove_rules(img: Image.Image) -> Image.Image:
    """Erase table borders and underlines (full-height columns / full-width rows of ink).

    Tesseract reads a cell border next to a number as an extra '1', which turned
    honest table values into false alarms. Digit strokes never span the whole
    crop, so they survive.
    """
    w, h = img.size
    if w < 8 or h < 8:
        return img
    cols = list(img.resize((w, 1), Image.BOX).getdata())
    rows = list(img.resize((1, h), Image.BOX).getdata())
    dark_cols = [x for x, v in enumerate(cols) if v < RULE_MEAN]
    dark_rows = [y for y, v in enumerate(rows) if v < RULE_MEAN]
    if not dark_cols and not dark_rows:
        return img
    img = img.copy()
    draw = ImageDraw.Draw(img)
    for x in dark_cols:
        draw.line([(x, 0), (x, h - 1)], fill=255)
    for y in dark_rows:
        draw.line([(0, y), (w - 1, y)], fill=255)
    return img


def _prepare(page: "pymupdf.Page", clip: pymupdf.Rect, dpi: int = DPI, binarize: bool = False,
             rotate: int = 0) -> tuple[Image.Image, bool]:
    # Giant display type gets fewer pixels so one crop can't blow the 512 MB budget.
    pix, _ = render_capped(page, dpi, MAX_CROP_PIXELS, clip=clip, gray=True)
    img = Image.frombytes("L", (pix.width, pix.height), pix.samples)
    if rotate:
        img = img.rotate(rotate, expand=True, fillcolor=255)  # make vertical text horizontal
    # Light text on a dark band: invert so Tesseract sees dark-on-light.
    histogram = img.histogram()
    total = sum(histogram) or 1
    mean = sum(i * c for i, c in enumerate(histogram)) / total
    if mean < 110:
        img = ImageOps.invert(img)
    dark = sum(histogram[:128]) if mean >= 110 else sum(histogram[128:])
    ink = dark / total >= INK_FRACTION
    img = _remove_rules(img)
    if binarize:
        img = img.point(lambda v: 0 if v < 160 else 255)
    img = ImageOps.expand(img, border=20, fill=255)
    return img, ink


# --- Tesseract --------------------------------------------------------------------

# psm 7 = "one text line" is right for almost every crop. Some short tokens
# (e.g. a masked account "****6097") make Tesseract's line finder give up and
# return nothing, while psm 8 ("one word") / 13 ("raw line") read them fine. We
# only fall back when psm 7 returned nothing, so normal crops cost one call.
_PSM_ORDER = (7, 8, 13)


def _timed_out(exc: RuntimeError) -> bool:
    """pytesseract stops a run that passes its time limit and raises a plain RuntimeError.
    (Its other errors are TesseractError, a subclass: those mean Tesseract itself failed.)"""
    return type(exc) is RuntimeError and "timeout" in str(exc).lower()


_tesseract_answers = False  # set once the program has answered; it is not asked again


def require_tesseract() -> None:
    """Raise SettingError unless the `tesseract` program can be run.

    Without it every number came back REVIEW, one failed run at a time, while the report
    and the health check still listed layer 2. Asked once: after the first yes this costs nothing.
    """
    global _tesseract_answers
    if _tesseract_answers:
        return
    import pytesseract

    try:
        pytesseract.get_tesseract_version()
    except (Exception, SystemExit) as exc:  # not found, or a program that does not answer as Tesseract does
        raise SettingError("Layer 2 (OCR) is switched on, but the tesseract program cannot be run. "
                           "Install Tesseract, or set TWOFACE_LAYERS=1 to run without OCR.") from exc
    _tesseract_answers = True


def _tesseract(img: Image.Image, kind: str, fallbacks: bool = True, psm: Optional[int] = None,
               budget: Optional[OcrBudget] = None) -> tuple[str, float, list[str]]:
    """Return (joined text, mean confidence, the separate words). Every run is paid for from
    `budget` first. OcrBudgetSpent means this run was not started, or was stopped at its
    time limit; either way OCR is over for the document."""
    import pytesseract
    from pytesseract import Output

    whitelist = _WHITELIST.get(kind, _WHITELIST["number"])
    order = (psm,) if psm else (_PSM_ORDER if fallbacks else _PSM_ORDER[:1])
    for mode in order:
        cfg = f"--psm {mode} -c tessedit_char_whitelist={whitelist}"
        if budget is not None:
            budget.take(img.width * img.height)
        try:
            data = pytesseract.image_to_data(img, config=cfg, output_type=Output.DICT, timeout=TESSERACT_TIMEOUT)
        except RuntimeError as exc:
            if not _timed_out(exc):
                raise
            # One picture took as long as hundreds of normal ones. Whatever is in it, this
            # document costs more than a document may: stop here, as when the budget is spent.
            if budget is not None:
                budget.spent = True
            raise OcrBudgetSpent from exc
        words, confs = [], []
        for t, c in zip(data["text"], data["conf"]):
            if t.strip():
                words.append(t.strip())
                try:
                    confs.append(float(c))
                except ValueError:
                    pass
        if words:
            return "".join(words), (sum(confs) / len(confs) if confs else 0.0), words
    return "", 0.0, []


def _png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _ocr_box(page: "pymupdf.Page", box: Box, kind: str, dpi: int = DPI, psm: Optional[int] = None,
             binarize: bool = False, rotate: int = 0, budget: Optional[OcrBudget] = None) -> OcrResult:
    clip = _display_clip(page, box)
    if clip is None:
        return OcrResult(source="none")
    img, ink = _prepare(page, clip, dpi, binarize, rotate)
    # A blank crop (no ink) can't hide a value, so don't spend fallback calls on it.
    text, conf, words = _tesseract(img, kind, fallbacks=ink, psm=psm, budget=budget)
    values = values_in(kind, text, words)
    return OcrResult(text=text, value=extract_value(kind, text), conf=conf, ink=ink, png=_png(img),
                     all_values=values)


# --- where to look ------------------------------------------------------------------

def _crop_boxes(cand: Candidate, page: "pymupdf.Page") -> list[Box]:
    """Where to look, in displayed coordinates. Tiny tokens get a normal-sized
    line band (see below)."""
    x0, y0, x1, y1 = _disp(page, cand.token.bbox)
    if min(y1 - y0, x1 - x0) >= TINY_H or (y1 - y0 >= TINY_H and len(cand.token.agent_text) < 3):
        if _is_vertical((x0, y0, x1, y1), cand.token.agent_text):
            w = x1 - x0  # pad across the line by the line's own thickness
            return [(x0 - max(0.8, 0.2 * w), y0 - max(1.5, 0.35 * w), x1 + max(0.8, 0.2 * w), y1 + max(1.5, 0.35 * w))]
        return [_pad((x0, y0, x1, y1))]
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


def _label_region(cand: Candidate, page: "pymupdf.Page") -> Optional[Box]:
    """Right of the label, on the label's own line (for off-page / empty tokens)."""
    if cand.label_bbox is None:
        return None
    x0, y0, x1, y1 = _disp(page, cand.label_bbox)
    if _is_vertical((x0, y0, x1, y1), "abc"):
        return None  # a rotated label: "to the right" is not well defined
    cy, h = (y0 + y1) / 2, (y1 - y0) * 1.6
    return (x1 + 2, cy - h / 2, x1 + 262, cy + h / 2)


def _line_height(cand: Candidate) -> float:
    """Text size = the short side of the box (works for rotated text too)."""
    x0, y0, x1, y1 = cand.token.bbox
    w, h = x1 - x0, y1 - y0
    return min(w, h) if len(cand.token.agent_text) >= 3 else h


def _dpi_for(cand: Candidate) -> int:
    return DPI if _line_height(cand) >= 9 else SMALL_DPI  # small print needs more pixels per glyph


def _rotations(page: "pymupdf.Page", cand: Candidate) -> tuple[int, ...]:
    """Vertical text is OCR'd after turning the crop both ways."""
    return (90, 270) if _is_vertical(_disp(page, cand.token.bbox), cand.token.agent_text) else (0,)


# --- public ---------------------------------------------------------------------------

def read_candidate(page: "pymupdf.Page", cand: Candidate, budget: Optional[OcrBudget] = None) -> OcrResult:
    """OCR what a human sees where `cand` sits (with label-anchored recovery). If `budget`
    runs out before the reading is done, the result says `skipped`."""
    try:
        dpi = _dpi_for(cand)
        results = [_ocr_box(page, box, cand.kind, dpi, rotate=rot, budget=budget)
                   for box in _crop_boxes(cand, page) for rot in _rotations(page, cand)]
        with_value = [r for r in results if r.value]
        if with_value:
            return max(with_value, key=lambda r: r.conf)
        # Nothing readable at the token's own spot: remember if ink was there.
        best = OcrResult(source="none", ink=any(r.ink for r in results))
        region = _label_region(cand, page)
        if region is not None:
            rec = _ocr_box(page, region, cand.kind, budget=budget)
            if rec.value:
                rec.source = "label"
                return rec
        return best
    except OcrBudgetSpent:
        return not_checked()
    except Exception:
        # Tesseract missing or crashed: say "unknown", never "nothing visible".
        return OcrResult(source="none", ink=True, error=True)


def whole_number(kind: str, piece: Optional[str], alts: list[str]) -> Optional[str]:
    """The number that `piece` is a cut-off part of, if the second look read one.

    The crop for a microscopic token is a guess at where the printed number sits, and it can
    cut that number short: "$3,61" of "$3,617.99", read with high confidence. The second look
    uses wider and sharper crops. A well-shaped reading that it made at least twice, and that
    begins or ends with every digit of `piece`, is the whole number. The longest such one wins.
    """
    def digits(v: str) -> str:
        return "".join(ch for ch in v if ch.isdigit())

    d = digits(piece or "")
    if not d:
        return None
    seen: dict[str, list[str]] = {}
    for v in alts:
        dv = digits(v)
        if len(dv) > len(d) and (dv.startswith(d) or dv.endswith(d)) and well_formed(kind, v):
            seen.setdefault(normalize(kind, v), []).append(v)
    twice = [vs for vs in seen.values() if len(vs) >= 2]
    return max(twice, key=lambda vs: (len(digits(vs[0])), len(vs)))[0] if twice else None


def reread(page: "pymupdf.Page", cand: Candidate, first: OcrResult, budget: Optional[OcrBudget] = None) -> OcrResult:
    """Called only when the first reading disagrees with the agent.

    Tries a few honest alternative readings. If ANY of them shows the agent's
    value, the pixels support the text layer and we return that reading
    (source="reread"). Otherwise we return `first`, with every alternative value
    recorded in `alt_values` so reconcile can check the disagreement is stable.

    If `budget` runs out part-way, the result says `skipped`: a second look that was cut
    short has confirmed nothing, so the field is "not checked", never "a mismatch".
    """
    agent_norm = cand.agent_norm
    for v in first.all_values:
        if normalize(cand.kind, v, cand.masked) == agent_norm:
            first.value, first.source = v, "reread"
            return first
    if first.source == "label" or first.error:
        return first  # label recovery / broken OCR: nothing better to try at the token's spot
    h = _line_height(cand)
    rots = _rotations(page, cand)
    alts: list[str] = []
    try:
        for box in _crop_boxes(cand, page):
            vertical = rots != (0,)
            # The text layer may be offset from the ink: also look a little further
            # along the line (sideways for normal text, up/down for vertical text).
            extra = 0.6 * max(h, 6.0)
            wide = (box[0], box[1] - extra, box[2], box[3] + extra) if vertical else _widen(box, extra)
            for b, dpi, psm, binarize in (
                (box, SMALL_DPI, 7, False),
                (box, DPI, 7, True),
                (box, DPI, 8, False),
                (wide, DPI, 7, False),
                (wide, SMALL_DPI, 7, True),
            ):
                for rot in rots:
                    res = _ocr_box(page, b, cand.kind, dpi, psm=psm, binarize=binarize, rotate=rot, budget=budget)
                    for v in res.all_values:
                        if normalize(cand.kind, v, cand.masked) == agent_norm:
                            res.value, res.source = v, "reread"
                            return res
                    alts.extend(res.all_values)
    except OcrBudgetSpent:
        return not_checked()
    except Exception:
        # Tesseract crashed part-way through the second look, the one that clears an honest
        # number of a first misreading. Say so: reconcile then makes the field REVIEW, with the
        # first reading as an unconfirmed one, and the engine counts the failure. Without the
        # flag a number under a minor label went through as PASS, and a first misreading of
        # an honest scan stood as a mismatch.
        first.error = True
    first.alt_values = alts
    if not first.error and not cand.masked:
        first.whole = whole_number(cand.kind, first.value, alts)
    return first
