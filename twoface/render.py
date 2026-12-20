"""Render helpers shared by the API (page previews) and Layer 2 (token crops)."""

from __future__ import annotations

import pymupdf

# Memory guards for the 512 MB budget. Normal documents never get near them: a Letter
# page at 110 DPI is about 1.1 megapixels, and a padded 12 pt amount at 600 DPI is about
# 0.1 MP. Hostile uploads did. An 860-byte PDF with one 100 x 100 inch page needs a
# 121 MP (363 MB RGB) preview, and a single 600 pt "$42,000.00" needs an 80-180 MP
# crop. Both OOM-killed the container under `docker run --memory=512m`.
MAX_PAGE_PIXELS = 8_000_000  # page previews: RGB, so at most ~24 MB per page
MAX_CROP_PIXELS = 4_000_000  # Layer 2 crops: gray, but Tesseract makes several copies


def capped_dpi(rect: pymupdf.Rect, dpi: float, max_pixels: int) -> int:
    """`dpi`, lowered just enough that rendering `rect` stays under `max_pixels`.

    Pixel count grows with the square of the DPI, so we scale by the square root.
    Pages and text big enough to hit a cap still get plenty of pixels per glyph.
    """
    pixels = rect.width * rect.height * (dpi / 72) ** 2
    if pixels <= max_pixels:
        return int(dpi)
    return max(1, int(dpi * (max_pixels / pixels) ** 0.5))


def render_page_png(pdf_bytes: bytes, index: int, dpi: int = 110) -> bytes:
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        page = doc[index]
        return page.get_pixmap(dpi=capped_dpi(page.rect, dpi, MAX_PAGE_PIXELS), alpha=False).tobytes("png")
