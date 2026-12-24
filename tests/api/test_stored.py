"""The demo reports that the Docker image makes while it is built (twoface/stored.py)."""

import json
import shutil

import pytest
from fastapi.testclient import TestClient

from twoface import api, sandbox, stored
from twoface.errors import SettingError

pytestmark = pytest.mark.skipif(not shutil.which("tesseract"), reason="needs Tesseract")
IDS = {s["id"]: s["expected_verdict"] for s in api.SCENARIOS}


@pytest.fixture(scope="module")
def built():
    return stored.build()


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    for name in ("TWOFACE_MOCK", "TWOFACE_LAYERS", "TWOFACE_VISION_PROVIDER", "TWOFACE_AGENT_LLM",
                 "TWOFACE_SANDBOX", stored.SETTING):
        monkeypatch.delenv(name, raising=False)

    def forget():
        stored._reports.clear()
        for name in ("_verify_cache", "_agent_cache", "_pdf_cache", "_assets_cache"):
            getattr(api, name, {}).clear()
    forget()
    yield
    forget()


@pytest.fixture()
def live_checks(monkeypatch):
    """The files that the API sends to the engine, once the server has started."""
    real, names = api.verify_pdf, []

    def counting(source, **kw):
        if "filename" in kw:  # the start-up probe gives none
            names.append(kw["filename"])
        return real(source, **kw)
    monkeypatch.setattr(api, "verify_pdf", counting)
    return names


def use(monkeypatch, tmp_path, kept) -> None:
    path = tmp_path / "demos.json"
    path.write_text(kept if isinstance(kept, str) else json.dumps(kept))
    monkeypatch.setenv(stored.SETTING, str(path))


def said(report: dict) -> dict:
    """A report without what the check cost, which is measured each time."""
    return {k: v for k, v in report.items() if k not in ("timings_ms", "peak_rss_mb")}


def test_the_demo_routes_use_the_stored_reports_and_uploads_do_not(monkeypatch, tmp_path, built, live_checks):
    use(monkeypatch, tmp_path, built)
    with TestClient(api.app) as client:
        assert client.get("/api/health").json()["stored_demos"] is True
        for sid, verdict in IDS.items():
            pdf = client.get(f"/api/scenarios/{sid}/pdf").content
            answer = client.post(f"/api/scenarios/{sid}/verify").json()
            assert answer["report"]["verdict"] == verdict and answer["report"]["filename"] == f"{sid}.pdf"
            assert answer["report"] == built["reports"][stored._key(pdf)]
            assert answer["pages"][0]["image"].startswith("data:image/png") and "mock" not in answer
            blocked = client.post(f"/api/scenarios/{sid}/agent?guard=true").json()["action"] == "BLOCKED"
            assert blocked is (verdict == "BLOCK")
        assert live_checks == []
        # The same bytes, uploaded, are checked for real, and get the same answer.
        sent = client.post("/api/verify", files={"file": ("benign-invoice.pdf", pdf, "application/pdf")}).json()
        assert live_checks == ["benign-invoice.pdf"] and said(sent["report"]) == said(answer["report"])


def test_without_the_setting_the_demos_are_checked_live(live_checks):
    with TestClient(api.app) as client:
        assert client.get("/api/health").json()["stored_demos"] is False
        assert client.post("/api/scenarios/benign-invoice/verify").json()["report"]["verdict"] == "PASS"
    assert live_checks == ["benign-invoice.pdf"]


@pytest.mark.parametrize("change", ["layers", "files"])
def test_reports_that_do_not_fit_this_server_are_not_used(monkeypatch, tmp_path, built, live_checks, change):
    if change == "layers":
        monkeypatch.setenv("TWOFACE_LAYERS", "1")  # the reports were made with OCR
        use(monkeypatch, tmp_path, built)
    else:
        use(monkeypatch, tmp_path, {**built, "reports": dict(list(built["reports"].items())[:2])})
    with TestClient(api.app) as client:
        assert client.get("/api/health").json()["stored_demos"] is False
        report = client.post("/api/scenarios/benign-invoice/verify").json()["report"]
    assert live_checks == ["benign-invoice.pdf"]
    assert report["layers_used"] == (["layer1"] if change == "layers" else ["layer1", "layer2"])


@pytest.mark.parametrize("kept", [None, "", "not json", "[]", '{"layers": []}', '{"layers": [], "reports": {"a": {}}}'])
def test_a_file_that_cannot_be_used_stops_the_start(monkeypatch, tmp_path, kept):
    if kept is None:
        monkeypatch.setenv(stored.SETTING, str(tmp_path / "missing.json"))
    else:
        use(monkeypatch, tmp_path, kept)
    with pytest.raises(SettingError, match=stored.SETTING):
        with TestClient(api.app):
            pass


def test_a_demo_with_the_wrong_verdict_fails_the_build(monkeypatch):
    monkeypatch.setattr(stored, "SCENARIOS", [{"id": "benign-invoice", "expected_verdict": "BLOCK"}])
    with pytest.raises(SystemExit, match="expected BLOCK"):
        stored.build()


def test_the_image_makes_the_file_that_it_names():
    """Read from the file: no test builds the image."""
    steps = (sandbox.ROOT / "Dockerfile").read_text().replace("\\\n", " ").splitlines()
    made = steps.index("RUN python -m twoface.stored /app/stored-demos.json")
    assert steps.index("USER app") < made < steps.index(f"ENV {stored.SETTING}=/app/stored-demos.json")
