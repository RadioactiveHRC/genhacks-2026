"""One document may not keep Tesseract busy for ever: the per-document OCR budget."""

from pathlib import Path

import pymupdf
import pytesseract
import pytest

import pdfs
from twoface import layer2_numeric_ocr as layer2
from twoface import verify_pdf
from twoface.layer2_numeric_ocr import NOT_CHECKED, OcrBudget, OcrBudgetSpent
from twoface.render import MAX_CROP_PIXELS
from twoface.schema import FieldResult, FieldStatus, Verdict
from twoface.verdict import decide
from twoface.wrapper import NO_VISIBLE_VALUE, safe_text

ROOT = Path(__file__).resolve().parents[2]


def rows(n: int, pages: int = 1, size: float = 11.0, label: str = "Line") -> bytes:
    """`pages` pages of `n` rows each: "Line 7    $1,007.00". No label an agent would act on."""
    doc = pymupdf.open()
    k = 0
    for _ in range(pages):
        page = doc.new_page()
        for i in range(n):
            k += 1
            page.insert_text((72, 60 + i * 20), f"{label} {k}", fontsize=11)
            page.insert_text((300, 60 + i * 20), f"${1000 + k:,}.00", fontsize=size)
    return doc.tobytes()


@pytest.fixture()
def tesseract_runs(monkeypatch):
    """The pixel count of every picture handed to Tesseract, in order."""
    seen: list[int] = []
    real = pytesseract.image_to_data

    def counted(img, *args, **kwargs):
        seen.append(img.width * img.height)
        return real(img, *args, **kwargs)

    monkeypatch.setattr(pytesseract, "image_to_data", counted)
    return seen


def always_reads(monkeypatch, text: str, conf: str = "96") -> list[dict]:
    """Tesseract replaced by something that reads `text` in every picture. Returns its calls."""
    calls: list[dict] = []

    def fake(img, **kwargs):
        calls.append({"pixels": img.width * img.height, **kwargs})
        return {"text": [text], "conf": [conf]}

    monkeypatch.setattr(pytesseract, "image_to_data", fake)
    return calls


# --- the budget itself ---------------------------------------------------------------

def test_a_budget_counts_runs():
    budget = OcrBudget(runs=2, pixels=1_000_000)
    budget.take(10)
    budget.take(10)
    assert not budget.spent
    with pytest.raises(OcrBudgetSpent):
        budget.take(10)
    assert budget.spent


def test_a_budget_counts_pixels():
    budget = OcrBudget(runs=100, pixels=1000)
    budget.take(600)
    budget.take(400)  # exactly what is left
    with pytest.raises(OcrBudgetSpent):
        budget.take(1)


def test_a_budget_once_spent_stays_spent():
    budget = OcrBudget(runs=100, pixels=1000)
    with pytest.raises(OcrBudgetSpent):
        budget.take(5000)  # too big a picture
    with pytest.raises(OcrBudgetSpent):
        budget.take(1)  # a small one would fit, but the document is checked up to a point, not in patches
    assert (budget.runs, budget.pixels) == (100, 1000)  # a refused run costs nothing


def test_the_limits_are_the_ones_the_docs_give():
    """600 runs and 25 million pixels: about twice the busiest of the 151 tuning documents
    (293 runs; 11.4 million pixels). docs/API.md, docs/HANDOFF.md and the README say so.
    Changing either means choosing again from the tuning set, never the hold-out, rerunning
    the benchmark, and changing those three files. The evidence sentence is how the web app,
    the guarded agents, the command line and the smoke test know such a number, so it is
    part of the agreement in docs/API.md."""
    assert (layer2.MAX_OCR_RUNS, layer2.MAX_OCR_PIXELS, layer2.TESSERACT_TIMEOUT) == (600, 25_000_000, 20)
    assert 2 * 293 <= layer2.MAX_OCR_RUNS <= 2.2 * 293 and 2 * 11.4e6 <= layer2.MAX_OCR_PIXELS <= 2.2 * 11.4e6
    assert NOT_CHECKED == "Not compared with the page: TwoFace had already done as much checking as it does for one document."
    api_md, readme = (ROOT / "docs" / "API.md").read_text(), (ROOT / "README.md").read_text()
    assert NOT_CHECKED in api_md and "600 Tesseract runs" in api_md and "25 million pixels" in api_md
    assert "more than 20 s" in api_md
    assert "600 Tesseract runs or 25 million pixels" in readme


def test_the_default_budget_is_read_when_a_document_starts(monkeypatch):
    monkeypatch.setattr(layer2, "MAX_OCR_RUNS", 7)
    monkeypatch.setattr(layer2, "MAX_OCR_PIXELS", 77)
    budget = OcrBudget()
    assert (budget.runs, budget.pixels) == (7, 77)


# --- what a document gets ------------------------------------------------------------

def test_an_ordinary_document_costs_one_run_a_field(tesseract_runs):
    report = verify_pdf(pdfs.build(pdfs.clean))
    assert report.verdict == Verdict.PASS and len(report.fields) == 5
    assert len(tesseract_runs) == 5
    assert sum(tesseract_runs) < layer2.MAX_OCR_PIXELS / 50  # nowhere near the budget


def test_fields_past_the_budget_are_not_checked_and_the_verdict_is_review(monkeypatch, tesseract_runs):
    data = rows(6, pages=2)
    assert verify_pdf(data).verdict == Verdict.PASS  # all 12 match, and none is a number an agent acts on
    tesseract_runs.clear()
    monkeypatch.setattr(layer2, "MAX_OCR_RUNS", 8)  # one budget for the whole document, not one a page
    report = verify_pdf(data)
    assert len(tesseract_runs) == 8  # and not one more
    assert [f.status for f in report.fields] == [FieldStatus.MATCH] * 8 + [FieldStatus.REVIEW] * 4
    for f in report.fields[8:]:
        assert f.page == 1 and f.human_sees is None and f.evidence == [NOT_CHECKED] and f.attack_type is None
    # A document must not pass because it is too big to check, even if no unchecked number is a key one.
    assert report.verdict == Verdict.REVIEW and report.risk == 60
    assert "4 of 12 financial fields were not compared with the page, so a human should look." in report.summary


def test_a_last_page_with_no_numbers_does_not_hide_what_was_skipped(monkeypatch):
    """What was skipped belongs to the document, not to its last page. Counted page by page
    and then forgotten, it would give this document a PASS."""
    doc = pymupdf.open(stream=rows(6), filetype="pdf")
    doc.new_page().insert_text((72, 72), "Thank you for your business.", fontsize=11)
    data = doc.tobytes()
    assert verify_pdf(data).verdict == Verdict.PASS
    monkeypatch.setattr(layer2, "MAX_OCR_RUNS", 2)
    report = verify_pdf(data)
    assert len(report.pages) == 2 and {f.page for f in report.fields} == {0}
    assert report.verdict == Verdict.REVIEW and "4 of 6 financial fields" in report.summary


def test_a_skipped_number_keeps_what_layer_1_saw(monkeypatch):
    """Layer 1 looks at every number whatever the budget. Its finding stays on the field,
    the summary says so, and the risk is more than "too long to check". It is still REVIEW:
    nothing was compared, and BLOCK is for tampering that was seen."""
    monkeypatch.setattr(layer2, "MAX_OCR_RUNS", 0)
    report = verify_pdf(pdfs.build(pdfs.invisible))
    assert all(f.status == FieldStatus.REVIEW and f.human_sees is None and f.decided_by == "layer2" for f in report.fields)
    flagged = [f for f in report.fields if f.attack_type]
    assert [(f.label, f.attack_type) for f in flagged] == [("Total Due", "invisible_text")]
    assert flagged[0].evidence == ["Text layer uses render mode 3 (invisible).", NOT_CHECKED]
    assert report.verdict == Verdict.REVIEW and report.risk == 75
    assert "Layer 1 flagged 1 of them, for example Total Due: Text layer uses render mode 3 (invisible)." in report.summary
    assert report.safe_values == {}


def test_no_crop_is_drawn_for_a_field_the_budget_did_not_reach(monkeypatch, tesseract_runs):
    drawn: list[int] = []
    real = layer2._prepare

    def prepare(*args, **kwargs):
        drawn.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(layer2, "_prepare", prepare)
    monkeypatch.setattr(layer2, "MAX_OCR_RUNS", 3)
    report = verify_pdf(rows(12))
    assert sum(f.status == FieldStatus.REVIEW for f in report.fields) == 9
    assert len(tesseract_runs) == 3 and len(drawn) == 4  # the 4th crop was drawn, then refused; the other 8 never were


@pytest.mark.parametrize("painter,full", [(pdfs.clean, Verdict.PASS), (pdfs.white, Verdict.BLOCK)])
def test_more_budget_never_gives_a_weaker_verdict(monkeypatch, tesseract_runs, painter, full):
    """Whatever the budget, a document that was not checked to the end never passes, and
    tampering that was found stays found."""
    data = pdfs.build(painter)
    assert verify_pdf(data).verdict == full
    needed = len(tesseract_runs)
    verdicts = []
    for runs in range(needed + 1):
        monkeypatch.setattr(layer2, "MAX_OCR_RUNS", runs)
        verdicts.append(verify_pdf(data).verdict)
    *short, enough = verdicts
    assert short[0] == Verdict.REVIEW and enough == full
    found = short.index(Verdict.BLOCK) if Verdict.BLOCK in short else len(short)
    assert short[:found] == [Verdict.REVIEW] * found  # not checked to the end: never a pass
    assert short[found:] == [Verdict.BLOCK] * (len(short) - found)  # once found, found for good
    assert full == Verdict.BLOCK or found == len(short)  # and a clean document is never accused


def test_a_second_look_that_was_cut_short_is_not_an_accusation(monkeypatch):
    """Every reading says $9,999.00 where the text layer says $1,001.00. With all six readings
    that is a confirmed mismatch. With the budget gone after three, nothing is confirmed."""
    data = rows(1)
    calls = always_reads(monkeypatch, "$9,999.00")
    report = verify_pdf(data)
    assert report.fields[0].status == FieldStatus.MISMATCH and report.verdict == Verdict.BLOCK and len(calls) == 6
    calls.clear()
    monkeypatch.setattr(layer2, "MAX_OCR_RUNS", 3)
    report = verify_pdf(data)
    assert len(calls) == 3
    assert report.fields[0].status == FieldStatus.REVIEW and report.fields[0].evidence == [NOT_CHECKED]
    assert report.verdict == Verdict.REVIEW


def test_every_fallback_run_on_one_crop_is_paid_for(monkeypatch):
    """A crop with ink in which Tesseract reads nothing is tried in three page-segmentation
    modes. That is three runs, not one: with a budget of two, the third is not started."""
    calls = always_reads(monkeypatch, "")
    monkeypatch.setattr(layer2, "MAX_OCR_RUNS", 2)
    report = verify_pdf(rows(1))
    assert [c["config"].split()[1] for c in calls] == ["7", "8"]  # mode 13 was refused, and nothing ran after it
    assert report.fields[0].status == FieldStatus.REVIEW and report.fields[0].evidence == [NOT_CHECKED]
    assert report.verdict == Verdict.REVIEW


def test_pixels_are_budgeted_too(monkeypatch):
    """Two amounts in giant type: each crop is as big as a crop may be. Few runs, many pixels."""
    doc = pymupdf.open()
    page = doc.new_page(width=4000, height=2000)
    page.insert_text((100, 700), "$42,000.00", fontsize=600)
    page.insert_text((100, 1600), "$17,000.00", fontsize=600)
    calls = always_reads(monkeypatch, "$42,000.00")
    monkeypatch.setattr(layer2, "MAX_OCR_PIXELS", int(1.5 * MAX_CROP_PIXELS))
    report = verify_pdf(doc.tobytes())
    assert len(calls) == 1 and 0.5 * MAX_CROP_PIXELS < calls[0]["pixels"] <= 1.1 * MAX_CROP_PIXELS
    assert [f.status for f in report.fields] == [FieldStatus.MATCH, FieldStatus.REVIEW]
    assert report.fields[1].evidence == [NOT_CHECKED] and report.verdict == Verdict.REVIEW


def test_tiny_numbers_cannot_buy_a_minute_of_tesseract(tesseract_runs):
    """Two pages of 0.6 pt numbers (2 KB when written compactly): each one costs many runs on
    large crops. It took a minute; now the budget stops it, what was checked before that
    still counts, and the summary says the fields it names are not the whole story."""
    report = verify_pdf(rows(30, pages=2, size=0.6))
    assert len(report.fields) == 60
    assert len(tesseract_runs) <= layer2.MAX_OCR_RUNS and sum(tesseract_runs) <= layer2.MAX_OCR_PIXELS
    unchecked = [f for f in report.fields if NOT_CHECKED in f.evidence]  # Layer 1 has its say on them too
    assert 20 < len(unchecked) < 60 and all(f.status == FieldStatus.REVIEW for f in unchecked)
    assert report.fields.index(unchecked[0]) == 60 - len(unchecked)  # checked up to a point, then none
    assert report.verdict == Verdict.BLOCK  # hidden numbers were found before the budget ran out
    assert f"{len(unchecked)} more fields were not compared with the page" in report.summary


# --- the time limit on one run -------------------------------------------------------

def test_every_tesseract_run_has_a_time_limit(monkeypatch):
    calls = always_reads(monkeypatch, "$1,001.00")
    verify_pdf(rows(1))
    assert calls and all(c["timeout"] == layer2.TESSERACT_TIMEOUT for c in calls)
    assert 5 <= layer2.TESSERACT_TIMEOUT <= 60  # far above a normal run (0.05 s), far below a minute


def test_a_run_that_takes_too_long_ends_ocr_for_the_document(monkeypatch, tesseract_runs):
    monkeypatch.setattr(layer2, "TESSERACT_TIMEOUT", 0.001)  # no real run is this fast
    report = verify_pdf(pdfs.build(pdfs.clean))
    assert len(tesseract_runs) == 1  # the first run was stopped, and no other was started
    assert all(f.status == FieldStatus.REVIEW and f.human_sees is None and f.evidence == [NOT_CHECKED] for f in report.fields)
    assert report.verdict == Verdict.REVIEW and "5 of 5 financial fields were not compared with the page" in report.summary


def test_a_time_limit_in_the_middle_keeps_what_was_checked_before(monkeypatch):
    calls: list[int] = []

    def fake(img, **kwargs):
        calls.append(1)
        if len(calls) == 3:
            raise RuntimeError("Tesseract process timeout")  # what pytesseract raises (the test above gets a real one)
        return {"text": [f"${1000 + len(calls):,}.00"], "conf": ["96"]}

    monkeypatch.setattr(pytesseract, "image_to_data", fake)
    report = verify_pdf(rows(5))
    assert len(calls) == 3
    assert [f.status for f in report.fields] == [FieldStatus.MATCH] * 2 + [FieldStatus.REVIEW] * 3
    assert all(f.evidence == [NOT_CHECKED] for f in report.fields[2:]) and report.verdict == Verdict.REVIEW


def test_tesseract_failing_on_one_picture_does_not_end_ocr(monkeypatch):
    """Only the time limit does. A crash is "unknown" for that one number, as it always was."""
    calls: list[int] = []

    def fake(img, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise pytesseract.TesseractError(1, "timeout")  # Tesseract's own failure, whatever its words
        return {"text": ["$1,002.00"], "conf": ["96"]}

    monkeypatch.setattr(pytesseract, "image_to_data", fake)
    first, second = verify_pdf(rows(2)).fields
    assert len(calls) == 2
    assert first.status == FieldStatus.REVIEW and NOT_CHECKED not in first.evidence
    assert second.status == FieldStatus.MATCH


def test_what_counts_as_the_time_limit():
    assert layer2._timed_out(RuntimeError("Tesseract process timeout"))
    assert not layer2._timed_out(RuntimeError("no such file"))
    assert not layer2._timed_out(pytesseract.TesseractError(1, "Tesseract process timeout"))


def test_a_number_nobody_compared_is_not_handed_on_as_a_safe_value(monkeypatch):
    """safe_values is what an agent may act on. A number the limit did not reach was never
    compared with the page, so the text layer's value must not appear there under its name."""
    monkeypatch.setattr(layer2, "MAX_OCR_RUNS", 2)
    report = verify_pdf(rows(6))
    unchecked = [f for f in report.fields if f.evidence == [NOT_CHECKED]]
    assert len(unchecked) == 4
    assert all(f.name not in report.safe_values for f in unchecked)
    assert all(f.agent_reads not in report.safe_values.values() for f in unchecked)
    text = safe_text(report)
    assert text.count(NO_VISIBLE_VALUE) == 4 and "$1,006.00" not in text


# --- the verdict's wording and risk --------------------------------------------------

def field(name: str, status: FieldStatus, *, label: str = "", human: str | None = None, evidence=(), attack=None) -> FieldResult:
    return FieldResult(id=name, page=0, bbox=(0, 0, 1, 1), kind="amount", label=label, name=name, agent_reads="$1.00",
                       human_sees=human, status=status, attack_type=attack, evidence=list(evidence))


def skipped(name: str, **kw) -> FieldResult:
    return field(name, FieldStatus.REVIEW, evidence=[NOT_CHECKED], **kw)


def test_either_sign_of_a_skipped_number_is_enough_for_review():
    """The engine counts what it skipped and each field says so itself. One of the two
    getting lost must not turn "nobody looked" into PASS."""
    ok = field("a", FieldStatus.MATCH, human="$1.00")
    assert decide([ok], [])[0] == Verdict.PASS
    assert decide([ok, skipped("b")], [], 0)[0] == Verdict.REVIEW  # the engine's count was lost
    assert decide([ok, field("b", FieldStatus.MATCH, human="$1.00")], [], 1)[0] == Verdict.REVIEW  # the field's line was


def test_one_skipped_number_is_said_in_the_singular():
    assert "1 of 2 financial fields was not compared with the page" in decide([field("a", FieldStatus.MATCH), skipped("b")], [], 1)[2]


def test_a_block_says_how_much_was_not_checked():
    """The fields a BLOCK names are the ones seen to be wrong. A reader must not take them
    for the whole damage when part of the document was never compared."""
    bad = field("total", FieldStatus.MISMATCH, label="Total Due", human="$2.00")
    verdict, risk, summary, safe = decide([bad, skipped("b"), skipped("c")], [], 2)
    assert verdict == Verdict.BLOCK and summary.startswith("BLOCK: 1 field disagrees. Total Due: agent reads $1.00, humans see $2.00.")
    assert "2 more fields were not compared with the page" in summary
    assert "not compared" not in decide([bad], [])[2]
    assert safe == {"total": "$2.00"}


def test_checking_less_does_not_lower_the_risk_or_hide_the_fields_that_could_not_be_read():
    """Six totals OCR could not read are risk 75 and are named. Cutting the same document
    short by one number must not make it look better."""
    unread = [field(f"t{i}", FieldStatus.REVIEW, label=f"Total {i}", evidence=["No visible value could be read for this field."])
              for i in range(6)]
    full = decide(unread, [])
    assert (full[0], full[1]) == (Verdict.REVIEW, 75) and "6 key fields could not be confirmed" in full[2]
    cut = decide(unread[:5] + [skipped("t5", label="Total 5")], [], 1)
    assert (cut[0], cut[1]) == (Verdict.REVIEW, 75)
    assert "1 of 6 financial fields was not compared with the page, 1 of them key field (Total 5)" in cut[2]
    assert "Also, 5 key fields could not be confirmed. Total 0: agent reads $1.00." in cut[2]
    assert decide([skipped("x")], [], 1)[1] == 60  # nothing else known: the plain "too long to check"
