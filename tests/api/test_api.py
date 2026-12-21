"""API tests in mock mode (no engine needed)."""

import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pymupdf
import pytest
from fastapi.testclient import TestClient

from tests.engine.pdfs import build_picture_pages, mupdf_store_bytes
from twoface import api


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setenv("TWOFACE_MOCK", "1")
    api._verify_cache.clear(); api._agent_cache.clear(); api._pdf_cache.clear()
    return TestClient(api.app)


def make_pdf(pages: int = 1) -> bytes:
    doc = pymupdf.open()
    for i in range(pages):
        doc.new_page().insert_text((72, 72), f"Total Due: $5.00 page {i}")
    data = doc.tobytes()
    doc.close()
    return data


def test_health(client):
    body = client.get("/api/health").json()
    assert body["ok"] is True and body["mock"] is True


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
    real = api.capped_dpi

    def watched(*args):
        at_page_start.append(mupdf_store_bytes())
        return real(*args)

    monkeypatch.setattr(api, "capped_dpi", watched)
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


# --- one PDF at a time: the queue of uploads, the size check before it, and /api/health


class _SlowPdf:
    """Makes every upload block inside the PDF lock until .release is set."""

    def __init__(self, monkeypatch):
        self.started, self.release = threading.Event(), threading.Event()
        real = api.extract_text

        def slow(*args):
            self.started.set()
            self.release.wait(10)
            return real(*args)

        monkeypatch.setattr(api, "extract_text", slow)


def _wait_for(condition, seconds: float = 5.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.01)
    return condition()


def _upload(client, route="/api/verify", data=None):
    return client.post(route, files={"file": ("a.pdf", data or make_pdf(), "application/pdf")})


@pytest.mark.parametrize("route", ["/api/verify", "/api/agent"])
def test_a_full_queue_turns_the_next_upload_away(client, monkeypatch, route):
    slow = _SlowPdf(monkeypatch)
    limit = api.MAX_UPLOADS_IN_FLIGHT
    with client, ThreadPoolExecutor(limit + 1) as pool:
        queued = [pool.submit(_upload, client, route) for _ in range(limit)]
        assert _wait_for(lambda: api._uploads.in_flight == limit)  # one inside the lock, the rest waiting
        try:
            extra = pool.submit(_upload, client, route).result(timeout=5)
            assert extra.status_code == 503
            assert extra.headers["retry-after"] == str(api.RETRY_AFTER_SECONDS)
            assert extra.json()["detail"] == api.BUSY_MESSAGE
        finally:
            slow.release.set()
        assert [f.result(timeout=20).status_code for f in queued] == [200] * limit
        assert api._uploads.in_flight == 0  # every slot was given back
        assert _upload(client, route).status_code == 200


def test_an_oversized_upload_is_refused_without_waiting_in_the_queue(client, monkeypatch):
    slow = _SlowPdf(monkeypatch)
    big = b"%PDF-1.4\n" + b"0" * (5 * 1024 * 1024 + 1)
    with client, ThreadPoolExecutor(2) as pool:
        first = pool.submit(_upload, client)
        assert slow.started.wait(5)  # the lock is taken
        try:
            refused = pool.submit(_upload, client, "/api/verify", big).result(timeout=5)
            assert refused.status_code == 413
            assert api._uploads.in_flight == 1  # it never took a slot
        finally:
            slow.release.set()
        assert first.result(timeout=20).status_code == 200


def test_a_waiting_upload_is_not_read_into_memory(client, monkeypatch):
    """The second upload must stay in its temp file until it holds the lock."""
    slow = _SlowPdf(monkeypatch)
    reads = []
    real_read = api._read_upload

    def counting_read(file):
        reads.append(file.filename)
        return real_read(file)

    monkeypatch.setattr(api, "_read_upload", counting_read)
    with client, ThreadPoolExecutor(2) as pool:
        first = pool.submit(_upload, client)
        assert slow.started.wait(5)
        second = pool.submit(_upload, client)
        assert _wait_for(lambda: api._uploads.in_flight == 2)
        time.sleep(0.2)  # give the second one time to read, if it were going to
        try:
            assert len(reads) == 1
        finally:
            slow.release.set()
        assert first.result(timeout=20).status_code == 200 and second.result(timeout=20).status_code == 200
        assert len(reads) == 2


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
