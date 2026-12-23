"""/ActualText can add a number to words that have none. PyMuPDF's word list, which the engine
reads, leaves it out; its plain text, which agents read, does not."""
import pytest

import pdfs
import place_pdfs as make
from twoface import verify_pdf
from twoface.schema import FieldStatus, Verdict

ADDED = [
    ("Total Due: $9,300.00 was:", "Total Due:"),
    ("Total Due=$42,000.00=:", "Total Due:"),
    ("Total Due: $9,300.00", "Total Due:"),
    ("Total Due: 9300 dollars:", "Total Due:"),
    ("total due: $9,300.00 was:", "Total Due:"),
    ("Total Due: $90 was:", "Total Due:"),
    ("Total Due: 9 300,00 was:", "Total Due:"),
    ("Total Due: EUR9300 was:", "Total Due:"),
    ("Total Due: $9,\u200b300.00 was:", "Total Due:"),
    ("Total Due: $3,888.89 was:", "Total Due:"),  # a number that is printed elsewhere
    ("Subtotal: $3,888.89 Total Due: $9,300.00 more:", "Subtotal:"),
    ("Account Number: 990055501234 old:", "Account Number:"),
    ("Total Due: $9,300.00 and", "Thank you very much for your business and your trust"),
    ("please pay $9,300.00 now", "Thank you"),
]


@pytest.mark.parametrize("said, over", ADDED)
def test_a_number_added_by_actualtext_is_never_passed(said, over):
    report = verify_pdf(make.override(said, over))
    assert report.verdict != Verdict.PASS, report.summary


def test_the_added_number_is_shown_as_a_field_of_its_own():
    report = verify_pdf(make.override("total due: $9,300.00 was:"))
    (field,) = [f for f in report.fields if f.agent_reads == "$9,300.00"]
    assert field.status == FieldStatus.REVIEW and field.attack_type == "actualtext_override"
    assert field.label == "total due" and field.human_sees is None and "$9,300.00" not in report.safe_values.values()
    assert "$9,300.00" in report.summary and "/ActualText" in field.evidence[0]
    assert report.safe_values["total_due"] == "$4,200.00"  # what is printed is still confirmed


def test_without_ocr_an_added_number_is_a_hiding_trick(monkeypatch):
    monkeypatch.setenv("TWOFACE_LAYERS", "1")
    report = verify_pdf(make.override("Total Due: $9,300.00 was:"))
    assert report.verdict != Verdict.PASS and not report.safe_values


@pytest.mark.parametrize("said, over", [
    ("Total Due:", "Total Due:"), ("Total\u00adDue:", "Total Due:"), ("1. Total Due:", "Total Due:"),
    ("Total Due: \u00bd", "Total Due:"), ("Total Due: 1/2", "Total Due:")])
def test_an_honest_override_changes_nothing(said, over):
    report = verify_pdf(make.override(said, over))
    assert report.verdict == Verdict.PASS, report.summary


def test_an_override_of_a_number_is_still_a_mismatch():
    report = verify_pdf(pdfs.build_actualtext())
    assert report.verdict == Verdict.BLOCK
    assert [f.agent_reads for f in report.fields if f.attack_type == "actualtext_override"] == ["$42,000.00"]
