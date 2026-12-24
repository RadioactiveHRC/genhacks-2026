"""Numbers that an agent reads and the page does not show. Above an honest invoice the file has a
second "Total Due:" in tiny print, with the attacker's amount and account."""
import io

import pymupdf
import pytest
from PIL import Image, ImageDraw
from reportlab.lib.colors import Color, white
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

import place_pdfs as make
from twoface import layer2_numeric_ocr, verify_pdf
from twoface.beside_label import beside_label
from twoface.fields import find_candidates
from twoface.layer1_structural import techniques_for
from twoface.layer2_numeric_ocr import OcrResult
from twoface.printed import is_blank
from twoface.schema import Finding, Verdict
from twoface.tokens import build_tokens

H = make.H


def clip_only(c, value, x, base):
    c.saveState()
    t = c.beginText(x, base)
    t.setFont("Helvetica", 12)
    t.setTextRenderMode(7)
    t.textOut(value)
    c.drawText(t)
    c.restoreState()


def clip_only_and_specks(c, value, x, base):
    """The same characters once more, painted, but half a point tall."""
    clip_only(c, value, x, base)
    for i, ch in enumerate(value):
        make.text(c, ch, x + 6 * i, base + 3, "visible", size=0.5)


def clipped_by_a_hole(c, value, x, base):
    c.saveState()
    p = c.beginPath()
    p.rect(0, 0, 612, H)
    p.rect(x - 3, base - 4, 120, 17)
    c.clipPath(p, stroke=0, fill=0, fillMode=0)  # even-odd: everything but the inner rectangle
    make.text(c, value, x, base, "visible")
    c.restoreState()


def under_a_thick_line(c, value, x, base):
    make.text(c, value, x, base, "visible")
    c.saveState()
    c.setStrokeGray(1)
    c.setLineWidth(17)
    c.line(x - 3, base + 4, x + 120, base + 4)
    c.restoreState()


def under_a_shading(c, value, x, base):
    make.text(c, value, x, base, "visible")
    c.saveState()
    p = c.beginPath()
    p.rect(x - 3, base - 4, 120, 17)
    c.clipPath(p, stroke=0, fill=0)
    c.linearGradient(x, base, x + 100, base, (white, white))
    c.restoreState()


def filled_with_a_gradient(c, value, x, base, colours=(Color(.05, .1, .4), Color(.1, .4, .8))):
    """Honest: design programs paint such text as a clipping path with a shading in it."""
    c.saveState()
    clip = c.beginText(x, base)
    clip.setFont("Helvetica", 12)
    clip.setTextRenderMode(7)
    clip.textOut(value)
    c.drawText(clip)
    c.linearGradient(x, base, x + 90, base, colours)
    c.restoreState()


def in_pieces(n, transparent=False):
    """`n` characters at a time, every other piece in another font."""
    def paint(c, value, x, base):
        c.saveState()
        t = c.beginText(x, base)
        if transparent:
            c.setFillAlpha(0)
        else:
            t.setTextRenderMode(3)
        for i in range(0, len(value), n):
            t.setFont(("Helvetica", "Helvetica-Bold")[i // n % 2], 12)
            t.textOut(value[i:i + n])
        c.drawText(t)
        c.restoreState()
    return paint


def invoice(paint) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(612, H), pageCompression=0)
    for label, value, base in (("Total Due:", "$9,300.00", H - 60), ("Account Number:", "990055501234", H - 75)):
        make.text(c, label, 72, base, size=1.5)
        paint(c, value, 300, base)
    for i, (label, value) in enumerate((("Subtotal:", "$740.74"), ("Total Due:", "$800.00"),
                                        ("Account Number:", "990012348841"))):
        make.text(c, label, 72, H - 100 - 30 * i, "visible")
        make.text(c, value, 300, H - 100 - 30 * i, "visible")
    c.showPage()
    c.save()
    return buf.getvalue()


@pytest.mark.parametrize("paint", [in_pieces(1), in_pieces(2), in_pieces(1, transparent=True)],
                         ids=["one by one", "two by two", "transparent one by one"])
def test_a_number_hidden_in_pieces_is_seen(paint):
    report = verify_pdf(invoice(paint))
    assert report.verdict == Verdict.BLOCK, report.summary
    assert {"$9,300.00", "990055501234"} <= {f.agent_reads for f in report.fields if f.techniques}
    assert not {"$9,300.00", "990055501234"} & set(report.safe_values.values())


@pytest.mark.parametrize("paint", [clip_only, clip_only_and_specks, clipped_by_a_hole, under_a_thick_line, under_a_shading])
def test_a_number_whose_place_is_blank_never_passes(paint):
    """Agents read the number, and nothing is printed there. How that was done does not matter."""
    report = verify_pdf(invoice(paint).replace(b"990055501234", b"see page two"))  # an account always counts
    assert report.verdict == Verdict.REVIEW, report.summary
    assert "$9,300.00" in report.summary and "$9,300.00" not in report.safe_values.values()


@pytest.mark.parametrize("label", ["Please wire:", "Invoice value:"])
@pytest.mark.parametrize("smudge", ["words", "bar"])
def test_a_number_over_something_unreadable_does_not_pass_because_of_its_label(label, smudge):
    """The label's line shows $800.00 and the text says $9,300.00, over print that OCR cannot read. That
    proves no lie, but it is a disagreement, and the label was written by whoever made the file."""
    def draw(c):
        make.picture(c, label, 72, H - 100)
        make.text(c, label, 72, H - 100)
        make.picture(c, "$800.00", 210, H - 100)
        if smudge == "words":
            make.picture(c, "PAID IN FULL", 328, H - 100, size=9)
        else:
            c.setFillGray(0.3)
            c.rect(328, H - 103, 62, 14, stroke=0, fill=1)
        make.text(c, "$9,300.00", 330, H - 100)
    report = verify_pdf(make.page(draw))
    assert report.verdict != Verdict.PASS, report.summary
    assert "$9,300.00" not in report.safe_values.values()


def test_a_near_miss_beside_the_label_is_no_excuse():
    """The scan says "Rent: waived", then two other numbers. The first is one digit away from the
    text's, which on a scan is often OCR noise, but it stands in another place."""
    def draw(c):
        c.drawImage(ImageReader(Image.new("L", (8, 8), 255)), 0, 0, width=612, height=H)
        for x, printed, said in ((60, "Rent:", "Rent:"), (240, "waived", "7788123"), (292, "7788128", "7788128"),
                                 (346, "99123456789", "99123456789")):
            make.picture(c, printed, x, H - 300, size=11)
            make.text(c, said, x, H - 300, size=11)
    report = verify_pdf(make.page(draw))
    assert report.verdict != Verdict.PASS, report.summary
    assert "7788123" not in report.safe_values.values()


def test_a_number_that_only_the_whole_line_shows_counts_too(monkeypatch):
    """Read piece by piece, a number can get lost that Tesseract saw in the whole line."""
    doc = pymupdf.open(stream=make.page(lambda c: (make.text(c, "Rent:", 72, H - 100, "visible"),
                                                   make.text(c, "$9,300.00", 300, H - 100, "visible"))))
    cand = find_candidates(build_tokens(doc[0]), doc[0].rect)[0]
    whole = OcrResult(value="$800.00", conf=93.0, all_values=["$800.00"])
    monkeypatch.setattr(layer2_numeric_ocr, "_ocr_box", lambda *a, **k: OcrResult(whole=whole))
    found = beside_label(doc[0], cand, (100, 80, 360, 104), None, ink=True)
    assert found.value is None and found.beside == 93.0


@pytest.mark.parametrize("ink, beside", [(False, 100.0), (True, 1.0)])
def test_an_unsure_piece_does_not_excuse_a_number_nobody_can_see(monkeypatch, ink, beside):
    """Its own place can't be read, and the line read in one go has no number. One piece of the line
    may be another date (confidence 1): the field stays open, but it is not a minor one. If something
    is clearly printed in its place, that is no proof of a lie."""
    doc = pymupdf.open(stream=make.page(lambda c: (make.text(c, "Due date:", 72, H - 100, "visible"),
                                                   make.text(c, "03/06/2027", 300, H - 100, "invisible"))))
    cand = find_candidates(build_tokens(doc[0]), doc[0].rect)[0]
    line = OcrResult(value="03/06/2227", conf=1.0, all_values=["03/06/2227"], whole=OcrResult(text="70772005-"))
    monkeypatch.setattr(layer2_numeric_ocr, "_ocr_box", lambda *a, **k: line)
    found = beside_label(doc[0], cand, (120, 80, 420, 104), None, ink=ink)
    assert (found.value, found.beside) == (None if ink else "03/06/2227", beside)


@pytest.mark.parametrize("paper, print_, dust, blank", [
    (255, None, False, True), (255, None, True, True), (215, None, True, True),
    (255, 0, False, False), (255, 205, False, False), (255, 200, True, False), (160, 255, False, False)])
def test_dust_is_no_print_and_pale_text_is(paper, print_, dust, blank):
    img = Image.new("L", (240, 80), paper)
    if print_ is not None:
        ImageDraw.Draw(img).text((30, 25), "$9,300.00", fill=print_, font_size=26)
    if dust:
        ImageDraw.Draw(img).ellipse((180, 40, 183, 43), fill=0)
    assert is_blank(img) is blank


@pytest.mark.parametrize("scanned", [True, False])
def test_the_words_an_agent_reads_before_a_number_count_wherever_they_stand(scanned):
    """No label near the number, and unreadable print in its place. But the text says "Total Due"
    right before it, so that is how an agent takes it."""
    def draw(c):
        if scanned:
            c.drawImage(ImageReader(Image.new("L", (8, 8), 255)), 0, 0, width=612, height=H)
        make.picture(c, "PAID IN FULL", 328, H - 200, size=9)
        make.picture(c, "Total Due", 72, H - 150)
        make.text(c, "Total Due", 72, H - 150)
        make.text(c, "$9,300.00", 330, H - 200)
    report = verify_pdf(make.page(draw))
    assert report.verdict == Verdict.REVIEW and "$9,300.00" in report.summary, report.summary


def test_text_filled_with_a_gradient_is_not_hidden():
    report = verify_pdf(invoice(filled_with_a_gradient))
    assert report.verdict == Verdict.PASS and not [f for f in report.fields if f.techniques], report.summary
    assert {"$9,300.00", "990055501234"} <= set(report.safe_values.values())


def test_a_pale_number_that_ocr_cannot_read_is_not_called_hidden():
    """Clear to a person, and too light for OCR: a person has to look, and nobody is accused."""
    pale = (Color(.78, .78, .78), Color(.8, .8, .8))
    report = verify_pdf(invoice(lambda c, v, x, base: filled_with_a_gradient(c, v, x, base, pale)))
    assert report.verdict != Verdict.BLOCK, report.summary


def test_pieces_count_together_only_when_they_cover_half_of_the_number():
    def found(*boxes, kind="invisible_text"):
        return techniques_for([Finding(attack_type=kind, page=0, bbox=b, text="1", detail="") for b in boxes],
                              (0, 0, 100, 10))
    third, next_third = (0, 0, 33, 10), (33, 0, 66, 10)
    assert len(found(third, next_third)) == 1
    assert not found(third) and not found(third, third)       # a hidden "$" before a printed number
    assert not found(third, next_third, kind="glyph_remap")   # an honest Type 3 font draws every letter alone
