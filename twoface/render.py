"""Render helpers shared by the API (page previews) and Layer 2 (token crops)."""

from __future__ import annotations

import pymupdf

# Memory guards for the 512 MB budget. Normal documents never get near them: a Letter
# page at 110 DPI is about 1.1 megapixels, and a padded 12 pt amount at 600 DPI is about
# 0.1 MP. Hostile uploads did. An 860-byte PDF with one 100 x 100 inch page needs a
# 121 MP (363 MB RGB) preview, and a single 600 pt "$42,000.00" needs an 80-180 MP
# crop. Both OOM-killed the container under `docker run --memory=512m`.
#
# A cap on pixels has to hold for every page size. MuPDF reports page boxes as the file
# gives them, up to about 7.8e18 points a side, and a whole-number DPI cannot go below 1.
# At 1 DPI a page 1,000,000 points square is still 193 MP (552 MB), and a page
# 20,000,000,000 points wide and 1 point high is a 278 MP strip. `render_capped` draws
# those with a scale smaller than 1 DPI instead, and keeps every side under MAX_SIDE_PIXELS.
MAX_PAGE_PIXELS = 2_500_000  # page previews (RGB, 7.5 MB): every paper size up to A3 and Tabloid fits at 110 DPI
MAX_CROP_PIXELS = 4_000_000  # Layer 2 crops: gray, but Tesseract makes several copies
MAX_SIDE_PIXELS = 30_000     # no picture is longer than this on a side: Tesseract stops at 32,767, JPEG at 65,500


def capped_dpi(rect: pymupdf.Rect, dpi: float, max_pixels: int) -> int:
    """`dpi`, lowered just enough that rendering `rect` stays under `max_pixels`.

    Pixel count grows with the square of the DPI, so we scale by the square root.
    Pages and text big enough to hit a cap still get plenty of pixels per glyph.
    """
    pixels = rect.width * rect.height * (dpi / 72) ** 2
    if pixels <= max_pixels:
        return int(dpi)
    return max(1, int(dpi * (max_pixels / pixels) ** 0.5))


def _fits(rect: pymupdf.Rect, zoom: float, max_pixels: int) -> bool:
    """Would `rect` at `zoom` (pixels per point) stay inside both caps?

    MuPDF rounds the left and top edge down and the right and bottom edge up to whole
    pixels, so each side can be up to 2 pixels longer than its exact length. That is nothing
    for a page, and everything for a strip a billion points long and a point high: its
    exact area is small, but it is never less than 1 pixel high.
    """
    w, h = rect.width * zoom + 2, rect.height * zoom + 2
    return w * h <= max_pixels and max(w, h) <= MAX_SIDE_PIXELS


def render_capped(page: "pymupdf.Page", dpi: int, max_pixels: int, *, clip: pymupdf.Rect | None = None,
                  gray: bool = False) -> tuple[pymupdf.Pixmap, float]:
    """Draw `page` (or only `clip`) at `dpi`, or with fewer pixels if that would be more than
    `max_pixels` or longer than MAX_SIDE_PIXELS. Returns the pixmap and the DPI it was drawn at.

    Whatever fits at a whole-number DPI is drawn exactly as `page.get_pixmap(dpi=...)` draws
    it, so normal pages and crops are unchanged. Only when even 1 DPI is too many pixels does
    this switch to a scale, and the DPI it returns is then a fraction below 1.
    """
    rect = page.rect if clip is None else clip
    how = {"clip": clip, "alpha": False, "colorspace": pymupdf.csGRAY if gray else pymupdf.csRGB}
    whole = capped_dpi(rect, dpi, max_pixels)
    while whole > 1 and not _fits(rect, whole / 72, max_pixels):
        whole -= 1  # the cap by area was too generous once the edges are rounded, or one side is too long
    if _fits(rect, whole / 72, max_pixels):
        return page.get_pixmap(dpi=whole, **how), whole
    # Solve (w z + 2)(h z + 2) = max_pixels for the scale z. Written this way round because
    # the textbook formula subtracts two nearly equal numbers when one side is huge.
    w, h, m = rect.width, rect.height, max(max_pixels - 4, 1)
    zoom = min(m / ((w + h) + ((w + h) ** 2 + w * h * m) ** 0.5), (MAX_SIDE_PIXELS - 2) / max(w, h))
    # A strip can be so thin that its short side is under a thousandth of a pixel at this
    # scale, which MuPDF rounds to no pixels at all. Give that side one pixel.
    across = pymupdf.Matrix(max(zoom, 1 / w), max(zoom, 1 / h))
    return page.get_pixmap(matrix=across, **how), zoom * 72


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
            return render_capped(page, dpi, MAX_PAGE_PIXELS)[0].tobytes("png")
    finally:
        free_pdf_cache()
