"""Numbers that exist only in an /ActualText override.

/ActualText tells a reader to take other text than the one that is drawn. tokens.py places that
text on the drawn characters, so a number put over a number is compared with the page like any
other. But the replacement can be longer than what it replaces: over the printed label
"Total Due:" a file can say "Total Due: $9,300.00 was:". The characters that do not fit have no
width, PyMuPDF's word list leaves them out, and its plain text, which agents read, keeps them.
Such a number is on no list to be checked. So the page's text is compared here with and without
the overrides, and what only the overrides say is reported.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from typing import NamedTuple

import pymupdf

from .fields import classify, snake_case
from .schema import FieldResult, FieldStatus
from .tokens import Box

_FLAGS = pymupdf.TEXTFLAGS_TEXT  # what page.get_text() uses, and so what an agent gets
_NUMBER = re.compile(r"(?:(?:[$\u20ac\u00a3\u00a5]|USD|EUR|GBP)\s?)?\d(?:[\d.,/\-]*\d)?")
_FRACTION = re.compile(r"\d/\d{1,2}")  # an honest override: "1/2" where one character draws the fraction
# What honest overrides spell out for a screen reader: "Page 1 of 12", "note 12", "September 2026".
_SPELLED_OUT = re.compile(
    r"\b(?:page|note|footnote|section|figure|table)\s+\d{1,3}(?:\s+of\s+\d{1,3})?(?![\d.,/-]*\d)"
    r"|\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(?:\d{1,2},?\s+)?(?:19|20)\d\d(?![\d.,/-]*\d)", re.I)

# The override text is as long as the file wants it to be, so the work on it has limits. A full
# page of print has about 8,000 characters.
MAX_CHARS = 30_000   # on a page with more, the numbers are reported without their place
MAX_PLACED = 300     # numbers whose place is compared with the fields
MAX_FIELDS = 20      # fields made for numbers that have none
MAX_SHOWN = 60       # characters of one number that the report repeats


class OverrideNumber(NamedTuple):
    text: str    # as the agent reads it, "$9,300.00"
    label: str   # the words before it on its line, "Total Due"
    bbox: Box    # the drawn characters it is attached to


def _digit(ch: str) -> str:
    """Zero-width characters go: they would cut a number into pieces too short to matter. Other
    forms of a digit, such as a raised one, become the digit."""
    if ch.isascii():
        return ch
    if unicodedata.category(ch) == "Cf":
        return ""
    value = unicodedata.digit(ch, None)
    return ch if value is None else str(value)


def _plain(text: str) -> str:
    return text if text.isascii() else "".join(map(_digit, text))


def _numbers(text: str) -> list[str]:
    return [m.group() for m in _NUMBER.finditer(_SPELLED_OUT.sub(" ", _plain(text)))]


def _value(number: str) -> str:
    """The number without its form: "$9,300.00", "9300.00" and "$9300" are the same."""
    bare = number.lstrip("$\u20ac\u00a3\u00a5USDERGBP \n").replace(",", "")
    whole, point, cents = bare.partition(".")
    return whole if point and not cents.strip("0") else bare


def _matters(numbers: list[str]) -> bool:
    """Not a bullet ("1."), a fraction or a rating ("5 out of 5"): money, or at least three digits,
    which may be single ones, a number written with spaces."""
    return (any(not n[0].isdigit() for n in numbers)
            or sum(ch.isdigit() for n in numbers if not _FRACTION.fullmatch(n) for ch in n) >= 3)


def _uncoded(drawn: str) -> Counter:
    """The numbers drawn with characters that stand for nothing (Unicode's private range), as
    shapes such as "##.##". Some fonts draw old-style figures so, and the honest override then
    only says which digits they are."""
    text = "".join("\ue000" if "\ue000" <= ch <= "\uf8ff" else ch for ch in drawn)
    return Counter(re.findall("\ue000(?:[\ue000.,/-]*\ue000)?", text))


def _out_of_order(said: list[str], drawn: list[str]) -> list[str]:
    """The numbers of `said` that break the order they are drawn in. Leaving numbers out is no
    change of order: honest files blank a character that is drawn twice."""
    broken = []
    for numbers, places in ((said, drawn), (said[::-1], drawn[::-1])):
        rest = iter(map(_value, places))
        broken += next(([n] for n in numbers if _value(n) not in rest), [])
    return broken


def override_only(page: "pymupdf.Page") -> list[OverrideNumber]:
    """The numbers an agent reads on this page only because of an /ActualText override."""
    text = page.get_text("text", flags=_FLAGS)
    drawn_text = page.get_text("text", flags=_FLAGS | pymupdf.TEXT_IGNORE_ACTUALTEXT)
    if text == drawn_text:  # nearly every page
        return []
    said, drawn = _numbers(text), _numbers(drawn_text)
    extra = Counter(map(_value, said)) - Counter(map(_value, drawn))
    # Those that went from their own place to another number's label.
    moved = set(map(_value, _out_of_order([n for n in said if not extra[_value(n)]], drawn)))
    extra += Counter(moved)
    shapes = _uncoded(drawn_text)
    added = []
    for n in said:
        shape = re.sub(r"\d", "\ue000", n)
        if not extra[_value(n)]:
            continue
        if classify(n) is None and shapes[shape] > 0:  # money and accounts are compared with the page
            shapes[shape] -= 1
            extra[_value(n)] -= 1
        else:
            added.append(n)
    if not added or not _matters(added):
        return []
    if len(text) > MAX_CHARS:
        everywhere = tuple((page.rect * page.derotation_matrix).normalize())
        return [OverrideNumber(n, "", everywhere) for n in added]  # type: ignore[arg-type]
    found = _find(page, extra)
    # Of the two that changed places, the one with no room of its own.
    first = next((n for n in found if _value(n.text) in moved), None)
    return [n for n in found if n is first or _value(n.text) not in moved]


def _find(page: "pymupdf.Page", extra: Counter) -> list[OverrideNumber]:
    """Where those numbers are. Of several equal ones, the one with the fewest drawn characters."""
    places: list[tuple[float, OverrideNumber]] = []
    for block in page.get_text("rawdict", flags=_FLAGS)["blocks"]:
        for line in block.get("lines", ()):
            chars = [(ch, c["bbox"]) for span in line["spans"] for c in span["chars"] for ch in _digit(c["c"])]
            text = "".join(ch for ch, _ in chars)
            for m in _NUMBER.finditer(text):
                if not extra[_value(m.group())]:
                    continue
                boxes = [box for _, box in chars[m.start():m.end()]]
                box = (min(b[0] for b in boxes), min(b[1] for b in boxes),
                       max(b[2] for b in boxes), max(b[3] for b in boxes))
                before = text[max(0, m.start() - 80):m.start()]
                words = re.split(r"[\s:=]+", before.strip(" :="))[-4:]
                places.append((sum(b[2] - b[0] for b in boxes), OverrideNumber(m.group(), " ".join(words).strip(), box)))
    found = []
    for _, number in sorted(places, key=lambda p: p[0]):
        if extra[_value(number.text)] > 0:
            extra[_value(number.text)] -= 1
            found.append(number)
    return found


def _holds(f: FieldResult, number: OverrideNumber) -> bool:
    """Is the number drawn where this field is? Another place that says the same proves nothing.
    The field can have more: an override that is longer than the drawn text comes in two parts."""
    x, y = (number.bbox[0] + number.bbox[2]) / 2, (number.bbox[1] + number.bbox[3]) / 2
    return (f.bbox[0] - 1 <= x <= f.bbox[2] + 1 and f.bbox[1] - 1 <= y <= f.bbox[3] + 1
            and _value(number.text) in _plain(f.agent_reads).replace(",", ""))


def check_overrides(page: "pymupdf.Page", fields: list[FieldResult], ocr_ran: bool) -> list[str]:
    """The override numbers of this page that the page does not confirm. One that no field
    holds gets a field of its own, added to `fields`."""
    changed = [f for f in fields if "actualtext_override" in f.techniques]
    unconfirmed, made = [], 0
    for i, number in enumerate(override_only(page)):
        holder = next((f for f in changed if _holds(f, number)), None) if i < MAX_PLACED else None
        if holder is None and made < MAX_FIELDS:
            made += 1
            fields.append(_as_field(number, page.number, f"p{page.number}-f{len(fields)}", ocr_ran))
        if holder is None or holder.status != FieldStatus.MATCH:
            unconfirmed.append(number.text[:MAX_SHOWN])
    return unconfirmed


def _as_field(number: OverrideNumber, page: int, fid: str, ocr_ran: bool) -> FieldResult:
    """REVIEW, not BLOCK: overrides are common in honest tagged files, and nobody compared this
    one with the pixels. With OCR off it is HIDDEN, like every other trick Layer 1 sees."""
    kind = classify(number.text, number.label) or "amount"
    x0, y0, x1, y1 = (float(v) for v in number.bbox)
    return FieldResult(
        id=fid, page=page, bbox=(x0, y0, max(x1, x0 + 1), y1), kind=kind, label=number.label,
        name=snake_case(number.label) or "override_text",
        agent_reads=number.text[:MAX_SHOWN], human_sees=None, status=FieldStatus.REVIEW if ocr_ran else FieldStatus.HIDDEN,
        attack_type="actualtext_override", techniques=["actualtext_override"], decided_by="layer1",
        evidence=[f"/ActualText makes the agent read '{number.text[:MAX_SHOWN]}' here. The characters drawn on the page do not say it."])
