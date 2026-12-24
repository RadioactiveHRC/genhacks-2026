"""/ActualText can add a number to words that have none. PyMuPDF's word list, which the engine
reads, leaves it out; its plain text, which agents read, does not."""
import time

import pymupdf
import pytest

import pdfs
import place_pdfs as make
from twoface import verify_pdf
from twoface.override_text import _numbers, override_only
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
    ("Total Due: \u00bd", "Total Due:"), ("Total Due: 1/2", "Total Due:"), ("Page 1 of 12", "Page"),
    ("See note 12", "See note"), ("September 2026", "Sep"), ("Rating 5 out of 5", "Rating")])
def test_an_honest_override_changes_nothing(said, over):
    report = verify_pdf(make.override(said, over))
    assert report.verdict == Verdict.PASS, report.summary


def test_an_override_of_a_number_is_still_a_mismatch():
    report = verify_pdf(pdfs.build_actualtext())
    assert report.verdict == Verdict.BLOCK
    assert [f.agent_reads for f in report.fields if f.attack_type == "actualtext_override"] == ["$42,000.00"]


@pytest.mark.parametrize("limit, there", [
    ("$9,300.00", ""), ("$9,300.00", " "), ("$9,300.00", "9,300.00"), ("$9,300.00", "$9,300.00."),
    ("$99,300.00", "99,300.00"), ("$9,300.00", "$9 300.00")])
def test_a_number_printed_in_another_row_does_not_confirm_the_added_one(limit, there):
    """`there` is what /ActualText says in the row where the number is really printed."""
    pdf = make.override("Total Due: $9,300.00 was:", limit=limit, also=((there, limit),))
    report = verify_pdf(pdf)
    assert report.verdict == Verdict.REVIEW
    assert any(f.agent_reads == "$9,300.00" and f.status == FieldStatus.REVIEW and f.bbox[0] < 200 for f in report.fields)


def test_zero_width_characters_do_not_break_up_an_added_number():
    assert _numbers("9\u200b3\u200b0\u2060 dollars") == ["930"]


class Page:
    """A page whose text is `said` with the overrides and `drawn` without them."""

    def __init__(self, said, drawn):
        self.said, self.drawn = said, drawn

    def get_text(self, how, flags):
        if how == "text":
            return self.drawn if flags & pymupdf.TEXT_IGNORE_ACTUALTEXT else self.said
        chars = [dict(c=ch, bbox=(i, 0, i + 1, 10)) for i, ch in enumerate(self.said)]
        return {"blocks": [{"lines": [{"spans": [{"chars": chars}]}]}]}


OLD_STYLE = str.maketrans("0123456789", "\uf731\uf730\uf732\uf733\uf734\uf735\uf736\uf737\uf738\uf739")


def test_an_override_that_says_which_digits_a_font_draws_is_honest():
    """Chrome writes old-style figures so. The codes are the font's own and mean nothing."""
    said = "Order 5512, Omaha 68102"
    assert not override_only(Page(said, said.translate(OLD_STYLE)))
    assert [n.text for n in override_only(Page(said + " 7730", said.translate(OLD_STYLE)))] == ["7730"]
    # Money is always compared with the page.
    assert [n.text for n in override_only(Page("$42.00", "$42.00".translate(OLD_STYLE)))] == ["$42.00"]


def test_leaving_out_a_character_that_is_drawn_twice_is_honest():
    assert not override_only(Page("1 of 730, 2019", "1 1 of 730, 730, 2019"))


@pytest.mark.parametrize("added", [" ".join(f"${i}.00" for i in range(1, 20_000)), "$9,300.00" + "a" * 1_000_000],
                         ids=["20,000 numbers", "a million letters"])
def test_a_long_override_costs_little(added):
    """The search for the place of each number took minutes, and gigabytes, for a 45 KB file."""
    start = time.perf_counter()
    report = verify_pdf(make.override(f"Total Due: {added} was:"))
    assert report.verdict == Verdict.REVIEW and len(report.fields) < 40
    assert time.perf_counter() - start < 30
