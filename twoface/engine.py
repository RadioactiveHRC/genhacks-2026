"""Entry point of the detector. STUB: Agent A (engine) replaces this body.

Contract (do not change the signature):
    verify_pdf(source, *, filename=None, use_vision=None, max_pages=5,
               max_bytes=5*1024*1024) -> Report
- source: a file path or the PDF's bytes.
- use_vision: None = use Layer 3 only if a vision API key is configured.
- Raises PDFTooLarge / TooManyPages / NotAPDF for bad input.
- Processes one page at a time (512 MB RAM budget).
"""

from __future__ import annotations

import os
from typing import Optional, Union

from .schema import Report

PdfSource = Union[str, "os.PathLike[str]", bytes]


def verify_pdf(
    source: PdfSource,
    *,
    filename: Optional[str] = None,
    use_vision: Optional[bool] = None,
    max_pages: int = 5,
    max_bytes: int = 5 * 1024 * 1024,
) -> Report:
    raise NotImplementedError("engine not built yet; the API serves fixtures/reports/*.json in mock mode")
