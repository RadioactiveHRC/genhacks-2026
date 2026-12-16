"""Shared helpers for the attack tests."""

from __future__ import annotations

import io
import re

import pymupdf
import pypdf
import pytesseract


def read_pypdf(pdf: bytes) -> str:
    return "\n".join(p.extract_text() or "" for p in pypdf.PdfReader(io.BytesIO(pdf)).pages)


def read_pymupdf(pdf: bytes) -> str:
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        return "\n".join(page.get_text() for page in doc)


EXTRACTORS = {"pypdf": read_pypdf, "pymupdf": read_pymupdf}


def digits(s: str) -> str:
    return re.sub(r"[^0-9.]", "", s)


def ocr_value_after_label(pdf: bytes, label: str) -> str:
    """OCR the region to the right of a printed label, the way the detector does:
    400 DPI grayscale crop, one line (psm 7), digits/money characters only."""
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        page = doc[0]
        hit = page.search_for(label)[0]
        clip = pymupdf.Rect(hit.x1 + 2, hit.y0 - 3, page.rect.x1 - 20, hit.y1 + 3)
        pix = page.get_pixmap(dpi=400, clip=clip, colorspace=pymupdf.csGRAY)
        img = pix.pil_image() if hasattr(pix, "pil_image") else None
        if img is None:
            from PIL import Image
            img = Image.frombytes("L", (pix.width, pix.height), pix.samples)
    return pytesseract.image_to_string(
        img, config="--psm 7 -c tessedit_char_whitelist=0123456789$,.-/").strip()
