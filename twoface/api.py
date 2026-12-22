"""HTTP API for TwoFace (routes and shapes are fixed by docs/API.md).

Run:  uvicorn twoface.api:app --port 8000

Mock mode: while the real engine is unfinished (or TWOFACE_MOCK=1) scenario routes
serve fixtures/reports/<id>.json and a placeholder page, so the UI can be built.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import threading
import time
import traceback
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Optional

import pymupdf
from fastapi import FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.datastructures import Headers
from starlette.routing import Match, Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from agents import guarded
from agents.base import AP_AGENT, UNDERWRITER
from agents.extract import extract_text
from attacks.scenarios import SCENARIOS, scenario_pdf
from twoface import __version__, verify_pdf
from twoface.errors import NotAPDF, PDFTooLarge, TooManyPages, TwoFaceError
from twoface.render import MAX_PAGE_PIXELS, free_pdf_cache, is_mupdf_error, render_capped
from twoface.schema import Report, Verdict

log = logging.getLogger(__name__)
# pypdf's warnings quote names from the file it reads, and uploads are other people's documents.
logging.getLogger("pypdf").setLevel(logging.CRITICAL)

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures" / "reports"
BENCHMARK = ROOT / "eval" / "results" / "summary.json"
WEB_DIST = ROOT / "web" / "dist"

MAX_BYTES = 5 * 1024 * 1024
MAX_PAGES = 5
RENDER_DPI = 110
# One page's preview picture, before base64. Every page of the benchmark's 182 documents is
# under half of this as a PNG. A full-page scan or photo is not (PNG cannot shrink grain), and
# five pages of pure noise used to come back as 160 MB of JSON, enough to get a 512 MB
# container killed. Those pages are sent as JPEG, with fewer pixels if that is still too big.
MAX_PREVIEW_BYTES = 1024 * 1024
PREVIEW_JPEG_QUALITY = 80
# A multipart body is a little bigger than the file inside it.
_MULTIPART_SLACK = 256 * 1024
MAX_BODY_BYTES = MAX_BYTES + _MULTIPART_SLACK
TOO_LARGE_MESSAGE = "File is larger than 5 MB."
# Uploads are checked one at a time (see _pdf_lock), so they queue. Three inside the server (being
# received, waiting, or being checked) is the most we hold; the next one gets a 503 straight away.
# A longer queue only makes people wait for a timeout, and every upload we hold is a temp file.
MAX_UPLOADS_IN_FLIGHT = 3
RETRY_AFTER_SECONDS = 5
BUSY_MESSAGE = "TwoFace is busy checking other PDFs. Try again in a few seconds."
# How long an upload may take to arrive, and how long it may send nothing at all. A phone that
# drops off the network half-way never says goodbye; without a limit its upload would hold one
# of the three places until a restart.
UPLOAD_SECONDS = 120
UPLOAD_IDLE_SECONDS = 20
TOO_SLOW_MESSAGE = "The upload took too long to arrive. Try again."


class _UploadQueue:
    """Counts the uploads that the app is working on: being received, waiting for _pdf_lock,
    or being checked."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.in_flight = 0
        self._guard = threading.Lock()

    def enter(self) -> bool:
        """Take a place if one is free. Every True must be paired with one leave()."""
        with self._guard:
            if self.in_flight >= self.limit:
                return False
            self.in_flight += 1
            return True

    def leave(self) -> None:
        with self._guard:
            self.in_flight -= 1


_uploads = _UploadQueue(MAX_UPLOADS_IN_FLIGHT)


class _UploadGate:
    """Decides, before any of the body is read, whether an upload may come in.

    FastAPI receives an upload completely, into a temp file, before it calls our route, so a
    check inside the route came too late: 40 uploads at once were all received in full (up to
    5 MB each) before 37 of them were told that the server was busy. This wraps the whole app.
    Its answer goes out before the body is read, and uvicorn then throws the unread body away
    as it arrives.

    What counts as an upload is decided by the route alone, and the router is asked which
    route that is (_takes_a_body). The headers are not asked whether there is a body: a body
    can be announced in more than one way (two Transfer-Encoding headers, for one), and a
    request we took for empty would be read in full, uncounted.

    A request holds its place from its headers until its answer starts to go out. By then the
    PDF work is over, so someone who reads the answer slowly does not keep others waiting.
    """

    def __init__(self, app: ASGIApp, queue: _UploadQueue) -> None:
        self.app = app
        self.queue = queue

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not _takes_a_body(scope):
            await self.app(scope, receive, send)  # no other route keeps a body: nothing to hold or to count
            return
        # A declared size is only a shortcut to an early answer. _capped counts what really arrives.
        declared = Headers(scope=scope).get("content-length", "").lstrip("0")
        if declared.isdecimal() and (len(declared) > 12 or int(declared) > MAX_BODY_BYTES):
            await JSONResponse({"detail": TOO_LARGE_MESSAGE}, status_code=413)(scope, receive, send)
            return
        if not self.queue.enter():
            busy = JSONResponse({"detail": BUSY_MESSAGE}, status_code=503,
                                headers={"Retry-After": str(RETRY_AFTER_SECONDS)})
            await busy(scope, receive, send)
            return
        left = False

        def leave() -> None:
            nonlocal left
            if not left:
                left = True
                self.queue.leave()

        async def send_and_leave(message: Message) -> None:
            if message["type"] == "http.response.start":
                leave()
            await send(message)

        try:
            await self.app(scope, _capped(receive), send_and_leave)
        finally:
            leave()  # also when the app failed before it could answer


def _takes_a_body(scope: Scope) -> bool:
    """Will the router hand this request to a route that reads a body?

    The gate has to count exactly the requests whose body FastAPI is about to read. A list of
    paths kept here would only be a guess at what the router does, and the guess was wrong
    once: under a path prefix (uvicorn --root-path) the router strips the prefix and the list
    did not. So this runs the router's own matching. The first route that matches in full
    gets the request, and FastAPI reads a body only for a route that declares one (a File,
    Form or Body parameter). A new upload route added to the app is therefore counted
    without being listed anywhere.

    Two things cannot be seen from here. A mounted app or an included router keeps its routes
    to itself, so every request it takes is counted, body or not: too careful, never too
    lax. And a route that reads the raw Request by hand, or through a route class of its
    own, declares no body at all. tests/api fails if either kind is added.
    """
    for route in app.router.routes:
        match, _ = route.matches(scope)
        if match is Match.FULL:
            return not isinstance(route, Route) or getattr(route, "body_field", None) is not None
    return False


def _capped(receive: Receive) -> Receive:
    """`receive`, but it stops a body that grows past the cap, takes too long to arrive, or
    goes quiet. Nothing else can count a body: its declared size may be missing or untrue.
    The limits end with the body: later calls (the app asking whether the client has gone)
    pass straight through."""
    seen = 0
    complete = False
    deadline = time.monotonic() + UPLOAD_SECONDS

    async def capped() -> Message:
        nonlocal seen, complete
        if complete:
            return await receive()
        patience = min(UPLOAD_IDLE_SECONDS, max(0.0, deadline - time.monotonic()))
        # An HTTPException is the one error FastAPI passes on unchanged while it reads a body.
        try:
            message = await asyncio.wait_for(receive(), patience)
        except TimeoutError:
            raise HTTPException(408, TOO_SLOW_MESSAGE) from None
        if message["type"] != "http.request":
            complete = True  # the client went away
            return message
        seen += len(message.get("body", b""))
        if seen > MAX_BODY_BYTES:
            raise HTTPException(413, TOO_LARGE_MESSAGE)
        complete = not message.get("more_body", False)
        return message

    return capped


@asynccontextmanager
async def _lifespan(_: FastAPI) -> AsyncIterator[None]:
    # Find out before the first visitor whether the real engine is there. The probe needs the
    # PDF lock; left to the first /api/health, it had to wait behind whatever PDF was being
    # checked (7.8 s behind one slow upload on a fresh container).
    if not _forced_mock():
        await run_in_threadpool(_probe_engine)
    yield


app = FastAPI(title="TwoFace", version=__version__, lifespan=_lifespan,
              description="Catch financial PDFs where the AI agent reads different numbers than a human sees.")
# Starlette puts the middleware added last on the outside. The gate is added first, so CORS wraps
# it and a "busy" answer still carries the CORS headers that the dev web app (port 5173) needs.
app.add_middleware(_UploadGate, queue=_uploads)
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
    """
    pix, dpi = render_capped(page, RENDER_DPI, MAX_PAGE_PIXELS)
    kind, data = "png", pix.tobytes("png")
    while len(data) > MAX_PREVIEW_BYTES:
        if kind == "jpeg":  # JPEG was not enough: its size goes with the pixel count, so cut that
            fewer = int(pix.width * pix.height * MAX_PREVIEW_BYTES / len(data) * 0.8)
            smaller, at = render_capped(page, RENDER_DPI, max(fewer, 1))
            if smaller.width * smaller.height >= pix.width * pix.height:
                break  # down to a pixel or two: only a limit of a few hundred bytes gets here
            pix, dpi = smaller, at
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


def _check_pdf(pdf_bytes: bytes) -> None:
    """Our own cheap validation so bad uploads get a clean 422 in every mode."""
    if len(pdf_bytes) > MAX_BYTES:
        raise PDFTooLarge(TOO_LARGE_MESSAGE)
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


def _check_upload_size(file: UploadFile) -> None:
    """Refuse a file over the cap before it waits for the PDF lock. Reads nothing: the byte
    count that the multipart parser kept is enough. (_UploadGate already refused a body that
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
async def health() -> dict:
    # `async def`, and no PDF lock: a health check must answer even when every worker thread
    # is busy with PDFs. The engine was probed at startup, so nothing here waits.
    if _engine_ok is None and not _forced_mock():
        await run_in_threadpool(_probe_engine)  # only when the app runs without its lifespan
    return {"ok": True, "version": __version__, "mock": _mock_mode()}


@app.get("/api/scenarios")
async def scenarios() -> list[dict]:
    return SCENARIOS


@app.get("/api/scenarios/{scenario_id}/pdf")
def scenario_pdf_route(scenario_id: str) -> Response:
    if scenario_id not in _pdf_cache:
        with _pdf_lock:
            if scenario_id not in _pdf_cache:  # another request may have built it while we waited
                _pdf_cache[scenario_id] = _scenario_assets(scenario_id)[0]
    return Response(_pdf_cache[scenario_id], media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{scenario_id}.pdf"'})


@app.post("/api/scenarios/{scenario_id}/verify")
def verify_scenario(scenario_id: str) -> dict:
    key = f"{scenario_id}|{_mock_mode()}"
    if key not in _verify_cache:
        with _pdf_lock:
            if key not in _verify_cache:  # another request may have filled it while we waited
                pdf, report, text, mock = _scenario_assets(scenario_id)
                _pdf_cache[scenario_id] = pdf
                _verify_cache[key] = _build_response(report, pdf, text, mock)
    return _verify_cache[key]


@app.post("/api/verify")
def verify_upload(file: UploadFile = File(...)) -> dict:
    # Plain `def`: FastAPI runs it in a thread, so a slow PDF never freezes other visitors.
    _check_upload_size(file)
    with _pdf_lock:
        data = _read_upload(file)
        report, text, mock = _verify_bytes(data, file.filename or "upload.pdf")
        return _build_response(report, data, text, mock)


@app.post("/api/scenarios/{scenario_id}/agent")
def agent_scenario(scenario_id: str, guard: bool = Query(False)) -> dict:
    key = (f"{scenario_id}|{_mock_mode()}", guard)
    if key not in _agent_cache:
        with _pdf_lock:
            if key not in _agent_cache:  # another request may have filled it while we waited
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
    file: UploadFile = File(...),
    agent: str = Query(AP_AGENT),
    guard: bool = Query(False),
) -> dict:
    if agent not in (AP_AGENT, UNDERWRITER):
        raise HTTPException(422, f"agent must be {AP_AGENT!r} or {UNDERWRITER!r}")
    _check_upload_size(file)
    with _pdf_lock:
        data = _read_upload(file)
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
