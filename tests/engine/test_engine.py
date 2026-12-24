"""End-to-end engine tests on PDFs built in memory (see pdfs.py)."""

import io

import pymupdf
import pytest
from reportlab.pdfgen import canvas

import pdfs
from twoface import NotAPDF, PDFTooLarge, TooManyPages, engine, fields, render, tokens, verify_pdf
from twoface import layer2_numeric_ocr as layer2
from twoface.errors import SettingError, TwoFaceError
from twoface.fields import dedupe_names
from twoface.render import MAX_CROP_PIXELS, MAX_PAGE_PIXELS, capped_dpi, render_page_png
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
    assert "Total Due: [no value confirmed on the page: ask a person]" in safe_text(r)
    assert "42,000" not in safe_text(r)


def test_field_names_stay_unique_when_a_real_name_looks_made_up():
    assert dedupe_names(["total", "total", "total"]) == ["total", "total_2", "total_3"]
    for names in (["a", "a", "a_2"], ["a_2", "a", "a"], ["a", "a_2", "a", "a_2", "a_2_2"]):
        out = dedupe_names(names)
        assert len(set(out)) == len(names), (names, out)


def test_a_made_up_name_never_takes_the_name_a_field_really_has():
    """The second "Total" must not be called total_2 when a "Total 2" comes later: that
    field would lose its own name, and safe_values would show one value under the other's."""
    assert dedupe_names(["total", "total", "total_2"]) == ["total", "total_3", "total_2"]
    assert dedupe_names(["total_2", "total", "total"]) == ["total_2", "total", "total_3"]
    assert dedupe_names(["a", "a_2", "a", "a_2", "a_2_2"]) == ["a", "a_2", "a_3", "a_2_3", "a_2_2"]
    assert dedupe_names(["total", "total", "total_2", "total_2"]) == ["total", "total_3", "total_2", "total_2_2"]
    # find_candidates calls an unlabelled amount "amount_1". That name is made up as well,
    # so a field labelled "Amount 1" keeps it, wherever the two stand.
    assert dedupe_names(["amount_1", "amount_1"], [True, False]) == ["amount_1_2", "amount_1"]
    assert dedupe_names(["amount_1", "amount_1"], [False, True]) == ["amount_1", "amount_1_2"]
    assert dedupe_names(["amount_1", "amount_2"], [True, True]) == ["amount_1", "amount_2"]


def test_the_engine_tells_dedupe_names_which_names_it_made_up(monkeypatch):
    """Without the second argument an unlabelled amount could take a labelled field's name."""
    seen = {}

    def spy(names, made_up=None):
        seen["made_up"] = made_up
        return dedupe_names(names, made_up)

    monkeypatch.setattr(engine, "dedupe_names", spy)
    report = verify_pdf(pdfs.build_footnotes())
    assert report.fields and seen["made_up"] == [not f.label for f in report.fields]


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
    assert r.summary == "REVIEW: OCR failed on 3 of 3 financial fields, so the page could not confirm them."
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


@pytest.mark.parametrize("value", ["12", "1;2", "one", "1,2,4", "0", "1 2", "1,,x", "layer2", "1,2,3,33"])
def test_a_layers_value_we_do_not_know_is_an_error_not_a_silent_off(monkeypatch, value):
    """"12" (a missing comma) used to leave no layer 2 in the set: OCR never ran, and nothing said so."""
    monkeypatch.setenv("TWOFACE_LAYERS", value)
    with pytest.raises(SettingError, match="TWOFACE_LAYERS"):
        verify_pdf(pdfs.build(pdfs.invisible))
    with pytest.raises(SettingError):  # and before the file is looked at: it is not the file's fault
        verify_pdf(b"this is not a PDF")
    assert not issubclass(SettingError, TwoFaceError)  # so the API can never answer it with a 422


@pytest.mark.parametrize("program", ["/no/such/tesseract", "/bin/echo"])  # missing, or not Tesseract at all
def test_ocr_switched_on_with_no_tesseract_to_run_is_an_error_not_a_quiet_review(monkeypatch, program):
    """It used to start, list layer 2 as running, and answer REVIEW for every number."""
    import pytesseract

    monkeypatch.setattr(layer2, "_tesseract_answers", False)
    monkeypatch.setattr(pytesseract.pytesseract, "tesseract_cmd", program)
    for value in ("", "1,2", "2", "3", "1,2,3"):
        monkeypatch.setenv("TWOFACE_LAYERS", value)
        with pytest.raises(SettingError, match="tesseract program cannot be run"):
            engine.layers_in_use()
        with pytest.raises(SettingError):  # before the file is looked at: it is not the file's fault
            verify_pdf(b"this is not a PDF")
    assert layer2._tesseract_answers is False  # a failure is not remembered as a yes
    monkeypatch.setenv("TWOFACE_LAYERS", "1")  # layer 1 needs no Tesseract
    assert engine.layers_in_use() == ["layer1"]
    assert verify_pdf(pdfs.build(pdfs.clean)).layers_used == ["layer1"]


def test_tesseract_is_asked_for_once_not_on_every_check(monkeypatch):
    import pytesseract

    asked: list[int] = []
    monkeypatch.setattr(layer2, "_tesseract_answers", False)
    monkeypatch.setattr(pytesseract, "get_tesseract_version", lambda: asked.append(1))
    monkeypatch.delenv("TWOFACE_LAYERS", raising=False)
    for _ in range(3):
        assert engine.layers_in_use() == ["layer1", "layer2"]
    assert asked == [1]  # the health check asks on every call, so the answer is kept


@pytest.mark.parametrize("value, used", [
    (None, ["layer1", "layer2"]), ("", ["layer1", "layer2"]), (" ", ["layer1", "layer2"]),
    ("1", ["layer1"]), ("1,", ["layer1"]), ("1,2", ["layer1", "layer2"]), (" 1 , 2 ", ["layer1", "layer2"]),
    ("2", ["layer1", "layer2"]), ("2,1", ["layer1", "layer2"]),
    ("1,2,3", ["layer1", "layer2"]), ("3", ["layer1", "layer2"]),  # no vision key here, so no layer 3
])
def test_the_layers_setting_decides_what_runs(monkeypatch, value, used):
    if value is not None:
        monkeypatch.setenv("TWOFACE_LAYERS", value)
    assert engine.layers_in_use() == used


def test_a_report_lists_the_layers_that_health_would(monkeypatch):
    for value in ("1", "2"):
        monkeypatch.setenv("TWOFACE_LAYERS", value)
        assert verify_pdf(pdfs.build(pdfs.invisible)).layers_used == engine.layers_in_use()


def test_layer3_is_listed_only_with_a_provider_and_its_key(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("TWOFACE_VISION_PROVIDER", "gemini")
    assert engine.layers_in_use() == ["layer1", "layer2"]  # a provider with no key cannot run
    monkeypatch.setenv("GEMINI_API_KEY", "not-a-real-key")
    assert engine.layers_in_use() == ["layer1", "layer2", "layer3"]
    assert engine.layers_in_use(use_vision=False) == ["layer1", "layer2"]
    monkeypatch.setenv("TWOFACE_LAYERS", "3")
    assert engine.layers_in_use() == ["layer1", "layer2", "layer3"]  # layer 3 reads layer 2's crops
    monkeypatch.setenv("TWOFACE_LAYERS", "1,2")
    assert engine.layers_in_use() == ["layer1", "layer2"]


def test_a_layer_that_is_off_really_does_not_run(monkeypatch, tmp_path):
    """The report's list and what runs come from one place. Layer 3 matters most: it sends a
    crop of the document to another company, so "off" must mean that nothing is sent."""
    ocr_runs, crops_sent = [], []
    real_ocr = engine.read_candidate
    monkeypatch.setattr(engine, "read_candidate", lambda page, cand, *rest: ocr_runs.append(cand) or real_ocr(page, cand, *rest))
    monkeypatch.setattr(engine.layer3_vision, "read_value", lambda png, kind: crops_sent.append(kind))
    monkeypatch.setenv("TWOFACE_VISION_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "not-a-real-key")
    remap = pdfs.build_remap(tmp_path)  # OCR and the text layer disagree: the case layer 3 is asked about

    monkeypatch.setenv("TWOFACE_LAYERS", "1")
    assert verify_pdf(remap).layers_used == ["layer1"] and not ocr_runs and not crops_sent
    monkeypatch.setenv("TWOFACE_LAYERS", "1,2")
    assert verify_pdf(remap).layers_used == ["layer1", "layer2"] and ocr_runs and not crops_sent
    monkeypatch.setenv("TWOFACE_LAYERS", "1,2,3")
    assert verify_pdf(remap, use_vision=False).layers_used == ["layer1", "layer2"] and not crops_sent
    assert verify_pdf(remap).layers_used == ["layer1", "layer2", "layer3"] and crops_sent


def test_peak_memory_is_in_megabytes_on_linux_and_on_a_mac():
    assert engine._megabytes(350 * 1024, "linux") == 350.0  # Linux counts in kilobytes
    assert engine._megabytes(350 * 1024 * 1024, "darwin") == 350.0  # macOS counts in bytes
    # And on whatever machine runs this: a Mac used to report about 200,000 "MB" here.
    assert 1 < verify_pdf(pdfs.build(pdfs.invisible)).peak_rss_mb < 16_384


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

def test_a_dense_page_is_not_compared_word_by_word_with_itself(monkeypatch):
    """A page of 1,154 words took over a second before any OCR: each word was held against every
    other one, twice, and a label was searched for each word and not only for each number."""
    page = pymupdf.open().new_page(width=612, height=792)
    for row in range(60):
        page.insert_text((40, 40 + 12 * row), "Paper, white, 500 sheets a box", fontsize=8)
        page.insert_text((400, 40 + 12 * row), f"$1,204.{row:02d}", fontsize=8)
    compared, searched, find_label = [], [], fields._find_label
    monkeypatch.setattr(tokens, "iou", lambda a, b: compared.append(a) or 0.0)
    monkeypatch.setattr(fields, "_find_label", lambda t, *a: searched.append(t.agent_text) or find_label(t, *a))
    words = tokens.build_tokens(page)
    found = fields.find_candidates(words, tuple(page.rect))
    assert len(words) == 420 and all(w.agent_text == w.raw_text for w in words) and not compared
    assert searched == [c.token.agent_text for c in found] == [f"$1,204.{row:02d}" for row in range(60)]


def test_words_at_one_place_are_still_matched_one_to_one():
    """The same number twice at one place, and a word whose text /ActualText changes."""
    page = pymupdf.open(stream=pdfs.raw_pdf(
        b"BT /F1 12 Tf 50 700 Td (Total: $5.00) Tj ET BT /F1 12 Tf 50 600 Td (Due:) Tj ET "
        b"/Span <</ActualText ($9.00)>> BDC BT /F1 12 Tf 90 600 Td ($5.00) Tj ET EMC "
        b"BT /F1 12 Tf 50 500 Td (Net: $7.00) Tj ET BT /F1 12 Tf 50.4 500 Td (Net: $7.00) Tj ET"))[0]
    words = [(w.agent_text, w.raw_text) for w in tokens.build_tokens(page)]
    assert words.count(("$9.00", "$5.00")) == 1 and words.count(("$5.00", "$5.00")) == 1, words
    assert words.count(("$7.00", "$7.00")) == 2 and len(words) == 8, words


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


def test_a_drawn_picture_stays_in_mupdfs_store_after_its_document_is_closed():
    """Why free_pdf_cache is called after a document is closed. If MuPDF ever gives this
    memory back by itself, this test fails, and those calls (the ones in a `finally`) can go.
    The calls after each page stay either way: they keep one open document from holding the
    pictures of all its pages at once."""
    pymupdf.TOOLS.store_shrink(100)
    with pymupdf.open(stream=pdfs.build_picture_pages(side=800), filetype="pdf") as doc:
        doc[0].get_pixmap(dpi=110)
    try:
        assert pdfs.mupdf_store_bytes() >= 800 * 800  # the decoded picture, with no document left to use it
    finally:
        pymupdf.TOOLS.store_shrink(100)


def test_a_checked_document_leaves_nothing_in_mupdfs_store(monkeypatch):
    """Each big upload used to leave its decoded pictures behind; at 512 MB a dozen of them
    got the server killed. The store must be empty before each page and after the document."""
    at_page_start: list[int] = []
    after_ocr: list[int] = []
    real_tokens, real_read = engine.build_tokens, engine.read_candidate

    def tokens(page):
        at_page_start.append(pdfs.mupdf_store_bytes())
        return real_tokens(page)

    def read(page, cand, budget):
        out = real_read(page, cand, budget)
        after_ocr.append(pdfs.mupdf_store_bytes())
        return out

    monkeypatch.setattr(engine, "build_tokens", tokens)
    monkeypatch.setattr(engine, "read_candidate", read)
    pymupdf.TOOLS.store_shrink(100)
    report = verify_pdf(pdfs.build_picture_pages(pages=3))
    assert len(report.pages) == 3 and len(report.fields) == 3
    assert len(after_ocr) == 3 and min(after_ocr) > 0  # each page did put something in the store
    assert at_page_start == [0, 0, 0]  # and the page before it had been cleared away
    assert pdfs.mupdf_store_bytes() == 0


def test_a_failed_check_leaves_nothing_in_mupdfs_store(monkeypatch):
    def fail_after_reading(page, cand, budget):
        layer2.read_candidate(page, cand, budget)
        raise RuntimeError("the check broke after a page was drawn")

    monkeypatch.setattr(engine, "read_candidate", fail_after_reading)
    pymupdf.TOOLS.store_shrink(100)
    with pytest.raises(RuntimeError):
        verify_pdf(pdfs.build_picture_pages())
    assert pdfs.mupdf_store_bytes() == 0


def test_render_page_png_leaves_nothing_in_mupdfs_store():
    pymupdf.TOOLS.store_shrink(100)
    assert render_page_png(pdfs.build_picture_pages(), 0).startswith(b"\x89PNG")
    assert pdfs.mupdf_store_bytes() == 0


@pytest.mark.parametrize("what", pdfs.MUPDF_GIVES_UP)
def test_a_pdf_mupdf_gives_up_on_is_reported_as_unreadable(what):
    """These files open and then fail inside MuPDF. Callers get the error they can show
    someone, not MuPDF's own, and the store is left empty."""
    with pytest.raises(NotAPDF, match="could not be read") as raised:
        verify_pdf(pdfs.MUPDF_GIVES_UP[what])
    assert render.is_mupdf_error(raised.value.__cause__)
    assert pdfs.mupdf_store_bytes() == 0
    assert verify_pdf(pdfs.raw_pdf()).verdict == Verdict.PASS  # the same file with nothing wrong in it


@pytest.mark.parametrize("bug", [KeyError("kind"), RuntimeError("a bug of ours"), RuntimeError("barcode=5: not MuPDF's")])
def test_a_bug_in_the_engine_is_not_reported_as_a_bad_pdf(monkeypatch, bug):
    def broken(page):
        raise bug

    monkeypatch.setattr(engine, "build_tokens", broken)
    with pytest.raises(type(bug)) as raised:
        verify_pdf(pdfs.build(pdfs.clean))
    assert raised.value is bug and not render.is_mupdf_error(bug)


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
