"""Honest pages that a check for a trick once held back. All of them are pages people really send."""
import pymupdf
import pytest

import place_pdfs as make
from twoface import engine, verify_pdf
from twoface import layer2_numeric_ocr as layer2
from twoface.beside_label import _in_column, beside_label
from twoface.crops import label_region
from twoface.fields import classify, find_candidates
from twoface.layer2_numeric_ocr import NOT_CHECKED
from twoface.printed import letters
from twoface.schema import FieldStatus, Verdict
from twoface.tokens import build_tokens


def passes(pdf: bytes):
    report = verify_pdf(pdf)
    assert report.verdict == Verdict.PASS, report.summary
    return report


def printed(*lines: str, size: float = 11, font: str = "helv", crop: float = 0) -> bytes:
    """A page that a program made: each line is "label|number". `crop` cuts off the bottom."""
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    for n, line in enumerate(lines):
        for x, words in zip((60, 260), line.split("|")):
            page.insert_text((x, 100 + 24 * n), words, fontsize=size, fontname=font)
    if crop:
        page.set_cropbox(pymupdf.Rect(0, 0, 612, 792 - crop))
    return doc.tobytes()


def right(x: float, number: str) -> tuple[float, str]:
    """The number, so that it ends at `x`."""
    return x - pymupdf.get_text_length(number, "helv", 10), number


# --- the number of another column ------------------------------------------------------

def test_a_table_whose_text_layer_lies_too_high_is_not_blocked():
    """With 0.4 of a line the token's own crop shows half a number, so its label's line is read. The
    first number there is that of the first column, and the other two were called a mismatch. How many
    of the numbers cut in half can be confirmed differs between versions of Tesseract."""
    rows = [("Regular Pay", "64,653.43", "70,580.20", "6,812.15"), ("Dental", "43,459.02", "85,797.66", "81,545.13"),
            ("Net Pay", "67,956.67", "50,907.43", "79,979.70"), ("Vacation", "60,090.71", "36,668.60", "84,692.40"),
            ("Gross Pay", "23,386.25", "47,304.54", "23,465.45")]
    head = [(50, "Description"), (158, "Current"), (242, "YTD"), (311, "Prior")]
    table = [[(50, label)] + [right(192 + 70 * i, n) for i, n in enumerate(numbers)] for label, *numbers in rows]
    report = verify_pdf(make.scan([head] + table, up=4))
    assert report.verdict != Verdict.BLOCK, report.summary
    assert not [f for f in report.fields if f.status == FieldStatus.MISMATCH]
    page = pymupdf.open(stream=make.scan([head] + table, up=2))[0]
    others = [c for c in find_candidates(build_tokens(page), tuple(page.rect)) if c.token.bbox[0] > 200]
    seen = [(c.token.agent_text, beside_label(page, c, label_region(c, page), None, ink=True).value) for c in others]
    assert len(others) == 10 and sum(value is not None for _, value in seen) >= 3, seen
    assert all(value is None or letters(value) == letters(said) for said, value in seen), seen  # its own column's


def test_a_number_under_a_stamp_is_not_a_lie_because_of_the_first_column():
    def draw(c):
        make.text(c, "Net Pay:", 72, 592, "visible")
        make.text(c, "$4,200.00", 200, 592, "visible")
        make.text(c, "$9,300.00", 330, 592)
        for x in range(328, 390, 3):  # what is printed in the second column cannot be read
            c.line(x, 588, x + 6, 604)
            c.line(x + 6, 588, x, 604)
    report = verify_pdf(make.page(draw))
    assert report.verdict == Verdict.REVIEW, report.summary
    assert [f.status for f in report.fields if f.label.startswith("Net Pay")] == [FieldStatus.MATCH, FieldStatus.REVIEW]


@pytest.mark.parametrize("words, value", [
    ([(0, 240, 285, "9,300.00")], "9,300.00"), ([(0, 238, 262, "9,300."), (0, 264, 284, "00")], "9,300.00"),
    ([(0, 180, 225, "9,300.00")], None), ([(0, 300, 345, "9,300.00")], None),
    ([(0, 240, 262, "9,300."), (1, 264, 284, "00")], None)])
def test_the_column_of_a_number_is_where_it_stands(words, value):
    values = _in_column(layer2.OcrResult(places=words), (240, 100, 285, 112), "amount")
    assert (value in values) if value else ("9,300.00" not in values)


# --- masked numbers ---------------------------------------------------------------------

@pytest.mark.parametrize("mask", ["XXX-XX-6097", "***-**-6097", "xxx-xx-6097", "XXX XX 6097"])
def test_a_masked_social_security_number_is_not_an_account(mask):
    assert classify(mask, "SSN") is None
    assert classify(mask, "Account Number") == "account"
    assert classify("****6097", "SSN") == classify("XXXX-XXXX-6097", "") == "account"


@pytest.mark.parametrize("mask", ["****-****-****-6097", "XXXX-XXXX-XXXX-6097", "*****04993", "xxxxx04993", "XXXXX7704993"])
@pytest.mark.parametrize("font, size", [("helv", 8), ("tiro", 11), ("cour", 9)])
def test_the_digits_after_a_mask_are_read_by_themselves(mask, font, size):
    """Tesseract makes letters and digits of the asterisks, and with them gets the real digits wrong."""
    report = passes(printed(f"Account Number:|{mask}", "Ending Balance|$4,200.00", "Date|11/02/2026", font=font, size=size))
    assert [f.agent_reads for f in report.fields if f.kind == "account"] == [mask]


# --- a scan's text layer is hidden for a good reason -------------------------------------

@pytest.mark.parametrize("scanned", [True, False])
def test_an_unread_number_without_a_label_holds_back_no_scan(monkeypatch, scanned):
    """Forms print captions above their boxes, so many of their numbers have no label."""
    monkeypatch.setattr(engine, "read_candidate", lambda *a, **k: layer2.unclear())
    monkeypatch.setattr(engine, "reread", lambda *a, **k: layer2.unclear())
    if scanned:
        pdf = make.scan([[(300, "4,200.00")]])
    else:
        pdf = make.page(lambda c: (make.picture(c, "4,200.00", 300, 692), make.text(c, "4,200.00", 300, 692)))
    report = verify_pdf(pdf)
    number = next(f for f in report.fields if f.agent_reads == "4,200.00")
    assert number.label == "" and number.status == FieldStatus.REVIEW and "invisible_text" in number.techniques
    assert ("4,200.00" in report.summary) is not scanned
    assert "_behind" not in report.model_dump_json()


# --- labels that are hard to read ---------------------------------------------------------

@pytest.mark.parametrize("line, more", [
    ([(60, "Net Amount Due" + "." * 40), (300, "$4,200.00")], {}),
    ([(60, "Total Due"), (300, "$4,200.00")], dict(gray=0.75, dpi=100)),
    ([(60, "Total Due"), (300, "$4,200.00")], dict(up=6))], ids=["dots", "pale", "too high"])
def test_a_label_of_a_scan_that_ocr_cannot_read_is_no_sign_of_a_trick(line, more):
    passes(make.scan([[(60, "Statement")], line], **more))


@pytest.mark.parametrize("over", [("Credit", "limit:"), ("Last", "year:"), ("Already", "paid:")])
def test_other_words_that_are_read_clearly_still_are(over):
    pdf = make.scan([[(60, " ".join(over)), (300, "$4,200.00")]], instead=dict(zip(over, ("Total", "Due:"))))
    report = verify_pdf(pdf)
    assert report.verdict == Verdict.REVIEW and not report.safe_values
    assert "its label is not" in report.fields[0].evidence[-1]


def test_labels_are_read_with_what_the_numbers_leave(monkeypatch):
    """A long scanned statement has hundreds of rows such as "Payment ...". Reading their labels too
    left nothing for the numbers of its last pages."""
    rows = [[(60, "Rent Payment"), (300, f"${n},200.00")] for n in range(2, 6)]
    monkeypatch.setattr(layer2, "MAX_OCR_RUNS", 4)
    report = passes(make.scan(rows))
    assert [f.status for f in report.fields] == [FieldStatus.MATCH] * 4
    # The label that an agent pays by may not go unread, wherever it stands.
    report = verify_pdf(make.scan(rows[:3] + [[(60, "Total Due"), (300, "$9,200.00")]]))
    assert report.verdict == Verdict.REVIEW
    assert [NOT_CHECKED in f.evidence for f in report.fields] == [False, False, False, True]


# --- numbers in running text --------------------------------------------------------------

@pytest.mark.parametrize("line, sentence", [
    ("and the security deposit is $500.00", True), ("days. If you pay $70.25", True), ("total due: $500.00", False),
    ("total due|$500.00", False), ("Total Due $500.00", False)])
def test_a_number_inside_a_sentence_is_told_from_a_field(line, sentence):
    page = pymupdf.open(stream=printed(line, size=9))[0]
    assert [c.in_sentence for c in find_candidates(build_tokens(page), tuple(page.rect))] == [sentence]


# --- a page that was cropped ---------------------------------------------------------------

def test_a_cut_off_line_that_repeats_the_total_is_confirmed_by_it():
    lines = ["Previous Balance:|$3,120.45", "Total Due:|$6,779.49"] + ["|"] * 24 + ["Total Due|$6,779.49"]
    report = passes(printed(*lines, crop=80))
    assert [f.agent_reads for f in report.fields].count("$6,779.49") == 2
