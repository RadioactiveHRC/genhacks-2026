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


def is_mupdf_error(exc: BaseException) -> bool:
    """Did MuPDF itself give up on the document (a damaged page tree, nesting too deep, a
    page of no size)? PyMuPDF raises these as FzError..., or as RuntimeError("code=N: ...").
    They are the file's fault. Any other error is ours and must stay an error."""
    return isinstance(exc, pymupdf.mupdf.FzErrorBase) or (isinstance(exc, RuntimeError) and str(exc).startswith("code="))


def free_pdf_cache() -> None:
    """Empty MuPDF's store: its cache of decoded pictures, fonts and other page resources.

    MuPDF keeps what it decodes for the whole process, up to 256 MB, and closing the
    document gives back only part of it. A Letter scan at 300 DPI is 25 MB once decoded, so
    each big upload left the server a little fatter: at `docker run --memory=512m` it was
    killed after about a dozen 5 MB uploads. PyMuPDF has no setting for a smaller store, so
    we empty it after each page and each document.

    The price: a font or logo that several pages share is loaded again for each page. That
    is a few milliseconds a page for an ordinary font, and it reached 0.3 s over five pages
    that shared one large font. (The one thing documents share is the colour conversion
    MuPDF sets up for a pair of colour profiles; building it again costs about 2 ms a page
    for gray text and about 12 ms a page that uses CMYK.)

    Call it while no other thread is using PyMuPDF (the API holds its PDF lock).
    """
    pymupdf.TOOLS.store_shrink(100)


def render_page_png(pdf_bytes: bytes, index: int, dpi: int = 110) -> bytes:
    try:
        with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
            page = doc[index]
            return page.get_pixmap(dpi=capped_dpi(page.rect, dpi, MAX_PAGE_PIXELS), alpha=False).tobytes("png")
    finally:
        free_pdf_cache()
