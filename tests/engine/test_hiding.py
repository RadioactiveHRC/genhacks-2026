"""Ways to hide a number that Layer 1 did not see: text that is only a clipping path. Above an honest invoice the file has a "Total Due:" too
small to count as a label, and the attacker's amount and account behind it."""
import io

import pytest
from reportlab.pdfgen import canvas

import place_pdfs as make
from twoface import verify_pdf
from twoface.schema import Verdict

H = make.H


def clip_only(c, value, x, base):
    c.saveState()
    t = c.beginText(x, base)
    t.setFont("Helvetica", 12)
    t.setTextRenderMode(7)
    t.textOut(value)
    c.drawText(t)
    c.restoreState()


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


@pytest.mark.parametrize("paint", [clip_only], ids=["clip only"])
def test_a_hidden_number_is_seen_however_it_is_hidden(paint):
    report = verify_pdf(invoice(paint))
    assert report.verdict == Verdict.BLOCK, report.summary
    assert {"$9,300.00", "990055501234"} <= {f.agent_reads for f in report.fields if f.techniques}
    assert not {"$9,300.00", "990055501234"} & set(report.safe_values.values())


def test_text_that_clips_and_is_painted_too_is_not_hidden():
    def paint(c, value, x, base):
        clip_only(c, value, x, base)
        make.text(c, value, x, base, "visible")
    report = verify_pdf(invoice(paint))
    assert report.verdict == Verdict.PASS and not [f for f in report.findings if f.attack_type == "clipped_text"]
