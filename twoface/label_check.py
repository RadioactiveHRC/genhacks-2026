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

import pymupdf

from .crops import DPI, SMALL_DPI, dpi_for, disp, display_clip, is_vertical, pad, same_line
from .fields import Candidate
from .layer1_structural import techniques_for
from .layer2_numeric_ocr import NOT_CHECKED, OCR_FAILED, OcrBudget, OcrBudgetSpent, _prepare, _tesseract
from .printed import drop_cut_lines, letters, likeness
from .schema import FieldResult, FieldStatus, Finding
from .tokens import Box, Token
from .verdict import is_critical

# How alike a label's words must be to what OCR reads there. On the 79 honest tuning documents every
# hidden key label is read without a mistake (1.0). On about 400 made scans, blurred, noisy, faxed
# and crooked down to 100 dpi, the least alike word is 0.67 ("Dve" for "Due", a misread letter we
# put into the text layer). Two different three-letter words score at most 0.33.
SAME_LABEL_WORD = 0.5
SAME_LABEL = 0.6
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


def check_label(page: "pymupdf.Page", cand: Candidate, result: FieldResult, tokens: list[Token],
                findings: list[Finding], budget: OcrBudget, read: dict[tuple[Box, ...], str]) -> FieldResult:
    """`result`, or a REVIEW in its place if the number is right and its label is not.
    `read` keeps what OCR saw at each label of this page: a label can have several numbers."""
    if result.status != FieldStatus.MATCH or cand.label_bbox is None or not is_critical(result):
        return result
    words = _label_words(cand, tokens)
    tricks = [h.attack_type for w in words for h in techniques_for(findings, w.bbox)]
    if any(map(_changed, words)):
        tricks.append("actualtext_override")
    if not tricks:
        return result

    def review(why: str) -> FieldResult:
        return result.model_copy(update={
            "status": FieldStatus.REVIEW, "human_sees": None, "attack_type": tricks[0], "decided_by": "layer2",
            "ocr_confidence": None, "techniques": list(dict.fromkeys(result.techniques + tricks)),
            "evidence": result.evidence + [why]})

    place = tuple(w.bbox for w in words)
    if place not in read:
        try:
            read[place] = _read_label(page, cand, words, budget)
        except OcrBudgetSpent:
            return review(NOT_CHECKED)
        except Exception:
            return review(OCR_FAILED)
    seen = read[place]
    if same_label([w.agent_text for w in words], seen):
        return result
    shown = f"the page shows '{seen}' there" if letters(seen) else "no such words can be read there"
    return review(f"The number is on the page, but its label is not: the text layer says '{cand.label}', and {shown}.")


def _columns(words: list[Token]) -> list[list[Token]]:
    """The label's words, split where a gap is so wide that they stand in different columns. One
    crop over both would hold whatever is printed in between."""
    groups = [[words[0]]]
    for a, b in zip(words, words[1:]):
        if b.bbox[0] - a.bbox[2] > COLUMN_GAP:
            groups.append([])
        groups[-1].append(b)
    return groups


def _read_label(page: "pymupdf.Page", cand: Candidate, words: list[Token], budget: OcrBudget) -> str:
    """What is printed at the label's place. If that is not the label, look twice more, sharper
    and in pure black and white, as for a number that does not agree at first (layer2.reread)."""
    said = [w.agent_text for w in words]
    readings = []
    for dpi, binarize in ((dpi_for(cand), False), (SMALL_DPI, False), (DPI, True)):
        seen = " ".join(_read_words(page, cand, group, budget, dpi, binarize) for group in _columns(words))
        if same_label(said, seen):
            return seen
        readings.append(seen)
    return max(readings, key=lambda r: len(letters(r)) > 0)  # the first one with letters in it


def _read_words(page: "pymupdf.Page", cand: Candidate, words: list[Token], budget: OcrBudget,
                dpi: int, binarize: bool) -> str:
    boxes = [disp(page, w.bbox) for w in words]
    box = (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))
    x0, y0, x1, y1 = pad(box)
    # The text box of a scan is often narrower than the print, which cut the last letters off.
    # Look further right, but not into the number.
    value = disp(page, cand.token.bbox)
    if not is_vertical(box, cand.label):
        beside = value[0] - 1 if value[0] > box[2] else x1 + 2 * (y1 - y0)
        x1 = max(box[2], min(x1 + 2 * (y1 - y0), beside))
    clip = display_clip(page, (x0, y0, x1, y1))
    if clip is None:
        return ""
    turned = is_vertical(box, cand.label)
    seen = []
    for rotate in ((90, 270) if turned else (0,)):
        img, ink = _prepare(page, clip, dpi, binarize, rotate)
        text = " ".join(w.text for w in _tesseract(drop_cut_lines(img), "text", fallbacks=ink, budget=budget)[2])
        seen.append(text)
    return max(seen, key=lambda s: likeness(letters(cand.label), letters(s)))
