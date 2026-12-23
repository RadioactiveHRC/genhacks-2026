"""Draw text as vector outlines, so it LOOKS like text but is not extractable.

Why: an attacker who wants the *visible* number to be invisible to text
extraction draws its glyph shapes as plain vector paths. A human sees "$4,200.00";
pypdf / PyMuPDF see nothing there, so only the attacker's hidden text is read.
"""

from __future__ import annotations

from functools import lru_cache

from fontTools.pens.basePen import BasePen
from fontTools.ttLib import TTFont
from reportlab.pdfgen.canvas import Canvas

from attacks.fonts import FONT_LOCK


@lru_cache(maxsize=8)
def _load_font(font_path: str) -> TTFont:
    """Open a TTF once; opening is slow and we call this per glyph.

    Every thread gets the SAME object, and fontTools reads each table the first time it is
    asked for: a second thread that asks during that read gets a half-read table (KeyError,
    AttributeError). So callers hold FONT_LOCK for as long as they use the font.
    """
    return TTFont(font_path)


class _ReportlabPen(BasePen):
    """Pen that replays glyph outlines onto a reportlab path.

    BasePen turns quadratic curves (TrueType) into cubic ones for us, so we only
    implement moveTo / lineTo / curveTo / closePath.
    """

    def __init__(self, glyph_set, path, x: float, y: float, scale: float) -> None:
        super().__init__(glyph_set)
        self.path, self.x, self.y, self.scale = path, x, y, scale

    def _pt(self, pt: tuple[float, float]) -> tuple[float, float]:
        # Font units -> PDF points, then move to where the glyph should sit.
        return (self.x + pt[0] * self.scale, self.y + pt[1] * self.scale)

    def _moveTo(self, pt):
        self.path.moveTo(*self._pt(pt))

    def _lineTo(self, pt):
        self.path.lineTo(*self._pt(pt))

    def _curveToOne(self, p1, p2, p3):
        self.path.curveTo(*self._pt(p1), *self._pt(p2), *self._pt(p3))

    def _closePath(self):
        self.path.close()


def _glyph_name(font: TTFont, ch: str) -> str:
    cmap = font.getBestCmap()
    return cmap.get(ord(ch), ".notdef")


def text_width(text: str, font_path: str, size: float) -> float:
    """Width in points of `text`, using plain advance widths (no kerning)."""
    with FONT_LOCK:
        font = _load_font(font_path)
        scale = size / font["head"].unitsPerEm
        hmtx = font["hmtx"]
        return sum(hmtx[_glyph_name(font, ch)][0] for ch in text) * scale


def draw_text_as_paths(
    c: Canvas,
    text: str,
    x: float,
    y: float,
    font_path: str,
    size: float,
    fill: tuple[float, float, float] = (0, 0, 0),
) -> None:
    """Draw `text` at baseline (x, y) as filled glyph outlines."""
    path = c.beginPath()  # belongs to this canvas only, so it needs no lock
    with FONT_LOCK:
        font = _load_font(font_path)
        glyph_set = font.getGlyphSet()
        scale = size / font["head"].unitsPerEm
        hmtx = font["hmtx"]
        pen_x = x
        for ch in text:
            name = _glyph_name(font, ch)
            glyph_set[name].draw(_ReportlabPen(glyph_set, path, pen_x, y, scale))
            pen_x += hmtx[name][0] * scale  # advance to the next glyph
    c.saveState()  # keep our colour change from leaking into later drawing
    c.setFillColorRGB(*fill)
    c.drawPath(path, stroke=0, fill=1, fillMode=1)  # 1 = non-zero winding (TrueType)
    c.restoreState()
