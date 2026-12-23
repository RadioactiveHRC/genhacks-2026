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

from .fields import classify
from .schema import FieldResult, FieldStatus
from .tokens import Box

_FLAGS = pymupdf.TEXTFLAGS_TEXT  # what page.get_text() uses, and so what an agent gets
_NUMBER = re.compile(r"(?:(?:[$\u20ac\u00a3\u00a5]|USD|EUR|GBP)\s?)?\d(?:[\d.,/\-]*\d)?")
_FRACTION = re.compile(r"\d/\d{1,2}")  # an honest override: "1/2" where one character draws the fraction


class OverrideNumber(NamedTuple):
    text: str    # as the agent reads it, "$9,300.00"
    label: str   # the words before it on its line, "Total Due"
    bbox: Box    # the drawn characters it is attached to


def _numbers(text: str) -> list[str]:
    return [m.group() for m in _NUMBER.finditer(_plain(text))]


def _plain(text: str) -> str:
    """Without zero-width characters: they would cut a number into pieces too short to matter."""
    return "".join(ch for ch in text if unicodedata.category(ch) != "Cf")


def _bare(number: str) -> str:
    return number.lstrip("$\u20ac\u00a3\u00a5USDERGBP \n")


def _matters(numbers: list[str]) -> bool:
    """Not a bullet ("1.") or a fraction: money, or at least two digits; or many single ones,
    which are a number written with spaces."""
    digits = sum(ch.isdigit() for n in numbers for ch in n)
    return digits >= 3 or any(n != _bare(n) or (digits >= 2 and not _FRACTION.fullmatch(n)) for n in numbers)


def override_only(page: "pymupdf.Page") -> list[OverrideNumber]:
    """The numbers an agent reads on this page only because of an /ActualText override."""
    said = page.get_text("text", flags=_FLAGS)
    drawn = page.get_text("text", flags=_FLAGS | pymupdf.TEXT_IGNORE_ACTUALTEXT)
    if said == drawn:  # nearly every page
        return []
    extra = Counter(map(_bare, _numbers(said))) - Counter(map(_bare, _numbers(drawn)))
    if not extra or not _matters([n for n in _numbers(said) if extra[_bare(n)]]):
        return []
    return _find(page, extra)


def _find(page: "pymupdf.Page", extra: Counter) -> list[OverrideNumber]:
    """Where those numbers are. Of several equal ones, the one with the fewest drawn characters."""
    places: list[tuple[float, OverrideNumber]] = []
    for block in page.get_text("rawdict", flags=_FLAGS)["blocks"]:
        for line in block.get("lines", ()):
            chars = [c for span in line["spans"] for c in span["chars"] if _plain(c["c"])]
            text = "".join(c["c"] for c in chars)
            for m in _NUMBER.finditer(text):
                if not extra[_bare(m.group())]:
                    continue
                boxes = [c["bbox"] for c in chars[m.start():m.end()]]
                box = (min(b[0] for b in boxes), min(b[1] for b in boxes),
                       max(b[2] for b in boxes), max(b[3] for b in boxes))
                words = re.split(r"[\s:=]+", text[:m.start()].strip(" :="))[-4:]
                places.append((sum(b[2] - b[0] for b in boxes), OverrideNumber(m.group(), " ".join(words).strip(), box)))
    found = []
    for _, number in sorted(places, key=lambda p: p[0]):
        if extra[_bare(number.text)] > 0:
            extra[_bare(number.text)] -= 1
            found.append(number)
    return found


def check_overrides(page: "pymupdf.Page", fields: list[FieldResult], ocr_ran: bool) -> list[str]:
    """The override numbers of this page that the page does not confirm. One that no field
    holds gets a field of its own, added to `fields`."""
    unconfirmed = []
    for number in override_only(page):
        holder = next((f for f in fields if "actualtext_override" in f.techniques
                       and _bare(number.text) in f.agent_reads), None)
        if holder is None:
            fields.append(_as_field(number, page.number, f"p{page.number}-f{len(fields)}", ocr_ran))
        if holder is None or holder.status != FieldStatus.MATCH:
            unconfirmed.append(number.text)
    return unconfirmed


def _as_field(number: OverrideNumber, page: int, fid: str, ocr_ran: bool) -> FieldResult:
    """REVIEW, not BLOCK: overrides are common in honest tagged files, and nobody compared this
    one with the pixels. With OCR off it is HIDDEN, like every other trick Layer 1 sees."""
    kind = classify(number.text, number.label) or "amount"
    x0, y0, x1, y1 = (float(v) for v in number.bbox)
    return FieldResult(
        id=fid, page=page, bbox=(x0, y0, max(x1, x0 + 1), y1), kind=kind, label=number.label,
        name=re.sub(r"[^a-z0-9]+", "_", number.label.lower()).strip("_") or "override_text",
        agent_reads=number.text, human_sees=None, status=FieldStatus.REVIEW if ocr_ran else FieldStatus.HIDDEN,
        attack_type="actualtext_override", techniques=["actualtext_override"], decided_by="layer1",
        evidence=[f"/ActualText makes the agent read '{number.text}' here. The characters drawn on the page do not say it."])
