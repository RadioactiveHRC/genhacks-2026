"""The number printed next to a label, for a token that nothing could be read for at its own spot."""

from __future__ import annotations

from typing import Optional

import pymupdf

from . import layer2_numeric_ocr as layer2
from .crops import display_clip, own_place, same_line
from .fields import Candidate, classify, values_in
from .printed import count_glyphs, cut, ends_with, pieces
from .tokens import Box


def beside_label(page: "pymupdf.Page", cand: Candidate, region: Box, budget: Optional[layer2.OcrBudget],
                  ink: bool) -> Optional[layer2.OcrResult]:
    """The number printed next to the label, when nothing could be read at the token's own spot
    (`ink`: although something is printed there).

    A line can hold more numbers than the label's own ("Total Due: $4,200.00   Credit limit:
    $9,300.00"), so only the first one counts. The text layer's value is confirmed by that
    one alone, and only if nothing else is printed in front of it. If it is there, but not
    clearly the label's, the result is layer2.unclear(). None: no number at all.

    A token on the label's line has a column of its own. The text layer of a scan can lie a third
    of a line too high, and then the token's own crop shows half a line; the label's strip is
    taller. So the number printed in the token's column counts, and not the first one of the row."""
    agrees = layer2._agrees(cand)
    rec = layer2._ocr_box(page, region, cand.kind, budget=budget, agrees=agrees, apart=True)
    whole, near = rec.whole or rec, None
    # How surely the label has another number, whether read in one go or piece by piece.
    beside = whole.conf if whole.value and not agrees(whole.value) else 0.0
    if not whole.value and not ink:
        beside = 100.0  # nothing in its place and no number on the line: an unsure piece is no excuse
    place = own_place(cand, page)
    if rec.value:
        if place and cand.label_bbox and same_line(cand.label_bbox, cand.token.bbox):
            column = _in_column(rec, place, cand.kind)
            if any(map(agrees, column)):
                rec.value, rec.all_values, rec.source = next(filter(agrees, column)), column, "label"
                return rec
        near = _first_number(page, cand, region, rec, budget)
        if agrees(near.value or ""):
            return near
        beside = max(beside, near.conf)
    if place and ink:
        # Something is printed at the token's own spot, so another number of the line proves no lie.
        # It is no agreement either: the field stays open, and is never a minor one (reconcile.py).
        near = layer2.unclear()
    if near is not None:
        near.beside = beside
    return near


def _in_column(rec: layer2.OcrResult, place: Box, kind: str) -> list[str]:
    """The values printed right above or below `place`, on the line that `rec` read: the words that
    begin there, or that are no wider and have their middle there."""
    slack = 0.5 * (place[3] - place[1])
    left, stop, width = place[0] - slack, place[2] + slack, place[2] - place[0] + 2 * slack
    inside = [(i, text) for i, a, b, text in rec.places
              if left <= a <= place[2] - slack or (left <= (a + b) / 2 <= stop and b - a <= width)]
    values = []
    for piece in {i for i, _ in inside}:  # words of two pieces are never one number
        words = [text for i, text in inside if i == piece]
        values += values_in(kind, "".join(words), words)
    return values


def _first_number(page: "pymupdf.Page", cand: Candidate, region: Box, rec: layer2.OcrResult,
                  budget: Optional[layer2.OcrBudget]) -> layer2.OcrResult:
    read = rec.pieces or [(rec.all_values, rec.conf)]
    first = next(i for i, (values, _) in enumerate(read) if values)
    values, conf = read[first]
    near = next((v for v in values if classify(v) == cand.kind), values[0])
    if layer2._agrees(cand)(near):
        if not _first_after_label(page, cand, region, first, near, budget):
            return layer2.unclear()
    elif cand.kind == "amount" and classify(near) != "amount":
        # "4200", or "USD" read as digits. The next clean amount may be the label's own: good
        # enough to show a difference with, never to confirm anything.
        near, conf = next(((v, c) for vs, c in read for v in vs if classify(v) == "amount"), (near, conf))
        if layer2._agrees(cand)(near):
            return layer2.unclear()
    rec.value, rec.conf, rec.all_values, rec.source = near, conf, [near], "label"
    return rec


def _first_after_label(page: "pymupdf.Page", cand: Candidate, region: Box, piece: int, value: str,
                       budget: Optional[layer2.OcrBudget]) -> bool:
    """Is `value`, found in piece number `piece` of the strip, the first thing printed after the
    label? The tail of the label itself may come before it: text boxes on scans are often too short."""
    img, _ = layer2._prepare(page, display_clip(page, region))
    found = pieces(img)
    if not found:
        return True
    x0, x1 = found[min(piece, len(found) - 1)]
    if piece == 0 and count_glyphs(img, x0, x1) <= len(value) + 1:
        return True
    seen, _, _ = layer2._tesseract(cut(img, 0, x1), "text", budget=budget)
    before, number, _ = seen.partition(value.lstrip("$-("))
    return bool(number) and ends_with(cand.label, before)
