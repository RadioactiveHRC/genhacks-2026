"""HTTP API for TwoFace (routes and shapes are fixed by docs/API.md).

Run:  uvicorn twoface.api:app --port 8000

Mock mode: while the real engine is unfinished (or TWOFACE_MOCK=1) scenario routes
serve fixtures/reports/<id>.json and a placeholder page, so the UI can be built.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import threading
import traceback
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Optional

import pymupdf
from fastapi import FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response

from agents import guarded
from agents.base import AP_AGENT, UNDERWRITER
from agents.extract import extract_text
from attacks.scenarios import SCENARIOS, scenario_pdf
from twoface import __version__, sandbox, verify_pdf
from twoface.engine import layers_in_use
from twoface.errors import NotAPDF, PDFTooLarge, TooManyPages, TwoFaceError
from twoface.gate import MAX_BYTES, MAX_UPLOADS_IN_FLIGHT, TOO_LARGE_MESSAGE, UploadGate, UploadQueue
from twoface.render import MAX_PAGE_PIXELS, free_pdf_cache, is_mupdf_error, render_capped
from twoface.schema import Report, Verdict

log = logging.getLogger(__name__)
# pypdf's warnings quote names from the file it reads, and uploads are other people's documents.
logging.getLogger("pypdf").setLevel(logging.CRITICAL)

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures" / "reports"
BENCHMARK = ROOT / "eval" / "results" / "summary.json"
WEB_DIST = ROOT / "web" / "dist"

MAX_PAGES = 5
RENDER_DPI = 110
# One page's preview picture, before base64. Every page of the benchmark's 182 documents is
# under half of this as a PNG. A full-page scan or photo is not (PNG cannot shrink grain), and
# five pages of pure noise used to come back as 160 MB of JSON, enough to get a 512 MB
# container killed. Those pages are sent as JPEG, with fewer pixels if that is still too big.
MAX_PREVIEW_BYTES = 1024 * 1024
PREVIEW_JPEG_QUALITY = 80
# How many uploads may be inside the server at once, and their other limits: twoface/gate.py.
_uploads = UploadQueue(MAX_UPLOADS_IN_FLIGHT)


@asynccontextmanager
async def _lifespan(_: FastAPI) -> AsyncIterator[None]:
    limits = sandbox.from_env()  # first: a sandbox setting we do not understand stops the start
    # Find out before the first visitor whether the real engine is there. The probe needs the
    # PDF lock; left to the first /api/health, it had to wait behind whatever PDF was being
    # checked (7.8 s behind one slow upload on a fresh container).
    if not _forced_mock():
        # A layer or vision setting we do not understand, or OCR switched on with no Tesseract to run,
        # stops the start, with the reason in the log.
        # Started anyway, the site would look healthy while it quietly skipped a layer.
        layers_in_use()
        await run_in_threadpool(_probe_engine)
    if limits is not None:  # in mock mode too: uploads are still opened and drawn there
        await run_in_threadpool(sandbox.check_start, limits)
    if os.environ.get("TWOFACE_WARM", "").strip() == "1":
        # A daemon thread, so the site answers while this runs and a stop does not wait for it.
        threading.Thread(target=_warm_scenarios, name="warm-scenarios", daemon=True).start()
    yield


app = FastAPI(title="TwoFace", version=__version__, lifespan=_lifespan,
              description="Catch financial PDFs where the AI agent reads different numbers than a human sees.")
# Starlette puts the middleware added last on the outside. The gate is added first, so CORS wraps
# it and a "busy" answer still carries the CORS headers that the dev web app (port 5173) needs.
app.add_middleware(UploadGate, queue=_uploads, router=app.router)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# Scenario results are deterministic, so we compute them once.
_verify_cache: dict[str, dict] = {}
_agent_cache: dict[tuple[str, bool], dict] = {}
_assets_cache: dict[str, tuple[bytes, Report, list[str], bool]] = {}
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


_engine_ok: Optional[bool] = None  # None until probed; the code can't change while we run


def _probe_engine() -> bool:
    """True if verify_pdf and scenario_pdf are implemented (not the NotImplementedError stubs)."""
    global _engine_ok
    try:
        with _pdf_lock:
            scenario_pdf(SCENARIOS[0]["id"])
            verify_pdf(b"%PDF-1.4")
        ok = True
    except NotImplementedError:
        ok = False
    except Exception:  # noqa: BLE001 - any other error means the real code ran
        ok = True
    _engine_ok = ok
    return ok


def _engine_available() -> bool:
    """The startup probe's answer. Probes now only if the app was started without its lifespan."""
    return _engine_ok if _engine_ok is not None else _probe_engine()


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


def _preview(page: "pymupdf.Page") -> tuple[float, str, bytes]:
    """One page as a picture for the web app: (the DPI it was drawn at, "png" or "jpeg", the
    bytes), and never more than MAX_PREVIEW_BYTES.

    Three steps, each only if the one before was too big: a PNG at 110 DPI (what every normal
    page gets); the same pixels as a JPEG (a scan: a Letter page of grain is 2 MB as PNG and
    0.2 MB as JPEG); then a JPEG of fewer pixels. The last step is for pictures made to be
    incompressible, and it always ends, because each try has fewer pixels than the one before.

    The page is drawn once. The last step scales the picture it already has: drawing the page
    again for each try made a page that takes 13 s to draw hold the PDF lock for 24 s.
    """
    pix, dpi = render_capped(page, RENDER_DPI, MAX_PAGE_PIXELS)
    kind, data = "png", pix.tobytes("png")
    while len(data) > MAX_PREVIEW_BYTES:
        if kind == "jpeg":  # JPEG was not enough: its size goes with the pixel count, so cut that
            side = (MAX_PREVIEW_BYTES / len(data) * 0.8) ** 0.5  # what is kept of each side
            smaller = pymupdf.Pixmap(pix, max(1, int(pix.width * side)), max(1, int(pix.height * side)), None)
            if smaller.width * smaller.height >= pix.width * pix.height:
                break  # down to a pixel or two: only a limit of a few hundred bytes gets here
            pix, dpi = smaller, dpi * smaller.width / pix.width
        kind, data = "jpeg", pix.tobytes("jpeg", jpg_quality=PREVIEW_JPEG_QUALITY)
    return dpi, kind, data


def _render_pages(pdf_bytes: bytes) -> list[dict]:
    """Render each page to a PNG (or, for a scan, JPEG) data URL, one page at a time (low memory)."""
    pages: list[dict] = []
    try:
        with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
            for i, page in enumerate(doc):
                # A giant page gets a smaller preview; the overlay is placed in page points, so it still lines up.
                dpi, kind, picture = _preview(page)
                pages.append({
                    "index": i,
                    "width": float(page.rect.width),
                    "height": float(page.rect.height),
                    "dpi": dpi if isinstance(dpi, int) else float(f"{dpi:.4g}"),
                    "image": f"data:image/{kind};base64," + base64.b64encode(picture).decode(),
                })
                del picture
                free_pdf_cache()  # the pictures MuPDF decoded for this page
    except Exception as exc:
        if is_mupdf_error(exc):  # a page MuPDF cannot draw, such as one of no size
            raise NotAPDF("That PDF could not be read.") from exc
        raise
    finally:
        free_pdf_cache()  # also when a page fails: MuPDF keeps them after the document is closed
    return pages


def _check_magic(pdf_bytes: bytes) -> None:
    """Refuse what does not even say it is a PDF. Nothing is parsed."""
    if b"%PDF" not in pdf_bytes[:1024]:
        raise NotAPDF("That file is not a PDF.")


def _check_pdf(pdf_bytes: bytes) -> None:
    """Our own cheap validation so bad uploads get a clean 422 in every mode."""
    if len(pdf_bytes) > MAX_BYTES:
        raise PDFTooLarge(TOO_LARGE_MESSAGE)
    _check_magic(pdf_bytes)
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


def _check_upload_size(file: UploadFile) -> None:
    """Refuse a file over the cap before it waits for the PDF lock. Reads nothing: the byte
    count that the multipart parser kept is enough. (UploadGate already refused a body that
    was far too big; this catches a file just over the cap.)"""
    if file.size is not None and file.size > MAX_BYTES:
        raise PDFTooLarge(TOO_LARGE_MESSAGE)


def _read_upload(file: UploadFile) -> bytes:
    """Read an upload into memory. Call it while holding _pdf_lock: until then the upload sits
    in its temp file, so 40 waiting uploads are not 40 x 5 MB of memory."""
    data = file.file.read(MAX_BYTES + 1)  # never read more than the cap + 1 byte
    if len(data) > MAX_BYTES:
        raise PDFTooLarge(TOO_LARGE_MESSAGE)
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
    try:
        with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
            pages = [{"index": i, "width": p.rect.width, "height": p.rect.height} for i, p in enumerate(doc)]
    except Exception as exc:
        if is_mupdf_error(exc):
            raise NotAPDF("That PDF could not be read.") from exc
        raise
    return Report.model_validate({
        "filename": filename, "verdict": Verdict.REVIEW.value, "risk": 0,
        "summary": "Mock mode: the detection engine is not connected, so this upload was not analyzed.",
        "pages": pages, "fields": [], "findings": [], "safe_values": {}, "layers_used": [],
    })


def _verify_bytes(pdf_bytes: bytes, filename: str) -> tuple[Report, list[str], bool]:
    """Verify an uploaded PDF. Returns (report, agent_text per page, mock?)."""
    _check_pdf(pdf_bytes)
    try:
        text = extract_text(pdf_bytes, "pypdf")
    except ImportError:
        raise  # pypdf itself is missing or broken: that is our fault, not the file's
    except Exception as exc:  # noqa: BLE001 - pypdf cannot read it, or refuses to unpack something huge
        # The agent's reader is the one that failed, so there is nothing to compare. A 422 says
        # so; left alone, the error became a 500. pypdf raises many kinds of error on a damaged
        # file (ValueError and NotImplementedError among them), so none is singled out. The log
        # gets the kind of error and where it was raised, never its message: that can quote the file.
        where = traceback.extract_tb(exc.__traceback__)[-1]
        log.warning("the text reader could not read an upload: %s at %s:%s",
                    type(exc).__name__, Path(where.filename).name, where.lineno)
        raise NotAPDF("That PDF could not be read.") from exc
    if not _forced_mock():
        try:
            return verify_pdf(pdf_bytes, filename=filename, max_pages=MAX_PAGES, max_bytes=MAX_BYTES), text, False
        except NotImplementedError:
            pass
    return _unanalyzed_report(filename, pdf_bytes), text, True


# What the two upload routes do with a file's bytes: here, or in the sandbox's child process.
def _verify_job(data: bytes, filename: str) -> dict:
    report, text, mock = _verify_bytes(data, filename)
    return _build_response(report, data, text, mock)


def _agent_job(data: bytes, filename: str, agent: str, guard: bool) -> dict:
    report, text, mock = _verify_bytes(data, filename)
    out = guarded.run(data, agent, guard, report=report, text="\n".join(text)).to_dict()
    if mock:
        out["mock"] = True
    return out


UPLOAD_JOBS = {"verify": _verify_job, "agent": _agent_job}


def _do_upload(job: str, data: bytes, response: Response, **args: Any) -> dict:
    """Run one upload job while holding _pdf_lock. With the sandbox on (twoface/sandbox.py) a
    child process does it and this one never parses the file."""
    limits = sandbox.from_env()
    if limits is None:
        return UPLOAD_JOBS[job](data, **args)
    _check_magic(data)  # a non-PDF must not cost a process
    usage: dict = {}
    out = sandbox.run(job, data, limits, usage=usage, **args)
    response.headers[sandbox.HEADER] = sandbox.header_value(usage)
    return out


def _scenario(scenario_id: str) -> dict:
    for s in SCENARIOS:
        if s["id"] == scenario_id:
            return s
    raise HTTPException(404, f"unknown scenario {scenario_id!r}")


def _scenario_assets(scenario_id: str) -> tuple[bytes, Report, list[str], bool]:
    """(pdf bytes, report, agent text per page, mock?) for a scenario, worked out now."""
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


def _cached_assets(scenario_id: str) -> tuple[bytes, Report, list[str], bool]:
    """_scenario_assets, worked out once. The check is the slow part, so the PDF, the verdict
    and both agent runs of a scenario share one."""
    key = f"{scenario_id}|{_mock_mode()}"
    if key not in _assets_cache:
        with _pdf_lock:
            if key not in _assets_cache:  # another request may have built it while we waited
                _assets_cache[key] = _scenario_assets(scenario_id)
    return _assets_cache[key]


def _warm_scenarios() -> None:
    """Fill the scenario caches before the first visitor (TWOFACE_WARM=1, set in the Docker image).
    On the live server's small CPU one cold scenario took 33 to 75 s."""
    for scenario in SCENARIOS:
        try:
            verify_scenario(scenario["id"])
            for guard in (False, True):
                agent_scenario(scenario["id"], guard)
        except Exception:  # noqa: BLE001 - the first visitor's click will try again and get the error
            log.exception("could not prepare scenario %s", scenario["id"])


# --------------------------------------------------------------------------- routes


@app.get("/api/health")
async def health() -> dict:
    # `async def`, and no PDF lock: a health check must answer even when every worker thread
    # is busy with PDFs. The engine was probed at startup, so nothing here waits.
    if _engine_ok is None and not _forced_mock():
        await run_in_threadpool(_probe_engine)  # only when the app runs without its lifespan
    mock = _mock_mode()
    limits = sandbox.from_env()
    boxed = False if limits is None else {"memory_mb": limits.memory_mb, "seconds": limits.seconds}
    # "layers" is what an upload is checked with right now, so a deploy with OCR switched off
    # cannot pass for a healthy one. After the start it reads the environment and one flag
    # (Tesseract answered): still nothing to wait for.
    return {"ok": True, "version": __version__, "mock": mock, "layers": [] if mock else layers_in_use(),
            "sandbox": boxed}


@app.get("/api/scenarios")
async def scenarios() -> list[dict]:
    return SCENARIOS


@app.get("/api/scenarios/{scenario_id}/pdf")
def scenario_pdf_route(scenario_id: str) -> Response:
    return Response(_cached_assets(scenario_id)[0], media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{scenario_id}.pdf"'})


@app.post("/api/scenarios/{scenario_id}/verify")
def verify_scenario(scenario_id: str) -> dict:
    key = f"{scenario_id}|{_mock_mode()}"
    if key not in _verify_cache:
        with _pdf_lock:
            if key not in _verify_cache:  # another request may have filled it while we waited
                pdf, report, text, mock = _cached_assets(scenario_id)
                _verify_cache[key] = _build_response(report, pdf, text, mock)
    return _verify_cache[key]


@app.post("/api/verify")
def verify_upload(response: Response, file: UploadFile = File(...)) -> dict:
    # Plain `def`: FastAPI runs it in a thread, so a slow PDF never freezes other visitors.
    _check_upload_size(file)
    with _pdf_lock:
        data = _read_upload(file)
        return _do_upload("verify", data, response, filename=file.filename or "upload.pdf")


@app.post("/api/scenarios/{scenario_id}/agent")
def agent_scenario(scenario_id: str, guard: bool = Query(False)) -> dict:
    key = (f"{scenario_id}|{_mock_mode()}", guard)
    if key not in _agent_cache:
        with _pdf_lock:
            if key not in _agent_cache:  # another request may have filled it while we waited
                scenario = _scenario(scenario_id)
                pdf, report, text, mock = _cached_assets(scenario_id)
                run = guarded.run(pdf, scenario["agent"], guard, report=report, text="\n".join(text))
                out = run.to_dict()
                if mock:
                    out["mock"] = True
                _agent_cache[key] = out
    return _agent_cache[key]


@app.post("/api/agent")
def agent_upload(
    response: Response,
    file: UploadFile = File(...),
    agent: str = Query(AP_AGENT),
    guard: bool = Query(False),
) -> dict:
    if agent not in (AP_AGENT, UNDERWRITER):
        raise HTTPException(422, f"agent must be {AP_AGENT!r} or {UNDERWRITER!r}")
    _check_upload_size(file)
    with _pdf_lock:
        data = _read_upload(file)
        return _do_upload("agent", data, response, filename=file.filename or "upload.pdf",
                          agent=agent, guard=guard)


@app.get("/api/benchmark")
def benchmark() -> Response:
    if not BENCHMARK.exists():
        raise HTTPException(404, "Benchmark not generated yet. Run: python -m eval.run_eval --split all --ablation")
    return Response(BENCHMARK.read_text(), media_type="application/json")


# --------------------------------------------------------------------------- web app (SPA)

def _web_file(path: str) -> Path:
    """The file of the built web app to send for `path`: that file if web/dist has it, else
    index.html (the web app does its own routing)."""
    try:
        candidate = (WEB_DIST / path).resolve()
        # Only serve real files that live inside web/dist (blocks ../ tricks).
        if path and candidate.is_file() and WEB_DIST.resolve() in candidate.parents:
            return candidate
    except (OSError, ValueError):  # a name too long for the file system, or with a null byte in it
        pass
    return WEB_DIST / "index.html"


if WEB_DIST.is_dir():

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str) -> FileResponse:
        if path.startswith("api/"):
            raise HTTPException(404, "not found")
        return FileResponse(_web_file(path))
