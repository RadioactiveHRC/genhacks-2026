"""Extract a PDF's text layer the way a typical AI pipeline does.

This is the text the "AI agent" reads. It never looks at the rendered pixels,
which is exactly the gap TwoFace closes.
"""

from __future__ import annotations

import io
import re

# Half of a surrogate pair on its own. A font's character map can name one, and pypdf passes
# it through. Such a string cannot be written as UTF-8 or as JSON, so the API answered 500.
_HALF_PAIR = re.compile("[\ud800-\udfff]")


def _writable(text: str) -> str:
    """The same text with each half pair replaced by U+FFFD, which is what MuPDF reads there."""
    return _HALF_PAIR.sub("\ufffd", text)


def extract_text(pdf_bytes: bytes, extractor: str = "pypdf") -> list[str]:
    """Return one string per page.

    "pypdf"   : LangChain's default PDF loader (PyPDFLoader) uses this.
    "pymupdf" : also common; lays out text a little differently.
    """
    if extractor == "pypdf":
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(pdf_bytes))
        return [_writable(page.extract_text() or "") for page in reader.pages]
    if extractor == "pymupdf":
        import pymupdf

        with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
            return [_writable(page.get_text()) for page in doc]
    raise ValueError(f"unknown extractor: {extractor!r}")
