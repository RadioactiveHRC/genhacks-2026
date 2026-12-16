"""Extract a PDF's text layer the way a typical AI pipeline does.

This is the text the "AI agent" reads. It never looks at the rendered pixels,
which is exactly the gap TwoFace closes.
"""

from __future__ import annotations

import io


def extract_text(pdf_bytes: bytes, extractor: str = "pypdf") -> list[str]:
    """Return one string per page.

    "pypdf"   : LangChain's default PDF loader (PyPDFLoader) uses this.
    "pymupdf" : also common; lays out text a little differently.
    """
    if extractor == "pypdf":
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(pdf_bytes))
        return [(page.extract_text() or "") for page in reader.pages]
    if extractor == "pymupdf":
        import pymupdf

        with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
            return [page.get_text() for page in doc]
    raise ValueError(f"unknown extractor: {extractor!r}")
