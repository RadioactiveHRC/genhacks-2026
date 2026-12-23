"""Is the engine looking at the right number, and the right label, on the page?"""
import pytest

import place_pdfs as make
from twoface import verify_pdf
from twoface.schema import FieldStatus, Verdict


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
