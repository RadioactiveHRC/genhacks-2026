"""Tesseract as a library (twoface/ocr_library.py) must read exactly what the program reads."""

import shutil

import pytest
from PIL import Image

from attacks.scenarios import SCENARIOS, scenario_pdf
from twoface import layer2_numeric_ocr as layer2
from twoface import ocr_library, verify_pdf
from twoface.errors import SettingError

pytestmark = pytest.mark.skipif(not shutil.which("tesseract"), reason="needs Tesseract")


@pytest.fixture()
def library(monkeypatch):
    """The library switched on for one test. (Loaded once: the model stays in memory.)"""
    if not ocr_library.load():
        pytest.skip("no Tesseract library here")
    api = ocr_library._api
    yield ocr_library
    monkeypatch.undo()
    ocr_library._api = api


@pytest.fixture(autouse=True)
def _off_afterwards():
    yield
    ocr_library._api = None


def said(report) -> dict:
    return report.model_dump(exclude={"timings_ms", "peak_rss_mb"})


@pytest.mark.parametrize("sid", [s["id"] for s in SCENARIOS])
def test_a_report_is_the_same_as_with_the_program(library, monkeypatch, sid):
    import pytesseract

    pdf = scenario_pdf(sid)
    monkeypatch.setattr(pytesseract, "image_to_data", lambda *a, **k: pytest.fail("the program was started"))
    loaded = said(verify_pdf(pdf, filename="a.pdf"))
    monkeypatch.undo()
    ocr_library._api = None
    assert loaded == said(verify_pdf(pdf, filename="a.pdf"))


def test_it_is_the_version_of_the_program(library):
    import pytesseract

    assert library.version().startswith(str(pytesseract.get_tesseract_version()))


def test_a_run_past_its_time_ends_ocr_for_the_document(library):
    budget = layer2.OcrBudget()
    with pytest.MonkeyPatch.context() as patch, pytest.raises(layer2.OcrBudgetSpent):
        patch.setattr(layer2, "TESSERACT_TIMEOUT", 0)
        layer2._tesseract(Image.new("L", (200, 60), 255), "amount", budget=budget)
    assert budget.spent


def test_a_blank_picture_reads_as_nothing(library):
    assert layer2._tesseract(Image.new("L", (200, 60), 255), "amount") == ("", 0.0, [])


def test_without_the_library_the_program_is_used(monkeypatch):
    monkeypatch.setattr(ocr_library, "NAMES", ("no-such-library.so",))
    monkeypatch.setattr(ocr_library, "_api", None)
    assert ocr_library.load() is False and not ocr_library.in_use()
    assert verify_pdf(scenario_pdf("benign-invoice")).verdict.value == "PASS"


def test_a_missing_program_still_stops_the_start(monkeypatch):
    monkeypatch.setattr(layer2, "_tesseract_answers", False)
    monkeypatch.setattr("pytesseract.get_tesseract_version", lambda: (_ for _ in ()).throw(OSError()))
    with pytest.raises(SettingError):
        layer2.require_tesseract()
