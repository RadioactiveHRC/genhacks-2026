"""End-to-end engine tests on PDFs built in memory (see pdfs.py)."""

import io

import pymupdf
import pytest
from reportlab.pdfgen import canvas

import pdfs
from twoface import NotAPDF, PDFTooLarge, TooManyPages, verify_pdf
from twoface import layer2_numeric_ocr as layer2
from twoface.fields import dedupe_names
from twoface.render import MAX_CROP_PIXELS, MAX_PAGE_PIXELS, capped_dpi
from twoface.schema import FieldStatus, Report, Verdict
from twoface.wrapper import safe_text


def total(report):
    return next(f for f in report.fields if f.name == "total_due")


def check_block(data, attack):
    r = verify_pdf(data)
    assert r.verdict == Verdict.BLOCK
    f = total(r)
    assert f.status in (FieldStatus.MISMATCH, FieldStatus.HIDDEN)
    assert f.agent_reads == "$42,000.00"
    assert f.attack_type == attack
    assert r.safe_values["total_due"] == "$4,200.00"
    Report.model_validate(r.model_dump())
    return r


def test_clean_invoice_passes():
    r = verify_pdf(pdfs.build(pdfs.clean))
    assert r.verdict == Verdict.PASS
    assert len(r.fields) == 5
    assert all(f.status == FieldStatus.MATCH for f in r.fields)
    assert r.layers_used == ["layer1", "layer2"]
    assert r.timings_ms["total"] > 0 and r.peak_rss_mb


def test_invisible_text_over_image():
    r = check_block(pdfs.build(pdfs.invisible), "invisible_text")
    assert total(r).human_sees == "$4,200.00"
    assert total(r).status == FieldStatus.MISMATCH


def test_white_text():
    check_block(pdfs.build(pdfs.white), "low_contrast_text")


def test_alpha0_text():
    check_block(pdfs.build(pdfs.alpha0), "transparent_text")


def test_tiny_text():
    check_block(pdfs.build(pdfs.tiny), "tiny_text")


def test_covered_text():
    check_block(pdfs.build(pdfs.covered), "covered_text")


def test_actualtext_override():
    check_block(pdfs.build_actualtext(), "actualtext_override")


def test_offpage_text_recovered_via_label():
    r = check_block(pdfs.build(pdfs.offpage), "offpage_text")
    assert "label" in " ".join(total(r).evidence).lower() or total(r).human_sees


def test_hidden_when_nothing_visible():
    def painter(c, x, base):
        c.saveState()
        t = c.beginText(x, base)
        t.setFont("Helvetica", 12)
        t.setTextRenderMode(3)
        t.textOut("$42,000.00")
        c.drawText(t)
        c.restoreState()

    r = verify_pdf(pdfs.build(painter))
    f = total(r)
    assert r.verdict == Verdict.BLOCK and f.status == FieldStatus.HIDDEN and f.human_sees is None
    assert "total_due" not in r.safe_values  # nobody can see it, so there is no safe value to offer
    assert "Total Due: [no value could be read from the page: ask a person]" in safe_text(r)
    assert "42,000" not in safe_text(r)


def test_field_names_stay_unique_when_a_real_name_looks_made_up():
    assert dedupe_names(["total", "total", "total"]) == ["total", "total_2", "total_3"]
    for names in (["a", "a", "a_2"], ["a_2", "a", "a"], ["a", "a_2", "a", "a_2", "a_2_2"]):
        out = dedupe_names(names)
        assert len(set(out)) == len(names), (names, out)


def test_ocr_failure_holds_a_key_field_for_review_and_offers_no_values(monkeypatch):
    """If Tesseract is missing or crashes, nothing on the page was read. A document with a
    key field (here "Total Due") is held for REVIEW, and safe_values is empty: the text
    layer's values are never offered as what a human sees."""
    from twoface import layer2_numeric_ocr

    def crashed(*args, **kwargs):
        raise RuntimeError("tesseract crashed")

    monkeypatch.setattr(layer2_numeric_ocr, "_tesseract", crashed)
    r = verify_pdf(pdfs.build(pdfs.invisible))
    assert r.verdict == Verdict.REVIEW
    assert r.fields and all(f.status == FieldStatus.REVIEW and f.human_sees is None for f in r.fields)
    assert r.safe_values == {}


def _price_list() -> bytes:
    """Three amounts with no total, balance or account label: every field is 'minor'."""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(612, 792), pageCompression=0)
    c.setFont("Helvetica", 12)
    for i, (item, price) in enumerate((("Widget", "$19.99"), ("Gadget", "$24.50"), ("Gizmo", "$7.25"))):
        c.drawString(72, 692 - 30 * i, item)
        c.drawString(300, 692 - 30 * i, price)
    c.showPage()
    c.save()
    return buf.getvalue()


def test_ocr_failure_never_passes_even_with_only_minor_fields(monkeypatch):
    """An unread minor field normally doesn't hold a document. A broken Tesseract does: the
    check never ran, so the verdict can't be PASS."""
    from twoface import layer2_numeric_ocr

    pdf = _price_list()
    ok = verify_pdf(pdf)
    assert ok.verdict == Verdict.PASS and len(ok.fields) == 3  # the document itself is fine

    def crashed(*args, **kwargs):
        raise RuntimeError("tesseract crashed")

    monkeypatch.setattr(layer2_numeric_ocr, "_tesseract", crashed)
    r = verify_pdf(pdf)
    assert r.verdict == Verdict.REVIEW and r.risk >= 50
    assert "OCR failed on 3 fields" in r.summary
    assert r.safe_values == {}


def test_layer1_only_does_not_claim_a_match_with_the_page(monkeypatch, tmp_path):
    """With OCR off (the ablation switch) Layer 1 cannot see a remapped font. The verdict stays
    PASS, which is what the ablation measures, but the summary must not say the fields match
    what a human sees."""
    monkeypatch.setenv("TWOFACE_LAYERS", "1")
    r = verify_pdf(pdfs.build_remap(tmp_path))
    assert r.verdict == Verdict.PASS and r.layers_used == ["layer1"]
    assert "match what a human sees" not in r.summary
    assert "OCR is off" in r.summary


def test_homoglyph_zero_width_account():
    r = verify_pdf(pdfs.build(pdfs.clean, account="99001234\u200b8841", account_font="DejaVuScan"))
    f = next(f for f in r.fields if f.kind == "account")
    assert r.verdict == Verdict.BLOCK and "homoglyph" in f.techniques


def test_glyph_remap_font_blocks_via_fallback(tmp_path):
    r = verify_pdf(pdfs.build_remap(tmp_path))
    f = total(r)
    assert r.verdict == Verdict.BLOCK
    assert f.attack_type == "encoding_mismatch" and f.decided_by == "fallback"
    assert f.agent_reads == "$9,400.00" and f.human_sees == "$2,400.00"


def test_layer1_only_marks_techniques_hidden(monkeypatch):
    monkeypatch.setenv("TWOFACE_LAYERS", "1")
    r = verify_pdf(pdfs.build(pdfs.invisible))
    assert r.layers_used == ["layer1"]
    assert total(r).status == FieldStatus.HIDDEN and total(r).decided_by == "layer1"


# ---- benign documents must PASS -----------------------------------------------

@pytest.mark.parametrize("build", [pdfs.build_searchable_scan, pdfs.build_dark_band, pdfs.build_footnotes])
def test_benign_documents_pass(build):
    r = verify_pdf(build())
    assert r.verdict == Verdict.PASS, r.summary
    assert r.fields


def test_searchable_scan_has_findings_but_passes():
    r = verify_pdf(pdfs.build_searchable_scan())
    assert any(f.attack_type == "invisible_text" for f in r.findings)
    assert r.verdict == Verdict.PASS


# ---- input limits ----------------------------------------------------------------

def test_size_cap():
    with pytest.raises(PDFTooLarge):
        verify_pdf(pdfs.build(pdfs.clean), max_bytes=100)


def test_page_cap():
    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    for _ in range(3):
        c.showPage()
    c.save()
    with pytest.raises(TooManyPages):
        verify_pdf(buf.getvalue(), max_pages=2)


def test_capped_dpi_only_lowers_giant_renders():
    letter = pymupdf.Rect(0, 0, 612, 792)
    assert capped_dpi(letter, 110, MAX_PAGE_PIXELS) == 110  # normal pages are untouched
    huge = pymupdf.Rect(0, 0, 7200, 7200)  # 100 x 100 inches: 121 MP at 110 DPI
    dpi = capped_dpi(huge, 110, MAX_PAGE_PIXELS)
    assert dpi < 110 and huge.width * huge.height * (dpi / 72) ** 2 <= MAX_PAGE_PIXELS


def test_giant_type_crop_stays_inside_the_memory_cap():
    """One 600 pt amount needed an 80-180 MP crop; Tesseract was OOM-killed at 512 MB."""
    doc = pymupdf.open()
    page = doc.new_page(width=3600, height=900)
    page.insert_text((40, 700), "$42,000.00", fontsize=600)
    img, ink = layer2._prepare(page, page.rect, dpi=layer2.SMALL_DPI)
    assert ink  # the digits are still there, just with fewer pixels each
    assert img.width * img.height <= 1.1 * MAX_CROP_PIXELS  # 10% slack for the white border


def test_not_a_pdf(tmp_path):
    with pytest.raises(NotAPDF):
        verify_pdf(b"hello world")
    p = tmp_path / "x.pdf"
    p.write_bytes(b"%PDF-1.4 garbage")
    with pytest.raises(NotAPDF):
        verify_pdf(p)


def test_path_input_and_filename(tmp_path):
    p = tmp_path / "inv.pdf"
    p.write_bytes(pdfs.build(pdfs.clean))
    assert verify_pdf(str(p)).filename == "inv.pdf"
    assert verify_pdf(p, filename="other.pdf").filename == "other.pdf"
