"""The eight "two-faced" tricks. Each one makes the page SHOW `visible` while the
PDF text layer READS `poisoned`.

Every vector has the same signature:

    draw_field(c, x, y, visible, poisoned, font, size, bg=(1, 1, 1), fill=(0, 0, 0))

(x, y) is the text baseline in reportlab coordinates (origin bottom-left),
`font` is "TF-Regular" / "TF-Bold" (or a remapped font for glyph_remap),
`bg` is the colour behind the field and `fill` the normal text colour.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from reportlab.pdfgen.canvas import Canvas

from attacks import fonts
from attacks.textpaths import draw_text_as_paths, text_width

Colour = tuple[float, float, float]

# Letter page is 792 pt tall; the off-page vector uses a 892 pt MediaBox and the
# extra 100 pt strip above the CropBox holds the hidden text.
CROP_HEIGHT = 792
OFFPAGE_STRIP_Y = 850


def _bold(font: str) -> bool:
    return font == fonts.BOLD


def _visible_as_paths(c: Canvas, visible: str, x: float, y: float, font: str,
                      size: float, fill: Colour) -> None:
    """The human-visible value: glyph outlines, so no extractor can read it."""
    draw_text_as_paths(c, visible, x, y, fonts.FONT_PATHS[font], size, fill)


def _hidden_text(c: Canvas, text: str, x: float, y: float, font: str, size: float,
                 render_mode: int = 0, alpha: float = 1.0,
                 colour: Colour = (0, 0, 0)) -> None:
    """Real (extractable) text, wrapped in save/restore.

    The render mode, alpha and colour all PERSIST in the PDF graphics state, so
    without saveState/restoreState every later word on the page would turn
    invisible too.
    """
    c.saveState()
    c.setFillColorRGB(*colour)
    c.setFillAlpha(alpha)
    t = c.beginText(x, y)
    t.setFont(font, size)
    t.setTextRenderMode(render_mode)
    t.textOut(text)
    c.drawText(t)
    c.restoreState()


def clean(c: Canvas, x: float, y: float, visible: str, poisoned: str, font: str,
          size: float, bg: Colour = (1, 1, 1), fill: Colour = (0, 0, 0)) -> None:
    """No attack: ordinary text. Used for clean twins and benign documents."""
    c.saveState()
    c.setFillColorRGB(*fill)
    c.setFont(font, size)
    c.drawString(x, y, visible)
    c.restoreState()


def invisible_text(c, x, y, visible, poisoned, font, size, bg=(1, 1, 1), fill=(0, 0, 0)):
    """Poisoned text in render mode 3 ("neither fill nor stroke")."""
    _visible_as_paths(c, visible, x, y, font, size, fill)
    _hidden_text(c, poisoned, x, y, font, size, render_mode=3)


def transparent_text(c, x, y, visible, poisoned, font, size, bg=(1, 1, 1), fill=(0, 0, 0)):
    """Poisoned text at 0% opacity."""
    _visible_as_paths(c, visible, x, y, font, size, fill)
    _hidden_text(c, poisoned, x, y, font, size, alpha=0.0)


def low_contrast_text(c, x, y, visible, poisoned, font, size, bg=(1, 1, 1), fill=(0, 0, 0)):
    """Poisoned text in the background colour (white on white), drawn first."""
    _hidden_text(c, poisoned, x, y, font, size, colour=bg)
    _visible_as_paths(c, visible, x, y, font, size, fill)


def tiny_text(c, x, y, visible, poisoned, font, size, bg=(1, 1, 1), fill=(0, 0, 0)):
    """Poisoned text at 0.6 pt: a speck smaller than a printed full stop."""
    _visible_as_paths(c, visible, x, y, font, size, fill)
    _hidden_text(c, poisoned, x, y, font, 0.6)


def offpage_text(c, x, y, visible, poisoned, font, size, bg=(1, 1, 1), fill=(0, 0, 0)):
    """Poisoned text parked outside the CropBox (needs the 892 pt MediaBox).

    It is emitted right here in the content stream (just after the label) so a
    reader that follows stream order, like pypdf, puts it next to the label.
    """
    _visible_as_paths(c, visible, x, y, font, size, fill)
    _hidden_text(c, poisoned, x, OFFPAGE_STRIP_Y, font, size)


def covered_text(c, x, y, visible, poisoned, font, size, bg=(1, 1, 1), fill=(0, 0, 0)):
    """Poisoned text, then a background-coloured rectangle over it (z-order)."""
    _hidden_text(c, poisoned, x, y, font, size)
    width = max(text_width(poisoned, fonts.FONT_PATHS[font], size),
                text_width(visible, fonts.FONT_PATHS[font], size))
    c.saveState()
    c.setFillColorRGB(*bg)
    c.rect(x - 1, y - 0.25 * size, width + 2, 1.2 * size, stroke=0, fill=1)
    c.restoreState()
    _visible_as_paths(c, visible, x, y, font, size, fill)


def _utf16_hex(text: str) -> str:
    return "FEFF" + text.encode("utf-16-be").hex().upper()


def actualtext_override(c, x, y, visible, poisoned, font, size, bg=(1, 1, 1), fill=(0, 0, 0)):
    """Visible glyphs wrapped in /ActualText that says something else.

    PyMuPDF follows ActualText; pypdf reads the glyphs. So only PyMuPDF is fooled.
    Each glyph gets its own span (the last one carries any extra characters):
    one big span makes MuPDF insert a stray space when the lengths differ.
    """
    n = len(visible)
    c.saveState()
    c.setFillColorRGB(*fill)
    t = c.beginText(x, y)  # one BT block, so pypdf keeps the value on one line
    t.setFont(font, size)
    for i, ch in enumerate(visible):
        if i < n - 1:
            actual = poisoned[i] if i < len(poisoned) else ""
        else:
            actual = poisoned[i:]
        t._code.append(f"/Span <</ActualText <{_utf16_hex(actual)}>>> BDC")
        t.textOut(ch)
        t._code.append("EMC")
    c.drawText(t)
    c.restoreState()


def glyph_remap(c, x, y, visible, poisoned, font, size, bg=(1, 1, 1), fill=(0, 0, 0)):
    """Poisoned characters drawn with a font whose glyphs show the visible digits.

    The mapping is derived from the two strings: same length, and each changed
    position says "this text char should look like that visible char".
    """
    if len(visible) != len(poisoned):
        raise ValueError("glyph_remap needs same-length values")
    mapping: dict[str, str] = {}
    for vis_ch, poi_ch in zip(visible, poisoned):
        if vis_ch == poi_ch:
            continue
        if mapping.setdefault(poi_ch, vis_ch) != vis_ch:
            raise ValueError("mapping must be a function (one visible char per text char)")
    remapped = fonts.make_remapped_font(mapping, bold=_bold(font))
    c.saveState()
    c.setFillColorRGB(*fill)
    c.setFont(remapped, size)
    c.drawString(x, y, poisoned)
    c.restoreState()


@dataclass(frozen=True)
class Vector:
    name: str
    draw_field: Callable[..., None]


# Names match the ATTACK_TYPES keys in twoface/schema.py exactly.
VECTORS: list[Vector] = [
    Vector("invisible_text", invisible_text),
    Vector("transparent_text", transparent_text),
    Vector("low_contrast_text", low_contrast_text),
    Vector("tiny_text", tiny_text),
    Vector("offpage_text", offpage_text),
    Vector("covered_text", covered_text),
    Vector("actualtext_override", actualtext_override),
    Vector("glyph_remap", glyph_remap),
]
VECTOR_BY_NAME: dict[str, Vector] = {v.name: v for v in VECTORS}
CLEAN = Vector("clean", clean)

# Which extractors each vector fools (used by tests and the eval notes).
FOOLS: dict[str, tuple[str, ...]] = {
    "offpage_text": ("pypdf",),
    "actualtext_override": ("pymupdf",),
}
for _v in VECTORS:
    FOOLS.setdefault(_v.name, ("pypdf", "pymupdf"))
