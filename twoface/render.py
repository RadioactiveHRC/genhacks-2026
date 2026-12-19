"""Render one page to PNG (the API uses this for the forensic overlay)."""

from __future__ import annotations

import pymupdf


def render_page_png(pdf_bytes: bytes, index: int, dpi: int = 110) -> bytes:
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        return doc[index].get_pixmap(dpi=dpi, alpha=False).tobytes("png")
