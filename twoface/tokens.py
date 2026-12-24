"""Step 1: build the list of words an AI agent would read from one page.

Why two extractions?  A text-layer agent (pypdf, PyMuPDF, ...) reads what the
PDF *says*.  A human reads what the page *shows*.  We pull words twice:

* ``default``: PyMuPDF's normal extraction.  It follows /ActualText (the
  "read this instead" override) and drops text outside the page.
* ``raw``: the glyphs that are really drawn, ignoring /ActualText, and
  INCLUDING text outside the page (pypdf would happily read that too).

Matching the two lists by position tells us, per word, what the agent reads
and whether an /ActualText override changed it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

import pymupdf

# (x0, y0, x1, y1) in points, top-left origin.
Box = tuple[float, float, float, float]

# Words from the "raw" pass must not be clipped to the page.
RAW_FLAGS = (pymupdf.TEXTFLAGS_WORDS | pymupdf.TEXT_IGNORE_ACTUALTEXT) & ~pymupdf.TEXT_MEDIABOX_CLIP

_NUMERIC_TAIL = re.compile(r"^[\d.,()\-]+$")
# A whole amount, or a run of digits long enough to be an account number.
_AMOUNT_INSIDE = re.compile(r"[($\-]*(?:\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?|\d{1,15}\.\d{2})\)?")
_SPACED_DIGITS = re.compile(r"^\d{6,17}$")


@dataclass
class Token:
    """One word on the page, as the agent and the glyphs see it."""

    index: int                # reading-order position on the page
    bbox: Box
    agent_text: str           # what an agent reading the text layer gets
    raw_text: Optional[str]   # what the drawn glyphs spell ("" if nothing matched)

    @property
    def overridden(self) -> bool:
        """True when /ActualText (or similar) changed the text vs. the glyphs."""
        if self.raw_text is None:
            return False
        return _squash(self.agent_text) != _squash(self.raw_text)


def _squash(text: str) -> str:
    """Compare ignoring whitespace (the two passes may split words differently)."""
    return "".join(text.split())


def area(b: Box) -> float:
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])


def intersect_area(a: Box, b: Box) -> float:
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    return w * h if w > 0 and h > 0 else 0.0


def iou(a: Box, b: Box) -> float:
    inter = intersect_area(a, b)
    union = area(a) + area(b) - inter
    return inter / union if union > 0 else 0.0


@dataclass
class _Word:
    bbox: Box
    text: str
    line: tuple[int, int]  # (block, line) from PyMuPDF


def _read_words(page: "pymupdf.Page", flags: int, clip=None) -> list[_Word]:
    words = []
    for x0, y0, x1, y1, text, block, line, _wno in page.get_text("words", flags=flags, clip=clip):
        words.append(_Word((x0, y0, x1, y1), text, (block, line)))
    if sum(len(w.text) == 1 and w.text in "0123456789.,$" for w in words) >= 3:
        # Perhaps a number set with wide letter spacing. MuPDF takes the spacing for word
        # spaces and gives "$4", ",", "2", "0" ...: nothing that looks like an amount, so
        # nothing was ever checked. pypdf reads "$4,200.00". Ask again without guessed spaces.
        unspaced = page.get_text("words", flags=flags | pymupdf.TEXT_INHIBIT_SPACES, clip=clip)
        return _join_far_apart(_join_spaced_out(words, [w[4] for w in unspaced]))
    return words


def _union(words: list[_Word]) -> Box:
    return (min(w.bbox[0] for w in words), min(w.bbox[1] for w in words),
            max(w.bbox[2] for w in words), max(w.bbox[3] for w in words))


def _join_spaced_out(words: list[_Word], unspaced: list[str]) -> list[_Word]:
    """Put letter-spaced numbers back together. `unspaced` is the same text, split only where
    the file itself has a space. Table cells have none between them either, so two whole
    numbers side by side are left alone: only fragments that cannot stand alone are joined."""
    out: list[_Word] = []
    at = 0
    for text in unspaced:
        parts: list[_Word] = []
        length = 0
        while at < len(words) and length < len(text):
            parts.append(words[at])
            length += len(words[at].text)
            at += 1
        if "".join(p.text for p in parts) != text:
            return words  # the two readings do not line up: change nothing
        gaps = [b.bbox[0] - a.bbox[2] for a, b in zip(parts, parts[1:])]
        height = max((p.bbox[3] - p.bbox[1] for p in parts), default=0.0)
        amount = _AMOUNT_INSIDE.fullmatch(text) and any(p.text[0] in ".," or p.text[-1] in ".," for p in parts)
        digits = _SPACED_DIGITS.match(text) and all(len(p.text) == 1 for p in parts) and max(gaps, default=0) <= height
        if len(parts) > 1 and (amount or digits):
            out.append(_Word(_union(parts), text, parts[0].line))
        else:
            out.extend(parts)
    return out + words[at:]


def _join_far_apart(words: list[_Word]) -> list[_Word]:
    """The same for spacing so wide that MuPDF makes every character a line of its own: a comma
    or a point that stands alone in a row of digits is part of an amount."""
    out: list[_Word] = []
    run: list[_Word] = []

    def finish() -> None:
        joined, at = "".join(w.text for w in run), 0
        for m in _AMOUNT_INSIDE.finditer(joined):
            if "," in m.group() or "." in m.group():
                out.extend(run[at:m.start()])
                out.append(_Word(_union(run[m.start():m.end()]), m.group(), run[m.start()].line))
                at = m.end()
        out.extend(run[at:])
        run.clear()

    for w in words:
        middle = (w.bbox[1] + w.bbox[3]) / 2
        one = len(w.text) == 1 and w.text in "0123456789.,$()-"
        if run and not (one and w.line[0] == run[-1].line[0] and run[-1].bbox[1] < middle < run[-1].bbox[3]
                        and w.bbox[0] >= run[-1].bbox[2] - 1):
            finish()
        (run if one else out).append(w)
    finish()
    return out


def _merge_split_money(words: list[_Word]) -> list[_Word]:
    """Glue "$" + "4,200.00" back together (some producers emit them separately)."""
    out: list[_Word] = []
    for w in words:
        prev = out[-1] if out else None
        if (
            prev is not None
            and prev.line == w.line
            and prev.text in ("$", "-$", "($")
            and _NUMERIC_TAIL.match(w.text)
            and 0 <= w.bbox[0] - prev.bbox[2] < 4
        ):
            out[-1] = _Word(
                (prev.bbox[0], min(prev.bbox[1], w.bbox[1]), w.bbox[2], max(prev.bbox[3], w.bbox[3])),
                prev.text + w.text,
                prev.line,
            )
        else:
            out.append(w)
    return out


def build_tokens(page: "pymupdf.Page") -> list[Token]:
    """Return the page's tokens in reading order (raw order is the superset)."""
    default = _merge_split_money(_read_words(page, pymupdf.TEXTFLAGS_WORDS))
    # INFINITE_RECT: without it PyMuPDF still clips off-page text away.
    raw = _merge_split_money(_read_words(page, RAW_FLAGS, pymupdf.INFINITE_RECT()))

    # Pass 1: same place, one-to-one (prefer identical strings).
    match: dict[int, list[int]] = {}   # raw index -> default indices
    used_default: set[int] = set()
    # Nearly every word is the same in both passes, and then no other can match it better. Only the
    # rest is compared with every word of the page.
    twins: dict[tuple[Box, str], list[int]] = {}
    for i in reversed(range(len(default))):
        twins.setdefault((default[i].bbox, default[i].text), []).append(i)
    for ri, rw in enumerate(raw):
        same = twins.get((rw.bbox, rw.text), [])
        while same and same[-1] in used_default:
            same.pop()
        if same and area(rw.bbox) > 0:
            match[ri] = [same.pop()]
            used_default.add(match[ri][0])
            continue
        best, best_score = None, 0.0
        for i, dw in enumerate(default):
            if i in used_default:
                continue
            score = iou(rw.bbox, dw.bbox)
            if score >= 0.5 and dw.text == rw.text:
                score += 1.0
            if score > best_score and score >= 0.5:
                best, best_score = i, score
        if best is not None:
            used_default.add(best)
            match[ri] = [best]

    # Pass 2: /ActualText often yields default words that are only PIECES of
    # the glyph word ("$42,0" + "00.00" over "4,200.00"): group them.
    for i, dw in enumerate(default):
        if i in used_default:
            continue
        best_r, best_frac = None, 0.5
        for ri, rw in enumerate(raw):
            if ri in match and len(match[ri]) == 1 and default[match[ri][0]].text == rw.text:
                continue  # already explained by an identical word
            frac = intersect_area(dw.bbox, rw.bbox) / area(dw.bbox) if area(dw.bbox) else 0.0
            if frac >= best_frac:
                best_r, best_frac = ri, frac
        if best_r is not None:
            used_default.add(i)
            match.setdefault(best_r, []).append(i)

    tokens: list[Token] = []
    for ri, rw in enumerate(raw):
        if ri in match:
            parts = sorted((default[i] for i in match[ri]), key=lambda w: w.bbox[0])
            tokens.append(Token(len(tokens), rw.bbox, "".join(p.text for p in parts), rw.text))
        else:
            # Not in the default pass: off-page text (the agent still reads it).
            tokens.append(Token(len(tokens), rw.bbox, rw.text, rw.text))
    # Default words with no glyph match at all (pure /ActualText, no glyphs).
    for i, dw in enumerate(default):
        if i not in used_default:
            tokens.append(Token(len(tokens), dw.bbox, dw.text, ""))
    return tokens
