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
import threading
from dataclasses import dataclass, field
from typing import Callable, Optional

import pymupdf
from PIL import Image, ImageOps

from .crops import (DPI, SMALL_DPI, crop_boxes, display_clip, dpi_for, label_region, line_height, rotations, widen)
from .errors import SettingError
from .fields import Candidate, classify, extract_value, normalize, values_in
from .printed import BORDER, Word, count_glyphs, cut, ends_with, pieces, remove_rules, which_piece
from .render import MAX_CROP_PIXELS, render_capped
from .tokens import Box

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
_WHITELIST = {
    "amount": "0123456789$,.-()",
    "account": "0123456789*",
    "routing": "0123456789*",
    "number": "0123456789*",
    "date": "0123456789/-",
    "text": "",  # any character: for words, not numbers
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

    def rewritten(folder: str) -> bool:  # the only paths Leptonica rewrites
        return folder == "/tmp" or folder.startswith("/tmp/")

    with _temp_folder_lock:
        current = tempfile.tempdir
        try:
            if current is not None:
                folder = os.fsdecode(current)  # a program may store bytes or a Path there
                if folder != _our_temp_folder:
                    # The program's own choice. Fix it if Leptonica would rewrite it, and never
                    # treat it as ours afterwards, even if we once chose the same folder.
                    if rewritten(folder):
                        tempfile.tempdir = os.path.realpath(folder)
                    _our_temp_folder = None
                    return
            # Unset, or our own earlier choice: where would Python put temp files now? Worked
            # out without touching tempfile.tempdir, which other threads are reading.
            default = tempfile._get_default_tempdir()
        except (OSError, TypeError, ValueError):
            return  # no usable temp folder, or a value nobody can read: OCR reports it field by field
        wanted = os.path.realpath(default) if rewritten(default) else default
        if current is None and wanted == default:
            return  # nothing to fix: leave it undecided, so a TMPDIR set later is still obeyed
        # tempfile.tempdir only ever goes from one usable folder to another, in one assignment:
        # to the fixed path, or, when TMPDIR has changed since our choice, to the new folder.
        if current != wanted:
            tempfile.tempdir = wanted
        _our_temp_folder = wanted


# Called when twoface is imported and again before each document's OCR (engine.verify_pdf):
# TMPDIR can change in between, and a later "/tmp" would otherwise leave every crop unreadable.
_our_temp_folder: Optional[str] = None  # the folder chosen here, to tell it from the program's own choice
_temp_folder_lock = threading.Lock()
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
    # When several separate things are printed in the crop: the values in each and its confidence, left to right.
    pieces: list[tuple[list[str], float]] = field(default_factory=list)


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


# --- image prep -----------------------------------------------------------------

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
    img = remove_rules(img)
    if binarize:
        img = img.point(lambda v: 0 if v < 160 else 255)
    img = ImageOps.expand(img, border=BORDER, fill=255)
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
               budget: Optional[OcrBudget] = None) -> tuple[str, float, list[Word]]:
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
        for i, (t, c) in enumerate(zip(data["text"], data["conf"])):
            if t.strip():
                x0, w = (data["left"][i], data["width"][i]) if "left" in data else (-1, 0)
                words.append(Word(t.strip(), x0, x0 + w))
                try:
                    confs.append(float(c))
                except ValueError:
                    pass
        if words:
            return "".join(w.text for w in words), (sum(confs) / len(confs) if confs else 0.0), words
    return "", 0.0, []


def _png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _ocr_box(page: "pymupdf.Page", box: Box, kind: str, dpi: int = DPI, psm: Optional[int] = None,
             binarize: bool = False, rotate: int = 0, budget: Optional[OcrBudget] = None,
             agrees: Optional[Callable[[str], bool]] = None, apart: bool = False) -> OcrResult:
    """Read one crop. `agrees` tells whether a value is the text layer's: if so, it must be one
    number on the page and not two neighbours read as one. `apart`: always keep what is printed
    separately apart (OcrResult.pieces)."""
    clip = display_clip(page, box)
    if clip is None:
        return OcrResult(source="none")
    img, ink = _prepare(page, clip, dpi, binarize, rotate)
    # A blank crop (no ink) can't hide a value, so don't spend fallback calls on it.
    text, conf, words = _tesseract(img, kind, fallbacks=ink, psm=psm, budget=budget)
    values = values_in(kind, text, [w.text for w in words])
    if apart or (agrees and any(map(agrees, values))):
        found = pieces(img)
        if len(found) > 1 and words:
            return _read_pieces(img, kind, conf, words, found, budget, agrees)
    return OcrResult(text=text, value=extract_value(kind, text), conf=conf, ink=ink, png=_png(img), all_values=values)


def _read_pieces(img: Image.Image, kind: str, conf: float, words: list[Word], found: list[tuple[int, int]],
                 budget: Optional[OcrBudget], agrees: Optional[Callable[[str], bool]]) -> OcrResult:
    """Several things are printed in this crop, and each is a value of its own: the "4" of one
    table cell and the "200.00" of the next never add up to $4,200.00. Where Tesseract gave one
    word for two of them, each is read again by itself."""
    where = [which_piece(w, found) for w in words]
    again = {i for hit in where if len(hit) > 1 for i in hit}
    read: list[tuple[list[str], float]] = []  # the values in each piece, and the confidence
    pictures = []
    for i, (x0, x1) in enumerate(found):
        alone, sure, own = img, conf, [w.text for w, hit in zip(words, where) if hit == [i]]
        if i in again:
            alone = cut(img, x0, x1)
            _, sure, reread_words = _tesseract(alone, kind, fallbacks=False, budget=budget)
            own = [w.text for w in reread_words]
        read.append((values_in(kind, "".join(own), own), sure))
        pictures.append(alone)
    # One value per piece: the text layer's if the piece shows it, else the longest.
    shown = [next(filter(agrees, values), None) or max(values, key=len, default="") for values, _ in read]
    best = max(range(len(read)), key=lambda i: (bool(agrees and shown[i] and agrees(shown[i])), len(shown[i])))
    return OcrResult(text=" ".join(filter(None, shown)), value=shown[best] or None, conf=read[best][1], ink=True,
                     png=_png(pictures[best]), all_values=list(dict.fromkeys(v for vs, _ in read for v in vs)), pieces=read)


# --- next to the label ----------------------------------------------------------

def _agrees(cand: Candidate) -> Callable[[str], bool]:
    agent_norm = cand.agent_norm
    return lambda value: normalize(cand.kind, value, cand.masked) == agent_norm


def _beside_label(page: "pymupdf.Page", cand: Candidate, region: Box, budget: Optional[OcrBudget],
                  own_label: bool = True) -> Optional[OcrResult]:
    """The number printed next to the label, for text that has no place of its own on the page.

    A line can hold more numbers than the label's own ("Total Due: $4,200.00   Credit limit:
    $9,300.00"), so only the first one counts. The text layer's value is confirmed by that
    one alone, and only if nothing else is printed in front of it. If it is there, but not
    clearly the label's, the result has no value: a person has to look. None: no number at all.
    `own_label` False: the text layer puts other words between this label and this value."""
    unclear = OcrResult(source="none", ink=True)
    rec = _ocr_box(page, region, cand.kind, budget=budget, agrees=_agrees(cand), apart=True)
    if not rec.value:
        return None
    read = rec.pieces or [(rec.all_values, rec.conf)]
    first = next(i for i, (values, _) in enumerate(read) if values)
    values, conf = read[first]
    near = next((v for v in values if classify(v) == cand.kind), values[0])
    if _agrees(cand)(near):
        if not own_label or not _first_after_label(page, cand, region, first, near, budget):
            return unclear
    elif cand.kind == "amount" and classify(near) != "amount":
        # "4200", or "USD" read as digits. The next clean amount may be the label's own: good
        # enough to show a difference with, never to confirm anything.
        near, conf = next(((v, c) for vs, c in read for v in vs if classify(v) == "amount"), (near, conf))
        if _agrees(cand)(near):
            return unclear
    rec.value, rec.conf, rec.all_values, rec.source = near, conf, [near], "label"
    return rec


def _first_after_label(page: "pymupdf.Page", cand: Candidate, region: Box, piece: int, value: str,
                       budget: Optional[OcrBudget]) -> bool:
    """Is `value`, found in piece number `piece` of the strip, the first thing printed after the
    label? The tail of the label itself may come before it: text boxes on scans are often too short."""
    img, _ = _prepare(page, display_clip(page, region))
    found = pieces(img)
    if not found:
        return True
    x0, x1 = found[min(piece, len(found) - 1)]
    if piece == 0 and count_glyphs(img, x0, x1) <= len(value) + 1:
        return True
    seen, _, _ = _tesseract(cut(img, 0, x1), "text", budget=budget)
    before, number, _ = seen.partition(value.lstrip("$-("))
    return bool(number) and ends_with(cand.label, before)


# --- public ---------------------------------------------------------------------------

def read_candidate(page: "pymupdf.Page", cand: Candidate, budget: Optional[OcrBudget] = None,
                   own_label: bool = True) -> OcrResult:
    """OCR what a human sees where `cand` sits (with label-anchored recovery). If `budget`
    runs out before the reading is done, the result says `skipped`."""
    try:
        dpi = dpi_for(cand)
        results = [_ocr_box(page, box, cand.kind, dpi, rotate=rot, budget=budget, agrees=_agrees(cand))
                   for box in crop_boxes(cand, page) for rot in rotations(page, cand)]
        with_value = [r for r in results if r.value]
        if with_value:
            return max(with_value, key=lambda r: r.conf)
        # Nothing readable at the token's own spot: remember if ink was there.
        best = OcrResult(source="none", ink=any(r.ink for r in results))
        region = label_region(cand, page)
        if region is not None:
            rec = _beside_label(page, cand, region, budget, own_label)
            if rec is not None:
                return rec
        return best
    except OcrBudgetSpent:
        return not_checked()
    except Exception:
        # Tesseract missing or crashed: say "unknown", never "nothing visible".
        return OcrResult(source="none", ink=True, error=True)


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
    h = line_height(cand)
    rots = rotations(page, cand)
    alts: list[str] = []
    try:
        for box in crop_boxes(cand, page):
            vertical = rots != (0,)
            # The text layer may be offset from the ink: also look a little further
            # along the line (sideways for normal text, up/down for vertical text).
            extra = 0.6 * max(h, 6.0)
            wide = (box[0], box[1] - extra, box[2], box[3] + extra) if vertical else widen(box, extra)
            for b, dpi, psm, binarize in (
                (box, SMALL_DPI, 7, False),
                (box, DPI, 7, True),
                (box, DPI, 8, False),
                (wide, DPI, 7, False),
                (wide, SMALL_DPI, 7, True),
            ):
                for rot in rots:
                    res = _ocr_box(page, b, cand.kind, dpi, psm, binarize, rot, budget, agrees=_agrees(cand))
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
    return first
