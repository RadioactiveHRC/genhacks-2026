"""Entry point of the detector: verify_pdf(source) -> Report.

One page at a time (512 MB budget): tokens -> Layer 1 -> OCR crops -> reconcile,
then the page is released before the next one.

Env TWOFACE_LAYERS: "1" = structural only, "1,2" = + OCR, "1,2,3" (default) = + vision.
"""

from __future__ import annotations

import os
import resource
import time
from typing import Callable, Optional, Union

import pymupdf

from . import layer3_vision
from .errors import NotAPDF, PDFTooLarge, TooManyPages
from .fields import dedupe_names, find_candidates
from .layer1_structural import analyze_page
from .layer2_numeric_ocr import read_candidate
from .reconcile import reconcile_field
from .schema import FieldResult, Finding, PageInfo, Report
from .tokens import build_tokens
from .verdict import decide

PdfSource = Union[str, "os.PathLike[str]", bytes]


def _load(source: PdfSource, max_bytes: int) -> tuple[bytes, Optional[str]]:
    if isinstance(source, (bytes, bytearray)):
        data, name = bytes(source), None
    else:
        path = os.fspath(source)
        try:
            if os.path.getsize(path) > max_bytes:
                raise PDFTooLarge(f"PDF is larger than {max_bytes} bytes")
            with open(path, "rb") as fh:
                data = fh.read()
        except OSError as e:
            raise NotAPDF(f"cannot read file: {e}") from e
        name = os.path.basename(path)
    if len(data) > max_bytes:
        raise PDFTooLarge(f"PDF is larger than {max_bytes} bytes")
    return data, name


def _open(data: bytes) -> "pymupdf.Document":
    if b"%PDF" not in data[:1024]:
        raise NotAPDF("missing %PDF header")
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception as e:
        raise NotAPDF(f"cannot open as PDF: {e}") from e
    if doc.needs_pass or doc.is_encrypted:
        doc.close()
        raise NotAPDF("encrypted PDFs are not supported")
    return doc


def _layers() -> set[str]:
    raw = os.environ.get("TWOFACE_LAYERS", "1,2,3")
    return {p.strip() for p in raw.split(",") if p.strip()} or {"1", "2", "3"}


def _peak_rss_mb() -> float:
    kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss + resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    return round(kb / 1024.0, 1)  # Linux reports KB


def verify_pdf(
    source: PdfSource,
    *,
    filename: Optional[str] = None,
    use_vision: Optional[bool] = None,
    max_pages: int = 5,
    max_bytes: int = 5 * 1024 * 1024,
) -> Report:
    t_start = time.perf_counter()
    data, path_name = _load(source, max_bytes)
    doc = _open(data)
    try:
        if doc.page_count > max_pages:
            raise TooManyPages(f"PDF has {doc.page_count} pages (max {max_pages})")
        if doc.page_count == 0:
            raise NotAPDF("PDF has no pages")

        layers = _layers()
        run_ocr = "2" in layers or "3" in layers
        vision_on = "3" in layers and use_vision is not False and layer3_vision.available()
        timings = {"tokens": 0.0, "layer1": 0.0, "layer2": 0.0, "layer3": 0.0}

        def timed_vision(png: bytes, kind: str) -> Optional[str]:
            t = time.perf_counter()
            try:
                return layer3_vision.read_value(png, kind)
            finally:
                timings["layer3"] += (time.perf_counter() - t) * 1000

        vision: Optional[Callable[[bytes, str], Optional[str]]] = timed_vision if vision_on else None

        pages: list[PageInfo] = []
        fields: list[FieldResult] = []
        findings: list[Finding] = []
        for page in doc:  # lazily loads one page at a time
            r = page.rect
            pages.append(PageInfo(index=page.number, width=float(r.width), height=float(r.height)))
            t = time.perf_counter()
            tokens = build_tokens(page)
            timings["tokens"] += (time.perf_counter() - t) * 1000

            t = time.perf_counter()
            page_findings = analyze_page(page, doc, tokens)
            cands = find_candidates(tokens, (r.x0, r.y0, r.x1, r.y1))
            timings["layer1"] += (time.perf_counter() - t) * 1000
            findings.extend(page_findings)

            for i, cand in enumerate(cands):
                ocr = None
                if run_ocr:
                    t = time.perf_counter()
                    ocr = read_candidate(page, cand)
                    timings["layer2"] += (time.perf_counter() - t) * 1000
                fields.append(reconcile_field(cand, page.number, f"p{page.number}-f{i}", page_findings, ocr, vision))

        for f, n in zip(fields, dedupe_names([f.name for f in fields])):
            f.name = n
        verdict, risk, summary, safe = decide(fields, findings)
        used = ["layer1"] + (["layer2"] if run_ocr else []) + (["layer3"] if vision_on else [])
        timings["total"] = (time.perf_counter() - t_start) * 1000
        return Report(
            filename=filename or path_name or "upload.pdf",
            verdict=verdict, risk=risk, summary=summary, pages=pages, fields=fields, findings=findings,
            safe_values=safe, layers_used=used,
            timings_ms={k: round(v, 1) for k, v in timings.items()}, peak_rss_mb=_peak_rss_mb(),
        )
    finally:
        doc.close()
