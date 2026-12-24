"""Entry point of the detector: verify_pdf(source) -> Report.

One page at a time (512 MB budget): tokens -> Layer 1 -> OCR crops -> reconcile,
then the page and what MuPDF decoded for it are released before the next one.

Env TWOFACE_LAYERS: 1, 2 and 3 separated by commas. "1" = structural only, "1,2" = + OCR,
"1,2,3" (default) = + vision. Layer 1 always runs and 3 brings 2 along, so "2" means "1,2".
Anything else is an error (SettingError): a typo must not switch a layer off quietly. So is
OCR switched on with no tesseract program to run.

A TWOFACE_VISION_PROVIDER we do not know is a SettingError too. A known provider with no key
leaves Layer 3 off: it is left out of layers_used, and vision_warning() says why.
"""

from __future__ import annotations

import os
import resource
import sys
import threading
import time
from typing import Callable, Optional, Union

import pymupdf

from . import layer3_vision
from .crops import is_own_label, on_scan, page_scan
from .errors import NotAPDF, PDFTooLarge, SettingError, TooManyPages
from .fields import dedupe_names, find_candidates
from .label_check import LabelToRead, check_labels, suspect_label
from .layer1_structural import analyze_page
from .layer2_numeric_ocr import (OcrBudget, _keep_tesseract_temp_files_findable, not_checked, read_candidate,
                                  reread, require_tesseract, unclear)
from .override_text import check_overrides
from .page_reading import PageReading
from .reconcile import reconcile_field
from .render import free_pdf_cache, is_mupdf_error
from .schema import FieldResult, Finding, PageInfo, Report, Verdict
from .tokens import Box, build_tokens, intersect_area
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


LAYERS = ("1", "2", "3")


def active_layers() -> set[str]:
    """The layers that TWOFACE_LAYERS asks for; all three when it is unset or empty.

    A value we do not know is an error. It used to be dropped: "12" (a missing comma) left
    no layer 2 in the set, so OCR never ran, and nothing said so.
    """
    raw = os.environ.get("TWOFACE_LAYERS", "")
    asked = {part.strip() for part in raw.split(",") if part.strip()}
    unknown = sorted(asked - set(LAYERS))
    if unknown:
        raise SettingError(f"TWOFACE_LAYERS={raw!r} is not understood ({', '.join(map(repr, unknown))}). "
                           'Use 1, 2 and 3 separated by commas, for example "1,2".')
    return asked or set(LAYERS)


def layers_in_use(use_vision: Optional[bool] = None) -> list[str]:
    """What a check runs right now, in the words of Report.layers_used.

    Layer 1 always runs. Layer 3 needs layer 2's crops, so asking for 3 brings 2 along, and
    3 itself runs only when a vision provider and its key are set. A layer that is asked for
    and cannot run is an error (SettingError), never a layer quietly left out. The exception
    is layer 3 without a key, which is optional: see vision_warning().
    """
    layers = active_layers()
    layer3_vision.chosen_provider()  # a mistyped name is an error even where layer 3 is off
    ocr = "2" in layers or "3" in layers
    if ocr:
        require_tesseract()
    vision = "3" in layers and use_vision is not False and layer3_vision.available()
    return ["layer1"] + (["layer2"] if ocr else []) + (["layer3"] if vision else [])


def vision_warning(use_vision: Optional[bool] = None) -> Optional[str]:
    """Why layer 3 is off although a vision provider was chosen, or None."""
    if use_vision is False or "3" not in active_layers():
        return None
    return layer3_vision.missing_key()


def _megabytes(ru_maxrss: int, platform: str) -> float:
    """getrusage's peak in megabytes. Linux counts it in kilobytes and macOS in bytes; read as
    kilobytes everywhere, a Mac reported 1024 times too much."""
    return ru_maxrss / (1024.0 * 1024.0 if platform == "darwin" else 1024.0)


def _peak_rss_mb() -> float:
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss + resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    return round(_megabytes(peak, sys.platform), 1)


def _disagrees(cand, ocr) -> bool:
    from .fields import normalize
    return normalize(cand.kind, ocr.value, cand.masked) != cand.agent_norm


def _image_boxes(page: "pymupdf.Page") -> list[Box]:
    """Bounding boxes of raster images on the page (scans, photos, logos)."""
    return [tuple(r) for kind, r in page.get_bboxlog() if kind == "fill-image"]  # type: ignore[misc]


def _over_image(bbox: Box, images: list[Box]) -> bool:
    """True when the token sits on a picture, e.g. a searchable scan's OCR layer."""
    a = max((bbox[2] - bbox[0]) * (bbox[3] - bbox[1]), 1e-6)
    return any(intersect_area(bbox, ib) >= 0.8 * a for ib in images)


def _to_display(page: "pymupdf.Page", bbox: Box) -> tuple[float, float, float, float]:
    r = (pymupdf.Rect(*bbox) * page.rotation_matrix).normalize()
    return (float(r.x0), float(r.y0), float(r.x1), float(r.y1))


# One document at a time, whoever calls. PyMuPDF is not thread-safe, and two documents at once
# do not fit in 512 MB. twoface/api.py holds its own lock around more than this call (the
# upload and the previews too), always taken before this one. The MCP server and @guard had
# none, and an MCP server runs each tool call on its own worker thread. The turn includes
# Layer 3's network call: letting go there would let a second document in beside an open one.
# It does not survive os.fork(): a child forked while another thread is checking can never
# take it. Nothing here forks (the upload sandbox and Tesseract are started as new programs).
_one_document = threading.RLock()


def verify_pdf(
    source: PdfSource,
    *,
    filename: Optional[str] = None,
    use_vision: Optional[bool] = None,
    max_pages: int = 5,
    max_bytes: int = 5 * 1024 * 1024,
) -> Report:
    with _one_document:  # the wait is not counted in the report's timings
        return _verify(source, filename, use_vision, max_pages, max_bytes)


def _verify(source: PdfSource, filename: Optional[str], use_vision: Optional[bool],
            max_pages: int, max_bytes: int) -> Report:
    t_start = time.perf_counter()
    used = layers_in_use(use_vision)  # first: a wrong setting is reported whatever the file is
    run_ocr, vision_on = "layer2" in used, "layer3" in used
    data, path_name = _load(source, max_bytes)
    doc = _open(data)
    try:
        if doc.page_count > max_pages:
            raise TooManyPages(f"PDF has {doc.page_count} pages (max {max_pages})")
        reading = PageReading(doc) if doc.page_count else None  # this can correct the page count
        if reading is None or doc.page_count == 0:
            raise NotAPDF("PDF has no pages")

        timings = {"tokens": 0.0, "layer1": 0.0, "layer2": 0.0, "layer3": 0.0}
        vision_hangs = False  # the provider let one question run into the timeout

        def timed_vision(png: bytes, kind: str) -> Optional[str]:
            nonlocal vision_hangs
            if vision_hangs:
                return None
            t = time.perf_counter()
            try:
                answer = layer3_vision.read_value(png, kind)
            finally:
                took = time.perf_counter() - t
                timings["layer3"] += took * 1000
            # One timeout is enough. Waiting it out again for every disputed number took longer
            # than an upload may take, and the whole check was lost with it.
            vision_hangs = answer is None and took >= layer3_vision.TIMEOUT
            return answer

        vision: Optional[Callable[[bytes, str], Optional[str]]] = timed_vision if vision_on else None

        if run_ocr:
            _keep_tesseract_temp_files_findable()  # TMPDIR may have changed since the import (macOS)
        budget = OcrBudget()  # what this document may spend on OCR, over all its pages
        unchecked = 0
        pages: list[PageInfo] = []
        fields: list[FieldResult] = []
        findings: list[Finding] = []
        override_numbers: list[str] = []  # only in /ActualText, and not seen on the page
        borrowed: list[str] = []  # off the page, and only another label's printed number is like it
        labels: list[LabelToRead] = []  # labels to compare with the page, once every number is read
        ocr_errors = 0  # fields where Tesseract was missing or crashed
        unread: list[int] = []  # pages that were not read completely: never PASS
        for index in range(doc.page_count):
            reading.start()  # before the page is loaded: MuPDF can already warn about it then
            page = doc[index]
            r = page.rect
            pages.append(PageInfo(index=page.number, width=float(r.width), height=float(r.height)))
            # Text coordinates are for the unrotated page; this is the visible area in them.
            vr = (r * page.derotation_matrix).normalize() if page.rotation else r
            visible: Box = (vr.x0, vr.y0, vr.x1, vr.y1)
            t = time.perf_counter()
            if not reading.may_be_read(page):  # it could cost any amount of time to read or draw
                unread.append(page.number)
                free_pdf_cache()
                timings["tokens"] += (time.perf_counter() - t) * 1000
                continue
            tokens = build_tokens(page)
            if not reading.complete():
                unread.append(page.number)
            timings["tokens"] += (time.perf_counter() - t) * 1000

            t = time.perf_counter()
            page_findings = analyze_page(page, doc, tokens, visible)
            cands = find_candidates(tokens, visible)
            images = _image_boxes(page)
            timings["layer1"] += (time.perf_counter() - t) * 1000

            page_fields: list[FieldResult] = []
            scan = page_scan(page, visible)
            for i, cand in enumerate(cands):
                ocr = None
                if run_ocr:
                    t = time.perf_counter()
                    if budget.spent:
                        ocr = not_checked()  # no crop is even drawn for it
                    else:
                        ocr = read_candidate(page, cand, budget)
                        if ocr.source == "label" and not _disagrees(cand, ocr) and not is_own_label(cand, tokens):
                            ocr = unclear()  # the number is another label's
                            borrowed.append(cand.token.agent_text)
                        if not ocr.skipped and (ocr.value is None or _disagrees(cand, ocr)):
                            ocr = reread(page, cand, ocr, budget)  # try harder before accusing anyone
                    unchecked += ocr.skipped
                    ocr_errors += ocr.error
                    timings["layer2"] += (time.perf_counter() - t) * 1000
                box = cand.token.bbox
                result = reconcile_field(cand, page.number, f"p{page.number}-f{i}", page_findings,
                                         ocr, vision, over_image=_over_image(box, images), on_scan=on_scan(box, scan))
                label = suspect_label(len(fields) + i, cand, result, tokens, page_findings, scan) if run_ocr else None
                if label:
                    labels.append(label)
                page_fields.append(result)
            t = time.perf_counter()
            override_numbers += check_overrides(page, page_fields, run_ocr)
            timings["layer1"] += (time.perf_counter() - t) * 1000
            # Report boxes in the displayed page's coordinates, so a UI overlay lines up.
            if page.rotation:
                for f in page_fields:
                    f.bbox = _to_display(page, f.bbox)
                for fd in page_findings:
                    fd.bbox = _to_display(page, fd.bbox)
            fields.extend(page_fields)
            findings.extend(page_findings)
            free_pdf_cache()  # so a document never holds the decoded pictures of more than one page

        t = time.perf_counter()
        check_labels(doc, labels, fields, budget)
        timings["layer2"] += (time.perf_counter() - t) * 1000

        for f, n in zip(fields, dedupe_names([f.name for f in fields], [not f.label for f in fields])):
            f.name = n
        unread = sorted({*unread, *reading.unread_in_tree(doc.page_count)})
        verdict, risk, summary, safe = decide(fields, findings, unchecked, ocr_errors=ocr_errors, ocr_ran=run_ocr,
                                              unread_pages=unread)
        # Whatever words stand before these numbers: the file wrote those too, so a label that sounds
        # unimportant is no reason to let one through.
        if borrowed and verdict == Verdict.PASS:
            verdict, risk = Verdict.REVIEW, max(risk, 60)
            summary = (f"REVIEW: the text an agent reads holds {borrowed[0]} outside the visible page. "
                       "The page shows that number only next to another label.")
        if override_numbers and verdict == Verdict.PASS:
            verdict, risk = Verdict.REVIEW, max(risk, 60)
            summary = (f"REVIEW: the text an agent reads holds {override_numbers[0]}"
                       f"{f' and {len(override_numbers) - 1} more' if len(override_numbers) > 1 else ''}, "
                       "put there by /ActualText. The characters drawn on the page do not say it.")
        timings["total"] = (time.perf_counter() - t_start) * 1000
        return Report(
            filename=filename or path_name or "upload.pdf",
            verdict=verdict, risk=risk, summary=summary, pages=pages, fields=fields, findings=findings,
            safe_values=safe, layers_used=used,
            timings_ms={k: round(v, 1) for k, v in timings.items()}, peak_rss_mb=_peak_rss_mb(),
        )
    except Exception as exc:
        if is_mupdf_error(exc):  # the file opened, but MuPDF could not get through its pages
            raise NotAPDF("That PDF could not be read.") from exc
        raise
    finally:
        doc.close()
        free_pdf_cache()  # closing the document does not empty MuPDF's store
