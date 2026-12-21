"""API tests in mock mode (no engine needed)."""

import threading
from concurrent.futures import ThreadPoolExecutor

import pymupdf
import pytest
from fastapi.testclient import TestClient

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
