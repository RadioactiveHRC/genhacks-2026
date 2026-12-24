"""Is the engine looking at the right number, and the right label, on the page?"""
import pymupdf
import pytest
from PIL import Image, ImageDraw

import place_pdfs as make
from twoface import layer2_numeric_ocr as layer2
from twoface import verify_pdf
from twoface.fields import Candidate
from twoface.label_check import same_label
from twoface.layer2_numeric_ocr import NOT_CHECKED, OcrResult
from twoface.printed import drop_cut_lines
from twoface.reconcile import reconcile_field
from twoface.schema import FieldStatus, Verdict
from twoface.tokens import Token


def of(report, said):
    """The fields in which an agent reads `said`."""
    found = [f for f in report.fields if f.agent_reads == said]
    assert found, [f.agent_reads for f in report.fields]
    return found


def assert_not_confirmed(pdf, said):
    report = verify_pdf(pdf)
    assert report.verdict != Verdict.PASS, report.summary
    assert said not in report.safe_values.values()
    return report


# --- two printed numbers are never one ------------------------------------------------

@pytest.mark.parametrize("page", [
    dict(), dict(how="transparent"), dict(how="white"), dict(size=8), dict(size=18, gap=30), dict(font="tiro"),
    dict(font="cour"), dict(gap=14), dict(gap=40), dict(gap=80), dict(gap=140), dict(gray=0.55), dict(gap=14, rule=True),
    dict(left="$4"), dict(label="Net Pay:"), dict(left="12", right="750.50", said="$12,750.50"),
    dict(left="42", right="000.00", said="$42,000.00"),
    dict(left="99001", right="2348841", said="990012348841", label="Account Number:"),
], ids=str)
def test_two_printed_numbers_do_not_confirm_one_hidden_number(page):
    pdf = make.two_cells(**page)
    said = page.get("said", "$4,200.00")
    report = verify_pdf(pdf)
    assert report.verdict != Verdict.PASS, report.summary
    assert of(report, said)[0].status != FieldStatus.MATCH


@pytest.mark.parametrize("spacing", [0, 2, 4, 7, 11])
@pytest.mark.parametrize("font", ["helv", "cour"])
def test_a_number_printed_with_wide_letter_spacing_is_one_number(spacing, font):
    report = verify_pdf(make.spaced_scan(spacing=spacing, font=font))
    assert report.verdict == Verdict.PASS, report.summary
    assert [f.status for f in of(report, "4,200.00")] == [FieldStatus.MATCH]


# --- the number beside a label --------------------------------------------------------

@pytest.mark.parametrize("printed, more", [
    ([("$4,200.00", 150), ("$9,300.00", 270)], {}),
    ([("$4,200.00", 150), ("Limit 9,300.00", 270)], {}),
    ([("4,200.00", 150), ("9,300.00", 270)], {}),
    ([("$4,200.00", 150), ("$9,300.00", 215)], {}),
    ([("$4,200.00 $9,300.00", 150)], {}),
    ([("4200", 150), ("$9,300.00", 240)], {}),
    ([("$4,200.00", 150), ("$9,300.00", 270)], dict(size=9, font="tiro")),
    ([("$4,200.00", 170), ("$9,300.00", 290)], dict(size=16)),
    ([("$4,200.00", 160), ("$9,300.00", 285)], dict(label="Amount Due:", font="cour")),
    ([("$4,200.00", 150), ("$9,300.00", 270)], dict(label="Net Pay:")),
    ([("Credit limit:", 180), ("$9,300.00", 262)], dict(below="$4,200.00")),
    ([("Credit limit:", 136), ("$9,300.00", 240)], dict(below="$4,200.00")),
    ([("Limit", 136), ("$9,300.00", 200)], dict(below="$4,200.00")),
    ([("990077348841", 175), ("990012348842", 275)], dict(label="Account Number:", said="990012348842")),
])
def test_only_the_number_next_to_the_label_can_confirm_a_number_off_the_page(printed, more):
    assert_not_confirmed(make.off_the_page(*printed, **more), more.get("said", "$9,300.00"))


def test_the_first_number_after_the_label_shows_that_one_off_the_page_is_a_lie():
    report = verify_pdf(make.off_the_page(("$4,200.00", 150), ("$9,300.00", 270)))
    field = of(report, "$9,300.00")[0]
    assert field.status == FieldStatus.MISMATCH and field.human_sees == "$4,200.00"


def test_the_labels_own_number_still_confirms_one_off_the_page():
    report = verify_pdf(make.off_the_page(("$4,200.00", 150), said="$4,200.00"))
    assert report.verdict == Verdict.PASS and of(report, "$4,200.00")[0].status == FieldStatus.MATCH


@pytest.mark.parametrize("earlier, own", [
    ("Credit limit:", "Total Due"), ("Last year:", "Net Pay"), ("Unit price:", "Balance Due"),
    ("Credit limit:", "Please pay"), ("Deposit held:", "Amount Due")])
def test_the_number_of_an_earlier_label_confirms_nothing(earlier, own):
    """The text says "Credit limit: $9,300.00 Total Due $9,300.00", the second one off the page.
    Without a colon "Total Due" is not taken as its label, and "Credit limit" was."""
    def draw(c):
        make.text(c, earlier, 72, 692, "visible")
        make.text(c, "$9,300.00", 300, 692, "visible")
        make.text(c, own, 72, 652, "visible")
        make.text(c, "$9,300.00", 150, 842, "visible")
        make.picture(c, "$4,200.00", 300, 652)
    report = verify_pdf(make.page(draw, crop=True))
    assert report.verdict != Verdict.PASS, report.summary
    on_page, off_page = of(report, "$9,300.00")
    assert on_page.status == FieldStatus.MATCH and off_page.status == FieldStatus.REVIEW


def test_an_earlier_labels_date_does_not_confirm_a_date_off_the_page():
    """A date is never a key field, so this one is up to the rule for the whole document."""
    def draw(c):
        make.text(c, "Invoice Date:", 72, 692, "visible")
        make.text(c, "11/02/2026", 300, 692, "visible")
        make.text(c, "Pay before", 72, 652, "visible")
        make.text(c, "11/02/2026", 150, 842, "visible")
        make.picture(c, "12/31/2026", 300, 652)
    report = verify_pdf(make.page(draw, crop=True))
    assert report.verdict == Verdict.REVIEW and "outside the visible page" in report.summary


# --- a vision model that agrees with a guess ------------------------------------------

@pytest.mark.parametrize("sure, status", [
    (3.0, FieldStatus.REVIEW), (31.0, FieldStatus.REVIEW), (59.0, FieldStatus.REVIEW),
    (60.0, FieldStatus.MISMATCH), (96.0, FieldStatus.MISMATCH)])
@pytest.mark.parametrize("kind, said, read", [
    ("amount", "$4,200.00", "$1,200.00"), ("account", "990012348841", "990012348847")])
def test_a_vision_model_does_not_turn_a_guess_into_a_mismatch(sure, status, kind, said, read):
    token = Token(0, (300, 100, 360, 114), said, said)
    field = reconcile_field(Candidate(token, kind, "Total Due", "total_due", False, None), 0, "p0-f0", [],
                            OcrResult(value=read, conf=sure, ink=True, png=b"x"), vision=lambda png, kind: read)
    assert field.status == status and field.human_sees == read and field.decided_by == "layer3"


# --- the label itself -------------------------------------------------------------------

@pytest.mark.parametrize("page", [
    dict(), dict(how="transparent"), dict(how="white", printed=""), dict(printed=""), dict(size=9, font="tiro"),
    dict(size=16), dict(font="cour"), dict(x=175), dict(printed="Total Paid:"),
    dict(printed="Hourly rate cap:", said="Net Pay:"), dict(printed="Last invoice paid:", said="Balance Due:"),
    dict(printed="Customer Number:", said="Account Number:", number="990055501234"),
], ids=str)
def test_a_hidden_label_over_other_words_is_not_the_numbers_label(page):
    number = page.get("number", "$4,200.00")
    report = assert_not_confirmed(make.hidden_label(**page), number)
    assert "its label is not" in of(report, number)[0].evidence[-1]


@pytest.mark.parametrize("said, over", [
    ("Total Due:", "Credit limit:"), ("Net Pay:", "Last year:"), ("Total Due:", "Limit"),
    ("Balance Due:", "Previously Paid:"), ("Amount Due:", "Your discount:")])
def test_a_label_changed_by_actualtext_is_not_the_numbers_label(said, over):
    assert_not_confirmed(make.override(said, over), "$4,200.00")


@pytest.mark.parametrize("page", [dict(), dict(size=9, font="tiro"), dict(font="cour"), dict(x=175), dict(size=16)], ids=str)
@pytest.mark.parametrize("label", ["Total Due:", "Net Pay:", "Average Daily Balance:"])
def test_a_hidden_label_over_the_same_printed_words_is_fine(page, label):
    page = {**page, "x": max(page.get("x", 300), 260 if label.startswith("Average") else 0)}
    report = verify_pdf(make.hidden_label(printed=label, said=label, **page))
    assert report.verdict == Verdict.PASS, report.summary


@pytest.mark.parametrize("turn", [90, 270])
@pytest.mark.parametrize("label, printed, verdict", [
    ("Average Daily Balance:", "Average Daily Balance:", Verdict.PASS), ("Total Due:", "Total Due:", Verdict.PASS),
    ("Total Due:", "Credit limit:", Verdict.REVIEW)])
def test_labels_are_read_on_a_page_that_lies_on_its_side(turn, label, printed, verdict):
    """The crop around such a label grew with the label's length and not with the height of its
    letters. It took in the lines beside it, and then the right label was called wrong as well."""
    doc = pymupdf.open(stream=make.hidden_label(printed=printed, said=label, x=260))
    box = doc[0].search_for(label)[0]
    for step in (-14, 14, 28):
        doc[0].insert_text((box.x0, box.y1 + step - 3), "Thank you for paying on time", fontsize=11)
    doc[0].set_rotation(turn)
    report = verify_pdf(doc.tobytes())
    assert report.verdict == verdict, report.summary


@pytest.mark.parametrize("said, seen, same", [
    ("Total Dve", "Total Due:", True), ("Nef Pay", "Net Pay:", True), ("Average Daily Balance", "Average Daily Balai", True),
    ("Total Due", "TotalDue", True), ("Total Due", "Total Paid:", False), ("Net Pay", "Net Tax", False),
    ("Total Due", "Credit limit:", False), ("Total Due", "", False), ("Balance Due", "Balance", False),
    ("New Balance", "Old Balance", False), ("Account Number", "Acc ount Number:", True)])
def test_how_alike_two_labels_must_be(said, seen, same):
    assert same_label(said.split(), seen) is same


def test_half_a_line_above_a_label_is_not_read_with_it():
    """OCR software gives its words tall boxes, so the crop of a label can hold the lower half of
    the line above. Tesseract then read "Account Number:" as "fravieyrenrivnd"."""
    img = Image.new("L", (300, 140), 255)
    draw = ImageDraw.Draw(img)
    draw.rectangle([(40, 20), (260, 30)], fill=0)    # cut by the crop's top edge (20 px of border)
    draw.rectangle([(40, 50), (260, 90)], fill=0)   # the label
    rows = drop_cut_lines(img).resize((1, 140), Image.BOX).getdata()
    assert [rows[y] < 255 for y in (25, 70)] == [False, True]
    # The label itself touches the edge, and there is a speck of dust below it: keep the label.
    tall = Image.new("L", (300, 140), 255)
    draw = ImageDraw.Draw(tall)
    draw.rectangle([(40, 20), (260, 90)], fill=0)
    draw.rectangle([(150, 110), (154, 112)], fill=0)
    assert drop_cut_lines(tall) is tall


def test_reading_labels_is_paid_from_the_documents_ocr(monkeypatch):
    """Two numbers are read, and then nothing is left for the label: nobody looked, so REVIEW."""
    monkeypatch.setattr(layer2, "MAX_OCR_RUNS", 1)
    report = verify_pdf(make.hidden_label(printed="Total Due:"))
    assert report.verdict == Verdict.REVIEW and NOT_CHECKED in of(report, "$4,200.00")[0].evidence
