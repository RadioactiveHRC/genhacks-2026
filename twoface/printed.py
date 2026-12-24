"""What is printed in one crop, and where: table rules, blank gaps, separate pieces of ink.

Tesseract says which characters it saw, but not always where one number ends. Asked to read
a line, it can hand back the "4" of one table cell and the "200.00" of the next as the single
word "4200.00". The picture knows better: no number has a hole in it that is wider than its
own digits are tall. No function here runs OCR.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import NamedTuple

from PIL import Image, ImageDraw, ImageOps

RULE_MEAN = 80        # a pixel column/row this dark on average is a table rule, not a digit
BORDER = 20           # blank pixels put around every picture that Tesseract gets
FAINT = 40            # gray levels between paper and print; with less, nothing is printed there
INK_FRACTION = 0.015  # dark pixels needed to say "something is printed here"

# A blank gap wider than this many digit heights separates two numbers. Inside one number the
# widest gap we have seen is 0.72 (a letter-spaced invoice number), on 4,940 confirmed numbers
# of the 151 tuning documents; a normal space between two words is about 0.4.
WIDE_GAP = 0.9
# A form with one box per digit has wide gaps too, but they are all alike. So a wide gap must
# also stand out from the others, unless it is so wide that no form has boxes like that.
STANDS_OUT = 2.0
NEVER_ONE_NUMBER = 2.0


class Word(NamedTuple):
    """One word from Tesseract. x0 and x1 are pixels in the picture it was given, or both -1."""

    text: str
    x0: int = -1
    x1: int = -1


def is_blank(img: Image.Image) -> bool:
    """True if nothing is printed in a crop, not even in pale gray: dust is no print. `img` has its BORDER."""
    levels = img.crop((BORDER, BORDER, img.width - BORDER, img.height - BORDER)).histogram()
    paper = levels.index(max(levels))
    printed = sum(levels[:max(0, paper - FAINT + 1)]) + sum(levels[paper + FAINT:])
    return printed <= INK_FRACTION * sum(levels)


def remove_rules(img: Image.Image) -> Image.Image:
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


def _threshold(histogram: list[int]) -> int:
    """Otsu's threshold: the gray level that best separates ink from paper. A fixed level
    would not see a number that is printed in gray."""
    total, weighted = sum(histogram), sum(i * n for i, n in enumerate(histogram))
    best, best_score, below, below_sum = 128, 0.0, 0, 0
    for level, n in enumerate(histogram):
        below += n
        below_sum += level * n
        above = total - below
        if not below or not above:
            continue
        score = below * above * (below_sum / below - (weighted - below_sum) / above) ** 2
        if score > best_score:
            best, best_score = level + 1, score
    return best


def drop_cut_lines(img: Image.Image) -> Image.Image:
    """Erase the lines above and below that the crop has cut through. Tesseract takes half a line
    of letters for part of the text and then reads neither line. Only ink that touches the top or
    bottom edge goes, and only if blank rows separate it from the line in the middle."""
    level = _threshold(img.histogram())
    top, bottom = BORDER, img.height - BORDER  # the picture without the blank border
    rows = list(img.point(lambda v: 255 if v < level else 0).resize((1, img.height), Image.BOX).getdata())
    runs: list[tuple[int, int]] = []
    start = None
    for y in range(top, bottom + 1):
        inked = y < bottom and rows[y] > 0
        if inked and start is None:
            start = y
        elif not inked and start is not None:
            runs.append((start, y))
            start = None
    middle = (top + bottom) / 2  # the line that was asked for is here, whatever it touches
    cut_off = [(a, b) for a, b in runs if (a <= top + 1 or b >= bottom - 1) and not a <= middle < b]
    if not cut_off:
        return img
    img = img.copy()
    draw = ImageDraw.Draw(img)
    for a, b in cut_off:
        draw.rectangle([(0, a), (img.width, b)], fill=255)
    return img


def _glyphs(img: Image.Image) -> tuple[Image.Image, list[tuple[int, int]]]:
    """The ink as white on black, and its x-ranges: one per character, or per group that touches."""
    level = _threshold(img.histogram())
    ink = img.point(lambda v: 255 if v < level else 0)
    cols = list(ink.resize((ink.width, 1), Image.BOX).getdata())
    glyphs: list[tuple[int, int]] = []
    start = None
    for x, v in enumerate(cols + [0]):
        if v and start is None:
            start = x
        elif not v and start is not None:
            glyphs.append((start, x))
            start = None
    # A thin line from top to bottom is a table rule that was too pale for remove_rules.
    rules = [(a, b) for a, b in glyphs if b - a <= 0.1 * ink.height
             and (box := ink.crop((a, 0, b, ink.height)).getbbox()) and box[3] - box[1] >= ink.height - 2 * BORDER - 2]
    return ink, [g for g in glyphs if g not in rules]


def count_glyphs(img: Image.Image, x0: int, x1: int) -> int:
    return sum(a >= x0 and b <= x1 for a, b in _glyphs(img)[1])


def pieces(img: Image.Image) -> list[tuple[int, int]]:
    """The x-ranges of the separate things printed in this one-line picture, left to right:
    its ink, cut wherever a blank gap is too wide to be inside one number."""
    ink, glyphs = _glyphs(img)
    if len(glyphs) < 2:
        return glyphs
    boxes = [ink.crop((a, 0, b, ink.height)).getbbox() for a, b in glyphs]
    heights = sorted(b[3] - b[1] for b in boxes if b)
    heights = [h for h in heights if h >= 0.5 * heights[-1]]  # not the commas and points
    digit = heights[len(heights) // 2]
    gaps = [b[0] - a[1] for a, b in zip(glyphs, glyphs[1:])]
    out = [glyphs[0]]
    for i, (gap, glyph) in enumerate(zip(gaps, glyphs[1:])):
        others = sorted(gaps[:i] + gaps[i + 1:])
        usual = others[len(others) // 2] if others else 0
        if gap > WIDE_GAP * digit and (gap > STANDS_OUT * usual or gap > NEVER_ONE_NUMBER * digit):
            out.append(glyph)
        else:
            out[-1] = (out[-1][0], glyph[1])
    return out


def which_piece(word: Word, found: list[tuple[int, int]]) -> list[int]:
    """The indexes of the pieces that `word` covers a real part of. More than one: Tesseract
    has read two things as one word."""
    if word.x0 < 0:
        return [0]  # no position (a stand-in for Tesseract in a test): nothing to say against it
    slack = 3  # Tesseract's boxes are a few pixels generous
    hit = [i for i, (a, b) in enumerate(found) if min(b, word.x1 - slack) > max(a, word.x0 + slack)]
    if hit:
        return hit
    middle = (word.x0 + word.x1) / 2  # a very narrow word, or one beside its ink
    return [min(range(len(found)), key=lambda i: abs((found[i][0] + found[i][1]) / 2 - middle))]


def cut(img: Image.Image, x0: int, x1: int) -> Image.Image:
    """One piece on its own, with the usual blank border."""
    return ImageOps.expand(img.crop((max(0, x0 - 2), 0, min(img.width, x1 + 2), img.height)), border=BORDER, fill=255)


# --- comparing words ----------------------------------------------------------

SAME_WORD = 0.6  # OCR of an honest word misses a letter or two


def letters(text: str) -> str:
    """The text without spaces, punctuation and case: what two readings are compared by."""
    return re.sub(r"[\W_]", "", text.lower())


def likeness(a: str, b: str) -> float:
    return SequenceMatcher(None, a, b, autojunk=False).ratio()


def ends_with(label: str, seen: str) -> bool:
    """`seen` is what OCR read between a label's text box and its number. True if that is
    nothing but the end of the label itself (or a sign: a colon, a currency sign, dots)."""
    seen = letters(seen)
    return not seen or likeness(letters(label)[-len(seen):], seen) >= SAME_WORD
