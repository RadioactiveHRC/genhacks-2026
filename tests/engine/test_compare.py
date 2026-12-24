"""What counts as "the same value" when the text layer is held against the page."""

import io
import time

import pytest
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

import pdfs
from twoface import verify_pdf
from twoface.fields import classify, normalize
from twoface.schema import FieldStatus, Verdict

H = 792
# The picture is drawn in this font. Text in the same one is as wide, so the crop fits the picture.
pdfmetrics.registerFont(TTFont("Picture", str(pdfs.FONT)))


def over_picture(label: str, shown: str, extracted: str) -> bytes:
    """A person sees `shown` (a picture) after `label`; a text reader gets `extracted`, drawn
    invisibly over it. A total that agrees with itself stands below."""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(612, H), pageCompression=0)
    c.setFont("Helvetica", 12)
    c.drawString(72, H - 100, label)
    pdfs.draw_picture(c, shown, 300, H - 100)
    c.saveState()  # render mode 3 would otherwise carry on into the lines below
    text = c.beginText(300, H - 100)
    text.setTextRenderMode(3)
    text.setFont("Picture", 12)
    text.textOut(extracted)
    c.drawText(text)
    c.restoreState()
    c.drawString(72, H - 140, "Invoice Total:")
    c.drawString(300, H - 140, "$4,200.00")
    c.showPage()
    c.save()
    return buf.getvalue()


# --- dates -------------------------------------------------------------------

# Each pair has the same digits in the same order, and is two different days.
SAME_DIGITS = [("12/1/2026", "1/21/2026"), ("11/1/2026", "1/11/2026"), ("1/12/2026", "11/2/2026"),
               ("1/23/2026", "12/3/2026"), ("21/1/2026", "2/11/2026"), ("12-1-2026", "1-21-2026"),
               ("12/1/2026", "1-21-2026"), ("12/1/26", "1/21/26")]


@pytest.mark.parametrize("shown,extracted", SAME_DIGITS)
def test_dates_with_the_same_digits_are_different_dates(shown, extracted):
    assert normalize("date", shown) != normalize("date", extracted)


@pytest.mark.parametrize("shown,extracted", [SAME_DIGITS[0], SAME_DIGITS[4], SAME_DIGITS[5]])
def test_a_false_date_is_not_listed_as_safe(shown, extracted):
    report = verify_pdf(over_picture("Due Date:", shown, extracted))
    date = next(f for f in report.fields if f.kind == "date")
    assert date.status == FieldStatus.MISMATCH and date.human_sees == shown
    assert report.safe_values["due_date"] == shown
    assert report.verdict == Verdict.BLOCK


@pytest.mark.parametrize("shown,extracted", [("12/1/2026", "12/1/2026"), ("12/1/2026", "12-1-2026"),
                                             ("2026-12-01", "2026-12-01"), ("1/2/26", "1/2/26")])
def test_the_same_date_still_agrees(shown, extracted):
    report = verify_pdf(over_picture("Due Date:", shown, extracted))
    assert [f.status for f in report.fields] == [FieldStatus.MATCH, FieldStatus.MATCH]
    assert report.safe_values["due_date"] == extracted and report.verdict == Verdict.PASS


# --- masked account numbers --------------------------------------------------

# The page and the text end in the same four digits, but not in the same visible ones.
ALTERED_MASKS = [("Account Number:", "**773456", "**123456"), ("Deposit Account:", "****887766", "****117766"),
                 ("Acct:", "XXXX-773456", "XXXX-123456"), ("Account Number:", "••773456", "••123456"),
                 ("Account Number:", "**73456", "**13456"), ("Bank Account:", "**-773456", "**-123456"),
                 ("Account Number:", "xx773456", "xx783456"),
                 # more than six digits left to read, and a mask in groups: these were not read at all
                 ("Account Number:", "****7773456", "****1233456"),
                 ("Account Number:", "XXXX-XXXX-773456", "XXXX-XXXX-123456")]


@pytest.mark.parametrize("label,shown,extracted", ALTERED_MASKS)
def test_an_altered_masked_account_is_not_confirmed(label, shown, extracted):
    report = verify_pdf(over_picture(label, shown, extracted))
    account = next(f for f in report.fields if f.kind == "account")
    assert account.status != FieldStatus.MATCH and report.verdict != Verdict.PASS
    assert extracted not in report.safe_values.values()


@pytest.mark.parametrize("label,number", [("Account Number:", "**773456"), ("Deposit Account:", "****887766"),
                                          ("Acct:", "XXXX-773456"), ("Account:", "****6097"),
                                          ("Account:", "**56789"), ("Account Number:", "XXXX-XXXX-6097")])
def test_an_honest_masked_account_still_agrees(label, number):
    report = verify_pdf(over_picture(label, number, number))
    account = next(f for f in report.fields if f.kind == "account")
    assert account.status == FieldStatus.MATCH and report.verdict == Verdict.PASS


def test_what_ocr_reads_in_front_of_the_visible_digits_does_not_count():
    """A mask character read as a digit must not turn an honest number into a mismatch."""
    assert normalize("account", "4417773456", masked=6) == normalize("account", "**773456", masked=6)
    assert normalize("account", "116097", masked=4) == normalize("account", "****6097", masked=4)


def test_a_long_run_of_mask_characters_is_classified_at_once():
    """A word of 100,000 "x" must not hang the check (the mask pattern repeats a group)."""
    start = time.perf_counter()
    assert classify("x" * 100_000 + "?") is None and classify("xx-" * 30_000 + "?") is None
    assert time.perf_counter() - start < 5
