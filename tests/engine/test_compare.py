"""What counts as "the same value" when the text layer is held against the page."""

import io

import pytest
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

import pdfs
from twoface import verify_pdf
from twoface.fields import normalize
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
