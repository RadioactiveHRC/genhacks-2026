"""API tests in mock mode (no engine needed)."""

import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pymupdf
import pytest
from fastapi.testclient import TestClient

from tests.engine.pdfs import build_picture_pages, mupdf_store_bytes
from twoface import api
from twoface.errors import SettingError


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setenv("TWOFACE_MOCK", "1")
    api._verify_cache.clear(); api._agent_cache.clear(); api._assets_cache.clear()
    return TestClient(api.app)


def make_pdf(pages: int = 1) -> bytes:
    doc = pymupdf.open()
    for i in range(pages):
        doc.new_page().insert_text((72, 72), f"Total Due: $5.00 page {i}")
    data = doc.tobytes()
    doc.close()
    return data


def _upload(client, route="/api/verify", data=None):
    return client.post(route, files={"file": ("a.pdf", data or make_pdf(), "application/pdf")})


def test_health(client):
    body = client.get("/api/health").json()
    assert body["ok"] is True and body["mock"] is True
    assert body["layers"] == []  # mock mode checks nothing


def test_health_says_which_layers_an_upload_is_checked_with(monkeypatch):
    monkeypatch.delenv("TWOFACE_MOCK", raising=False)
    monkeypatch.delenv("TWOFACE_LAYERS", raising=False)
    monkeypatch.delenv("TWOFACE_VISION_PROVIDER", raising=False)
    monkeypatch.setattr(api, "_engine_ok", True)
    client = TestClient(api.app)
    assert client.get("/api/health").json()["layers"] == ["layer1", "layer2"]
    monkeypatch.setenv("TWOFACE_LAYERS", "1")  # OCR switched off: health must not look the same
    assert client.get("/api/health").json()["layers"] == ["layer1"]
    monkeypatch.setenv("TWOFACE_LAYERS", "1,2,3")
    monkeypatch.setenv("TWOFACE_VISION_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "not-a-real-key")
    assert client.get("/api/health").json()["layers"] == ["layer1", "layer2", "layer3"]


def test_a_layers_setting_we_do_not_know_stops_the_start(monkeypatch):
    monkeypatch.delenv("TWOFACE_MOCK", raising=False)
    monkeypatch.setattr(api, "_engine_ok", None)
    monkeypatch.setenv("TWOFACE_LAYERS", "12")  # a missing comma
    with pytest.raises(SettingError, match="TWOFACE_LAYERS='12'"):
        with TestClient(api.app):  # `with` runs the app's startup, like uvicorn does
            pass
    assert api._engine_ok is None  # it stopped before anything else was tried


def test_ocr_on_and_no_tesseract_to_run_stops_the_start(monkeypatch):
    """Started anyway, health listed layer 2 while every number came back REVIEW."""
    import pytesseract

    from twoface import layer2_numeric_ocr as layer2

    monkeypatch.delenv("TWOFACE_MOCK", raising=False)
    monkeypatch.delenv("TWOFACE_LAYERS", raising=False)
    monkeypatch.setattr(layer2, "_tesseract_answers", False)
    monkeypatch.setattr(pytesseract.pytesseract, "tesseract_cmd", "/no/such/tesseract")
    with pytest.raises(SettingError, match="tesseract program cannot be run"):
        with TestClient(api.app):
            pass
    monkeypatch.setenv("TWOFACE_LAYERS", "1")  # structure only: nothing here needs Tesseract
    with TestClient(api.app) as started:
        assert started.get("/api/health").json()["layers"] == ["layer1"]


def test_mock_mode_starts_whatever_the_layers_setting_says(monkeypatch):
    import pytesseract

    monkeypatch.setenv("TWOFACE_MOCK", "1")  # the engine is never called, so its settings do not matter
    monkeypatch.setenv("TWOFACE_LAYERS", "12")
    monkeypatch.setattr(pytesseract.pytesseract, "tesseract_cmd", "/no/such/tesseract")  # nor does Tesseract
    with TestClient(api.app) as started:
        assert started.get("/api/health").json()["layers"] == []


def test_scenarios_and_pdf(client):
    ids = [s["id"] for s in client.get("/api/scenarios").json()]
    assert ids == ["poisoned-invoice", "poisoned-paystub", "benign-invoice"]
    r = client.get("/api/scenarios/poisoned-invoice/pdf")
    assert r.status_code == 200 and r.content.startswith(b"%PDF")
    assert client.get("/api/scenarios/nope/pdf").status_code == 404


def test_verify_scenario(client):
    body = client.post("/api/scenarios/poisoned-invoice/verify").json()
    assert body["report"]["verdict"] == "BLOCK"
    assert body["pages"][0]["image"].startswith("data:image/png;base64,")
    assert body["extractor"] == "pypdf" and "$42,000.00" in body["agent_text"][0]
    assert client.post("/api/scenarios/benign-invoice/verify").json()["report"]["verdict"] == "PASS"


def test_verify_upload_ok_and_rejections(client):
    ok = client.post("/api/verify", files={"file": ("a.pdf", make_pdf(1), "application/pdf")})
    assert ok.status_code == 200 and ok.json()["pages"][0]["width"] == 595.0 or ok.json()["pages"]
    assert client.post("/api/verify", files={"file": ("a.txt", b"hello", "text/plain")}).status_code == 422
    assert client.post("/api/verify", files={"file": ("six.pdf", make_pdf(6), "application/pdf")}).status_code == 422
    big = b"%PDF-1.4\n" + b"0" * (5 * 1024 * 1024 + 1)
    assert client.post("/api/verify", files={"file": ("big.pdf", big, "application/pdf")}).status_code == 413


@pytest.mark.parametrize("route", ["/api/verify", "/api/agent"])
@pytest.mark.parametrize("error", ["LimitReachedError", "PdfReadError", "RecursionError", "ValueError", "NotImplementedError"])
def test_a_pdf_that_pypdf_cannot_read_is_a_422_not_a_500(monkeypatch, caplog, route, error):
    """pypdf gives the text the agent reads. It refuses a stream that would unpack to
    something huge (LimitReachedError), and it is stricter than MuPDF about damaged files:
    it raises its own errors and plain ones too (ValueError for odd font widths,
    NotImplementedError for a filter it does not know). Either way the upload could not be
    checked, and the answer has to say so. The log names the kind of error and where it was
    raised, and nothing more: the message of a pypdf error can quote the file."""
    import builtins

    import pypdf.errors

    kind = getattr(pypdf.errors, error, None) or getattr(builtins, error)

    def refuse(pdf_bytes, extractor):
        raise kind("Invalid object: b'Jane Doe, account 12345'")

    monkeypatch.setattr(api, "extract_text", refuse)
    with TestClient(api.app, raise_server_exceptions=False) as client:
        r = _upload(client, route)
    assert (r.status_code, r.json()) == (422, {"detail": "That PDF could not be read."})
    assert f"{kind.__name__} at test_api.py:" in caplog.text and "Jane Doe" not in caplog.text
    assert api._uploads.in_flight == 0


@pytest.mark.parametrize("inches", [100, 200])
def test_giant_page_gets_a_smaller_preview(client, inches):
    """A tiny PDF with one huge page OOM-killed the 512 MB container (100 in) or hit MuPDF's
    "Overly large image" 500 (200 in). Now its preview is rendered at a lower DPI instead."""
    import base64
    import struct

    doc = pymupdf.open()
    doc.new_page(width=inches * 72, height=inches * 72).insert_text((72, 72), "Total Due: $5.00")
    r = client.post("/api/verify", files={"file": ("huge.pdf", doc.tobytes(), "application/pdf")})
    assert r.status_code == 200
    page = r.json()["pages"][0]
    png = base64.b64decode(page["image"].split(",", 1)[1])
    width, height = struct.unpack(">II", png[16:24])  # the PNG header's IHDR chunk
    assert page["dpi"] < api.RENDER_DPI and width * height <= api.MAX_PAGE_PIXELS


def test_page_previews_leave_nothing_in_mupdfs_store(client, monkeypatch):
    """The preview of each page is where most of a scan's memory went: MuPDF kept the decoded
    picture after the document was closed (see free_pdf_cache)."""
    at_page_start: list[int] = []
    real = api.render_capped

    def watched(*args):
        at_page_start.append(mupdf_store_bytes())
        return real(*args)

    monkeypatch.setattr(api, "render_capped", watched)
    pymupdf.TOOLS.store_shrink(100)
    r = client.post("/api/verify", files={"file": ("scan.pdf", build_picture_pages(pages=3), "application/pdf")})
    assert r.status_code == 200 and len(r.json()["pages"]) == 3
    assert at_page_start == [0, 0, 0]  # the page before had been cleared away
    assert mupdf_store_bytes() == 0


def test_a_failed_preview_leaves_nothing_in_mupdfs_store(monkeypatch):
    def fail_after_drawing(data, *args):
        raise RuntimeError("the picture could not be encoded")

    monkeypatch.setattr(api.base64, "b64encode", fail_after_drawing)
    pymupdf.TOOLS.store_shrink(100)
    with pytest.raises(RuntimeError):
        api._render_pages(build_picture_pages())
    assert mupdf_store_bytes() == 0


def test_agent_guard_off_and_on(client):
    off = client.post("/api/scenarios/poisoned-invoice/agent?guard=false").json()
    assert off["action"] == "PAY" and off["amount"] == "$42,000.00" and off["verdict"] is None
    on = client.post("/api/scenarios/poisoned-invoice/agent?guard=true").json()
    assert on["action"] == "BLOCKED" and on["verdict"] == "BLOCK"
    assert on["safe_values"]["total_due"] == "$4,200.00" and "$42,000.00" in on["explanation"]
    stub = client.post("/api/scenarios/poisoned-paystub/agent?guard=true").json()
    assert stub["agent"] == "underwriter" and stub["action"] == "BLOCKED"
    benign = client.post("/api/scenarios/benign-invoice/agent?guard=true").json()
    assert benign["action"] == "PAY" and benign["verdict"] == "PASS"


def test_agent_upload(client):
    r = client.post("/api/agent?agent=accounts_payable&guard=false", files={"file": ("a.pdf", make_pdf(), "application/pdf")})
    assert r.status_code == 200
    bad = client.post("/api/agent?agent=hacker", files={"file": ("a.pdf", make_pdf(), "application/pdf")})
    assert bad.status_code == 422


def test_benchmark_404(client, monkeypatch, tmp_path):
    monkeypatch.setattr(api, "BENCHMARK", tmp_path / "missing.json")
    assert client.get("/api/benchmark").status_code == 404


@pytest.mark.parametrize("route", ["/api/verify", "/api/agent"])
def test_site_answers_while_a_pdf_is_processing(client, monkeypatch, route):
    started, release = threading.Event(), threading.Event()
    real = api.extract_text

    def slow(*args):
        started.set()
        release.wait(5)
        return real(*args)

    monkeypatch.setattr(api, "extract_text", slow)
    with client, ThreadPoolExecutor() as pool:  # `with client` = one shared event loop, like uvicorn
        upload = pool.submit(client.post, route, files={"file": ("a.pdf", make_pdf(), "application/pdf")})
        assert started.wait(5)
        try:
            assert pool.submit(client.get, "/api/health").result(timeout=2).status_code == 200
        finally:
            release.set()
        assert upload.result(timeout=10).status_code == 200


def test_health_does_not_wait_for_the_pdf_lock(monkeypatch):
    """Real mode, engine already probed: /api/health must not touch the lock at all."""
    monkeypatch.delenv("TWOFACE_MOCK", raising=False)
    monkeypatch.setattr(api, "_engine_ok", True)
    held, release = threading.Event(), threading.Event()

    def hold_the_lock():
        with api._pdf_lock:
            held.set()
            release.wait(10)

    holder = threading.Thread(target=hold_the_lock)
    holder.start()
    try:
        assert held.wait(5)
        with ThreadPoolExecutor(1) as pool:
            r = pool.submit(TestClient(api.app).get, "/api/health").result(timeout=2)
        assert r.status_code == 200 and r.json()["mock"] is False
    finally:
        release.set()
        holder.join()


def test_startup_probes_the_engine(monkeypatch):
    monkeypatch.delenv("TWOFACE_MOCK", raising=False)
    monkeypatch.setattr(api, "_engine_ok", None)
    with TestClient(api.app) as started:  # `with` runs the app's startup, like uvicorn does
        assert api._engine_ok is True  # known before the first request
        assert started.get("/api/health").json()["mock"] is False


def test_two_cold_requests_build_a_scenario_once(client, monkeypatch):
    slow_started, release = threading.Event(), threading.Event()
    real = api._scenario_assets
    calls = []

    def counting(scenario_id):
        calls.append(scenario_id)
        slow_started.set()
        release.wait(10)
        return real(scenario_id)

    monkeypatch.setattr(api, "_scenario_assets", counting)
    with client, ThreadPoolExecutor(2) as pool:
        a = pool.submit(client.post, "/api/scenarios/benign-invoice/verify")
        assert slow_started.wait(5)
        b = pool.submit(client.post, "/api/scenarios/benign-invoice/verify")
        time.sleep(0.2)  # the second request is now waiting for the lock
        release.set()
        assert a.result(timeout=20).status_code == 200 and b.result(timeout=20).status_code == 200
    assert calls == ["benign-invoice"]


def test_warm_up_fills_every_scenario_with_one_check_each(client, monkeypatch):
    real, calls = api._scenario_assets, []

    def counting(scenario_id):
        calls.append(scenario_id)
        if scenario_id == "poisoned-invoice" and calls.count(scenario_id) == 1:
            raise RuntimeError("one scenario fails")  # the others must still be prepared
        return real(scenario_id)

    monkeypatch.setattr(api, "_scenario_assets", counting)
    monkeypatch.setenv("TWOFACE_WARM", "1")
    with client:  # runs the app's startup
        for thread in threading.enumerate():
            if thread.name == "warm-scenarios":
                thread.join(timeout=20)
        ids = [s["id"] for s in api.SCENARIOS]
        assert len(api._agent_cache) == 4 and len(api._verify_cache) == 2
        for scenario_id in ids:  # the one that failed is worked out by its first visitor
            assert client.post(f"/api/scenarios/{scenario_id}/verify").status_code == 200
            assert client.post(f"/api/scenarios/{scenario_id}/agent?guard=true").status_code == 200
    assert sorted(calls) == sorted(ids + ["poisoned-invoice"])
