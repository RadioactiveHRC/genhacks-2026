"""HTTP API for TwoFace (routes and shapes are fixed by docs/API.md).

Run:  uvicorn twoface.api:app --port 8000

Mock mode: while the real engine is unfinished (or TWOFACE_MOCK=1) scenario routes
serve fixtures/reports/<id>.json and a placeholder page, so the UI can be built.
"""

from __future__ import annotations

import base64
import json
import os
import threading
from pathlib import Path
from typing import Any, Optional

import pymupdf
from fastapi import FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response

from agents import guarded
from agents.base import AP_AGENT, UNDERWRITER
from agents.extract import extract_text
from attacks.scenarios import SCENARIOS, scenario_pdf
from twoface import __version__, verify_pdf
from twoface.errors import NotAPDF, PDFTooLarge, TooManyPages, TwoFaceError
from twoface.render import MAX_PAGE_PIXELS, capped_dpi
from twoface.schema import Report, Verdict

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures" / "reports"
BENCHMARK = ROOT / "eval" / "results" / "summary.json"
WEB_DIST = ROOT / "web" / "dist"

MAX_BYTES = 5 * 1024 * 1024
MAX_PAGES = 5
RENDER_DPI = 110
# A multipart body is a little bigger than the file inside it.
_MULTIPART_SLACK = 256 * 1024

app = FastAPI(title="TwoFace", version=__version__,
              description="Catch financial PDFs where the AI agent reads different numbers than a human sees.")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# Scenario results are deterministic, so we compute them once.
_verify_cache: dict[str, dict] = {}
_agent_cache: dict[tuple[str, bool], dict] = {}
_pdf_cache: dict[str, bytes] = {}
# PyMuPDF is not thread-safe, and one PDF at a time keeps us inside 512 MB.
_pdf_lock = threading.RLock()


# --------------------------------------------------------------------------- errors


@app.exception_handler(TwoFaceError)
async def _twoface_error(_: Request, exc: TwoFaceError) -> JSONResponse:
    status = 413 if isinstance(exc, PDFTooLarge) else 422
    return JSONResponse({"detail": str(exc) or exc.__class__.__name__}, status_code=status)


# --------------------------------------------------------------------------- mock mode


def _forced_mock() -> bool:
    return os.environ.get("TWOFACE_MOCK", "").strip().lower() in ("1", "true", "yes", "on")


_engine_ok = False  # once the real engine works we stop probing


def _engine_available() -> bool:
    """True if verify_pdf and scenario_pdf are implemented (not the NotImplementedError stubs)."""
    global _engine_ok
    if _engine_ok:
        return True
    try:
        with _pdf_lock:
            scenario_pdf(SCENARIOS[0]["id"])
            verify_pdf(b"%PDF-1.4")
    except NotImplementedError:
        return False
    except Exception:  # noqa: BLE001 - any other error means the real code ran
        pass
    _engine_ok = True
    return True


def _mock_mode() -> bool:
    return _forced_mock() or not _engine_available()


def _load_fixture(scenario_id: str) -> Report:
    path = FIXTURES / f"{scenario_id}.json"
    if not path.exists():
        raise HTTPException(404, f"no fixture for scenario {scenario_id!r}")
    return Report.model_validate(json.loads(path.read_text()))


def _mock_agent_text(report: Report) -> str:
    """The text layer an agent would read in the fixture world: 'Label: agent value' lines."""
    ordered = sorted(report.fields, key=lambda f: (f.page, f.bbox[1], f.bbox[0]))
    lines = [f"{f.label or f.name}: {f.agent_reads}" for f in ordered]
    # The benign fixture has no payee account; add one so the mock AP agent can pay it.
    if any(f.name == "total_due" for f in ordered) and not any("account" in f.name for f in ordered):
        lines.append("Account Number: 990055501234")
    return "\n".join(lines)


def _mock_pdf(report: Report) -> bytes:
    """A small generated PDF that SHOWS the human-visible values at the fixture's bbox positions."""
    doc = pymupdf.open()
    for p in report.pages:
        page = doc.new_page(width=p.width, height=p.height)
        page.insert_text((72, 60), report.filename.replace(".pdf", "").replace("-", " ").upper(), fontsize=18)
        page.insert_text((72, p.height - 40), "mock page (engine not connected: placeholder rendering)",
                         fontsize=9, color=(0.5, 0.5, 0.5))
        for f in report.fields:
            if f.page != p.index or f.human_sees is None:
                continue
            x0, y0, _, y1 = f.bbox
            page.insert_text((72, y1 - 3), f"{f.label}", fontsize=10, color=(0.35, 0.35, 0.35))
            page.insert_text((x0, y1 - 3), f.human_sees, fontsize=10)
    data = doc.tobytes()
    doc.close()
    return data


# --------------------------------------------------------------------------- rendering


def _render_pages(pdf_bytes: bytes) -> list[dict]:
    """Render each page to a PNG data URL, one page at a time (low memory)."""
    pages: list[dict] = []
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        for i, page in enumerate(doc):
            # A giant page gets a smaller preview; the overlay is placed in page points, so it still lines up.
            dpi = capped_dpi(page.rect, RENDER_DPI, MAX_PAGE_PIXELS)
            pix = page.get_pixmap(dpi=dpi, alpha=False)
            png = pix.tobytes("png")
            pages.append({
                "index": i,
                "width": float(page.rect.width),
                "height": float(page.rect.height),
                "dpi": dpi,
                "image": "data:image/png;base64," + base64.b64encode(png).decode(),
            })
            pix = None  # free the pixmap before the next page
    return pages


def _check_pdf(pdf_bytes: bytes) -> None:
    """Our own cheap validation so bad uploads get a clean 422 in every mode."""
    if len(pdf_bytes) > MAX_BYTES:
        raise PDFTooLarge("File is larger than 5 MB.")
    if b"%PDF" not in pdf_bytes[:1024]:
        raise NotAPDF("That file is not a PDF.")
    try:
        with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
            if doc.needs_pass:
                raise NotAPDF("That PDF is password protected.")
            count = doc.page_count
    except NotAPDF:
        raise
    except Exception as exc:  # noqa: BLE001
        raise NotAPDF("That file could not be opened as a PDF.") from exc
    if count == 0:
        raise NotAPDF("That PDF has no pages.")
    if count > MAX_PAGES:
        raise TooManyPages(f"PDF has {count} pages; the limit is {MAX_PAGES}.")


def _read_upload(request: Request, file: UploadFile) -> bytes:
    """Read an upload, enforcing the 5 MB cap by header AND by real byte count."""
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_BYTES + _MULTIPART_SLACK:
        raise PDFTooLarge("File is larger than 5 MB.")
    data = file.file.read(MAX_BYTES + 1)  # never read more than the cap + 1 byte
    if len(data) > MAX_BYTES:
        raise PDFTooLarge("File is larger than 5 MB.")
    return data


# --------------------------------------------------------------------------- verify helpers


def _build_response(report: Report, pdf_bytes: bytes, agent_text: list[str], mock: bool) -> dict:
    out: dict[str, Any] = {
        "report": json.loads(report.model_dump_json()),
        "pages": _render_pages(pdf_bytes),
        "agent_text": agent_text,
        "extractor": "pypdf",
    }
    if mock:
        out["mock"] = True  # additive flag so the UI can say "sample data"
    return out


def _unanalyzed_report(filename: str, pdf_bytes: bytes) -> Report:
    """Mock-mode report for an upload: honest 'we did not analyze this'."""
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        pages = [{"index": i, "width": p.rect.width, "height": p.rect.height} for i, p in enumerate(doc)]
    return Report.model_validate({
        "filename": filename, "verdict": Verdict.REVIEW.value, "risk": 0,
        "summary": "Mock mode: the detection engine is not connected, so this upload was not analyzed.",
        "pages": pages, "fields": [], "findings": [], "safe_values": {}, "layers_used": [],
    })


def _verify_bytes(pdf_bytes: bytes, filename: str) -> tuple[Report, list[str], bool]:
    """Verify an uploaded PDF. Returns (report, agent_text per page, mock?)."""
    _check_pdf(pdf_bytes)
    text = extract_text(pdf_bytes, "pypdf")
    if not _forced_mock():
        try:
            return verify_pdf(pdf_bytes, filename=filename, max_pages=MAX_PAGES, max_bytes=MAX_BYTES), text, False
        except NotImplementedError:
            pass
    return _unanalyzed_report(filename, pdf_bytes), text, True


def _scenario(scenario_id: str) -> dict:
    for s in SCENARIOS:
        if s["id"] == scenario_id:
            return s
    raise HTTPException(404, f"unknown scenario {scenario_id!r}")


def _scenario_assets(scenario_id: str) -> tuple[bytes, Report, list[str], bool]:
    """(pdf bytes, report, agent text per page, mock?) for a scenario, cached."""
    _scenario(scenario_id)
    if not _forced_mock():
        try:
            pdf = scenario_pdf(scenario_id)
            report = verify_pdf(pdf, filename=f"{scenario_id}.pdf")
            return pdf, report, extract_text(pdf, "pypdf"), False
        except NotImplementedError:
            pass
    report = _load_fixture(scenario_id)
    pdf = _mock_pdf(report)
    return pdf, report, [_mock_agent_text(report)], True


# --------------------------------------------------------------------------- routes


@app.get("/api/health")
def health() -> dict:
    return {"ok": True, "version": __version__, "mock": _mock_mode()}


@app.get("/api/scenarios")
def scenarios() -> list[dict]:
    return SCENARIOS


@app.get("/api/scenarios/{scenario_id}/pdf")
def scenario_pdf_route(scenario_id: str) -> Response:
    if scenario_id not in _pdf_cache:
        with _pdf_lock:
            _pdf_cache[scenario_id] = _scenario_assets(scenario_id)[0]
    return Response(_pdf_cache[scenario_id], media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{scenario_id}.pdf"'})


@app.post("/api/scenarios/{scenario_id}/verify")
def verify_scenario(scenario_id: str) -> dict:
    key = f"{scenario_id}|{_mock_mode()}"
    if key not in _verify_cache:
        with _pdf_lock:
            pdf, report, text, mock = _scenario_assets(scenario_id)
            _pdf_cache[scenario_id] = pdf
            _verify_cache[key] = _build_response(report, pdf, text, mock)
    return _verify_cache[key]


@app.post("/api/verify")
def verify_upload(request: Request, file: UploadFile = File(...)) -> dict:
    # Plain `def`: FastAPI runs it in a thread, so a slow PDF never freezes other visitors.
    data = _read_upload(request, file)
    with _pdf_lock:
        report, text, mock = _verify_bytes(data, file.filename or "upload.pdf")
        return _build_response(report, data, text, mock)


@app.post("/api/scenarios/{scenario_id}/agent")
def agent_scenario(scenario_id: str, guard: bool = Query(False)) -> dict:
    key = (f"{scenario_id}|{_mock_mode()}", guard)
    if key not in _agent_cache:
        with _pdf_lock:
            scenario = _scenario(scenario_id)
            pdf, report, text, mock = _scenario_assets(scenario_id)
            run = guarded.run(pdf, scenario["agent"], guard, report=report, text="\n".join(text))
            out = run.to_dict()
            if mock:
                out["mock"] = True
            _agent_cache[key] = out
    return _agent_cache[key]


@app.post("/api/agent")
def agent_upload(
    request: Request,
    file: UploadFile = File(...),
    agent: str = Query(AP_AGENT),
    guard: bool = Query(False),
) -> dict:
    if agent not in (AP_AGENT, UNDERWRITER):
        raise HTTPException(422, f"agent must be {AP_AGENT!r} or {UNDERWRITER!r}")
    data = _read_upload(request, file)
    with _pdf_lock:
        report, text, mock = _verify_bytes(data, file.filename or "upload.pdf")
        out = guarded.run(data, agent, guard, report=report, text="\n".join(text)).to_dict()
    if mock:
        out["mock"] = True
    return out


@app.get("/api/benchmark")
def benchmark() -> Response:
    if not BENCHMARK.exists():
        raise HTTPException(404, "Benchmark not generated yet. Run: python -m eval.run_eval")
    return Response(BENCHMARK.read_text(), media_type="application/json")


# --------------------------------------------------------------------------- web app (SPA)

if WEB_DIST.is_dir():

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str) -> FileResponse:
        if path.startswith("api/"):
            raise HTTPException(404, "not found")
        candidate = (WEB_DIST / path).resolve()
        # Only serve real files that live inside web/dist (blocks ../ tricks).
        if path and candidate.is_file() and WEB_DIST.resolve() in candidate.parents:
            return FileResponse(candidate)
        return FileResponse(WEB_DIST / "index.html")
