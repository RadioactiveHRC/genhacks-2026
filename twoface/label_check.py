"""Is the label that the text layer gives a number also the label printed there?

A number can be exactly what the page shows and still be a lie. Over the printed words
"Credit limit:" a file can hide the text "Total Due:", in front of a $4,200.00 that anyone can
see. An agent pays it. So when a key number is confirmed, and Layer 1 found that its label is
hidden text (or /ActualText changed the label), the label's own place on the page is read too.

Labels that nothing is wrong with are not checked. Every word of a searchable scan's text
layer is hidden, though, so honest labels do get here, and the comparison has to be forgiving:
see SAME_LABEL_WORD.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

import pymupdf
from PIL import ImageOps

from .crops import DPI, SMALL_DPI, dpi_for, disp, display_clip, is_vertical, on_scan, pad, same_line
from .fields import Candidate
from .layer1_structural import techniques_for
from .layer2_numeric_ocr import NOT_CHECKED, OCR_FAILED, OcrBudget, OcrBudgetSpent, _prepare, _tesseract
from .printed import FAINT, drop_cut_lines, letters, likeness
from .render import free_pdf_cache
from .schema import FieldResult, FieldStatus, Finding
from .tokens import Box, Token
from .verdict import is_critical

# How alike a label's words must be to what OCR reads there. On the 79 honest tuning documents every
# hidden key label is read without a mistake (1.0). On about 400 made scans, blurred, noisy, faxed
# and crooked down to 100 dpi, the least alike word is 0.67 ("Dve" for "Due", a misread letter we
# put into the text layer). Two different three-letter words score at most 0.33.
SAME_LABEL_WORD = 0.5
SAME_LABEL = 0.6
SURE = 60.0  # Tesseract's confidence in other words that it reads at the place of a scan's label
# The labels whose number an agent pays or decides by.
_PAID_BY = re.compile(r"total|due|net|balance|owed|payable|amount|account|routing", re.I)
COLUMN_GAP = 36.0  # points; fields.py ends a label at the same gap


def _label_words(cand: Candidate, tokens: list[Token]) -> list[Token]:
    """The tokens that cand.label was put together from, left to right."""
    last = next((t for t in tokens if t.bbox == cand.label_bbox), None)
    if last is None:
        return []
    found = [last]
    wanted = cand.label.split()
    if wanted and letters(last.agent_text) == letters(wanted[-1]):
        wanted.pop()  # otherwise the last token is a lone ":", which cand.label leaves out
    for word in reversed(wanted):
        near = [t for t in tokens if t.agent_text == word and t.bbox[2] <= found[0].bbox[0] + 2
                and same_line(t.bbox, found[0].bbox)]
        if not near:
            break
        found.insert(0, max(near, key=lambda t: t.bbox[2]))
    return found


def _changed(token: Token) -> bool:
    return token.raw_text is not None and letters(token.agent_text) != letters(token.raw_text)


def label_likeness(said: list[str], seen: str) -> tuple[float, float]:
    """How alike the label's words in the text layer (`said`) are to OCR's reading of their place:
    the least alike word, and the whole label. 1.0 is the same."""
    words = [w for w in map(letters, said) if w]
    seen_words = [w for w in map(letters, seen.split()) if w]
    whole = "".join(seen_words)
    if not words:
        return 1.0, 1.0
    # OCR may cut a word in two, or run words together. Then look inside the joined text too, but
    # only then: some three letters in "Old Balance" are always a little like "New".
    parts = seen_words + [a + b for a, b in zip(seen_words, seen_words[1:])]
    if len(seen_words) < len(words):
        parts += [whole[i:i + len(w)] for w in words for i in range(max(1, len(whole) - len(w) + 1))]
    lowest = min((max((likeness(w, part) for part in parts), default=0.0)
                  for w in words if len(w) >= 3), default=1.0)  # "of", "to", "#1": too short to tell
    return lowest, likeness("".join(words), whole)


def same_label(said: list[str], seen: str) -> bool:
    lowest, all_of_it = label_likeness(said, seen)
    return lowest >= SAME_LABEL_WORD and all_of_it >= SAME_LABEL


@dataclass
class LabelToRead:
    """A confirmed key number whose label needs a look."""

    at: int  # the field's index in the report
    page: int
    cand: Candidate
    words: list[Token]
    tricks: list[str]
    beside: Optional[Box]  # the next word of the text layer on that line, if it comes before the number
    scanned: bool  # nothing is wrong but that the label is in the text layer of a scanned page


def suspect_label(at: int, cand: Candidate, result: FieldResult, tokens: list[Token], findings: list[Finding],
                  scan: list[Box]) -> Optional[LabelToRead]:
    if result.status != FieldStatus.MATCH or cand.label_bbox is None or not is_critical(result):
        return None
    words = _label_words(cand, tokens)
    tricks = [h.attack_type for w in words for h in techniques_for(findings, w.bbox)]
    if any(map(_changed, words)):
        tricks.append("actualtext_override")
    if not tricks:
        return None
    scanned = set(tricks) == {"invisible_text"} and all(on_scan(w.bbox, scan) for w in words)
    # On a crooked scan "Total Deductions" can be two lines of text, and the label is only "Total".
    end = words[-1].bbox
    beside = min((t.bbox for t in tokens if letters(t.agent_text) and end[2] - 1 <= t.bbox[0] < cand.token.bbox[0]
                  and min(t.bbox[3], end[3]) > max(t.bbox[1], end[1])), default=None)
    return LabelToRead(at, result.page, cand, words, tricks, beside, scanned)


def check_labels(doc: "pymupdf.Document", todo: list[LabelToRead], fields: list[FieldResult], budget: OcrBudget) -> None:
    """Read those labels, and put a REVIEW in `fields` where the number is right and its label is not.

    Runs after every number of the document has been read, with the OCR that is left: a label
    must not cost a number its check. The labels that agents pay by come first."""
    todo = sorted(todo, key=lambda t: (not _PAID_BY.search(t.cand.label), t.page))
    read: dict[tuple, Optional[str]] = {}  # one label can have several numbers
    last = None
    for t in todo:
        if t.page != last:
            free_pdf_cache()  # never the decoded pictures of more than one page
            page, last = doc[t.page], t.page
        place = (t.page, t.scanned, *(w.bbox for w in t.words))
        if place not in read:
            try:
                read[place] = _what_is_wrong(page, t, budget)
            except OcrBudgetSpent:
                # A long scanned statement has hundreds of labels. The one of a total has to be read.
                read[place] = None if t.scanned and not _PAID_BY.search(t.cand.label) else NOT_CHECKED
            except Exception:
                read[place] = OCR_FAILED
        why = read[place]
        if why:
            f = fields[t.at]
            fields[t.at] = f.model_copy(update={
                "status": FieldStatus.REVIEW, "human_sees": None, "attack_type": t.tricks[0], "decided_by": "layer2",
                "ocr_confidence": None, "techniques": list(dict.fromkeys(f.techniques + t.tricks)),
                "evidence": f.evidence + [why]})


def _what_is_wrong(page: "pymupdf.Page", t: LabelToRead, budget: OcrBudget) -> Optional[str]:
    """What the page shows instead of the label, or None if it is the label or cannot be told."""
    said = [w.agent_text for w in t.words]
    readings: list[tuple[str, float]] = []
    # If the first look does not show the label, look twice more, sharper and in pure black and
    # white, as for a number that does not agree at first (layer2.reread).
    for dpi, binarize in ((dpi_for(t.cand), False), (SMALL_DPI, False), (DPI, True)):
        parts = [_read_words(page, t, group, budget, dpi, binarize) for group in _columns(t.words)]
        seen, sure = " ".join(text for text, _, _ in parts), min(conf for _, conf, _ in parts)
        blank = all(empty for _, _, empty in parts)
        if same_label(said, seen):
            return None
        if t.scanned and not blank and not _clearly_other_words(said, seen, sure):
            # Every label of an honest scan is hidden text, and some are half a line or gray print.
            return None
        readings.append((seen, sure))
    seen = max((r for r, _ in readings), key=lambda r: len(letters(r)) > 0)  # the first one with letters in it
    shown = f"the page shows '{seen}' there" if letters(seen) else "no such words can be read there"
    return f"The number is on the page, but its label is not: the text layer says '{t.cand.label}', and {shown}."


def _clearly_other_words(said: list[str], seen: str, sure: float) -> bool:
    return sure >= SURE and len(letters(seen)) >= max(4, 0.5 * len(letters("".join(said))))


def _columns(words: list[Token]) -> list[list[Token]]:
    """The label's words, split where a gap is so wide that they stand in different columns. One
    crop over both would hold whatever is printed in between."""
    groups = [[words[0]]]
    for a, b in zip(words, words[1:]):
        if b.bbox[0] - a.bbox[2] > COLUMN_GAP:
            groups.append([])
        groups[-1].append(b)
    return groups


def _around(page: "pymupdf.Page", words: list[Token]) -> Box:
    boxes = [disp(page, w.bbox) for w in words]
    return min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)


def _read_words(page: "pymupdf.Page", t: LabelToRead, words: list[Token], budget: OcrBudget,
                dpi: int, binarize: bool) -> tuple[str, float, bool]:
    """The words there, Tesseract's confidence, and whether the place is blank."""
    cand = t.cand
    box = _around(page, words)
    value = disp(page, cand.token.bbox)
    # A single "5" is wider than high when it runs up the page, so ask the whole label, or the number after it.
    turned = is_vertical(_around(page, t.words), cand.label) or (
        same_line(cand.label_bbox, cand.token.bbox) and is_vertical(value, cand.token.agent_text))
    if turned:  # padding goes by the height of the letters, which is the box's width here
        y0, x0, y1, x1 = pad((box[1], box[0], box[3], box[2]))
    else:
        x0, y0, x1, y1 = pad(box)
        # The text box of a scan is often narrower than the print, which cut the last letters off.
        # Look further right, but not into the number.
        beside = value[0] - 1 if value[0] > box[2] else x1 + 2 * (y1 - y0)
        if t.beside and words[-1] is t.words[-1]:
            beside = min(beside, disp(page, t.beside)[0] - 1)
        x1 = max(box[2], min(x1 + 2 * (y1 - y0), beside))
    clip = display_clip(page, (x0, y0, x1, y1))
    if clip is None:
        return "", 0.0, True
    seen, blank = [], True
    for rotate in ((90, 270) if turned else (0,)):
        img, ink = _prepare(page, clip, dpi, binarize, rotate)
        darkest, lightest = img.getextrema()
        if lightest - darkest >= FAINT:  # labels are often printed in light gray, which counts as no ink
            img, ink, blank = ImageOps.autocontrast(img), True, False
        _, sure, found = _tesseract(drop_cut_lines(img), "text", fallbacks=ink, budget=budget)
        seen.append((" ".join(w.text for w in found), sure))
    return (*max(seen, key=lambda s: likeness(letters(cand.label), letters(s[0]))), blank)
