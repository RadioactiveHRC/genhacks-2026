"""The verdict's rules: what a document's fields add up to, in which words, and which values
an agent may act on."""

import re

import pymupdf
import pytesseract

import pdfs
from twoface import verify_pdf
import twoface.engine as engine
import twoface.layer2_numeric_ocr as layer2
from twoface.layer2_numeric_ocr import NOT_CHECKED, OCR_FAILED, OCR_OFF, OcrResult
from twoface.schema import FieldResult, FieldStatus, Verdict
from twoface.verdict import decide
from twoface.wrapper import NO_VISIBLE_VALUE, safe_text

MATCH, MISMATCH, HIDDEN, REVIEW = FieldStatus.MATCH, FieldStatus.MISMATCH, FieldStatus.HIDDEN, FieldStatus.REVIEW
UNREAD = "No visible value could be read for this field."
INVISIBLE = "Text layer uses render mode 3 (invisible)."
OCR_FAILED_1_OF_2 = "OCR failed on 1 of 2 financial fields, so the page could not confirm it."


def field(name: str, status: FieldStatus, *, label: str = "", human: str | None = None, evidence=(), attack=None,
          kind: str = "amount") -> FieldResult:
    return FieldResult(id=name, page=0, bbox=(0, 0, 1, 1), kind=kind, label=label, name=name, agent_reads="$1.00",
                       human_sees=human, status=status, attack_type=attack, evidence=list(evidence))


def skipped(name: str, why: str | None = None, **kw) -> FieldResult:
    """A field the document's OCR did not reach. `why`: what Layer 1 saw on it, if anything."""
    return field(name, REVIEW, evidence=([why] if why else []) + [NOT_CHECKED], **kw)


def unread(name: str, **kw) -> FieldResult:
    return field(name, REVIEW, evidence=[UNREAD], **kw)


def price_list(pages: int = 1, rows: int = 3) -> bytes:
    """Line items with no label an agent would act on: "Item 2    $20.99"."""
    doc = pymupdf.open()
    k = 0
    for _ in range(pages):
        page = doc.new_page()
        for i in range(rows):
            k += 1
            page.insert_text((72, 80 + 30 * i), f"Item {k}", fontsize=12)
            page.insert_text((300, 80 + 30 * i), f"${18 + k}.99", fontsize=12)
    return doc.tobytes()


def crash_on(monkeypatch, *runs: int) -> list[int]:
    """Tesseract crashes on these runs (1 is the first) and reads the page on all others."""
    real, calls = pytesseract.image_to_data, []

    def flaky(img, *args, **kwargs):
        calls.append(1)
        if len(calls) in runs:
            raise RuntimeError("tesseract crashed")
        return real(img, *args, **kwargs)

    monkeypatch.setattr(pytesseract, "image_to_data", flaky)
    return calls


# --- numbers the document's OCR did not reach ----------------------------------------

def test_either_sign_of_a_skipped_number_is_enough_for_review():
    """The engine counts what it skipped and each field says so itself. One of the two
    getting lost must not turn "nobody looked" into PASS."""
    ok = field("a", MATCH, human="$1.00")
    assert decide([ok], [])[0] == Verdict.PASS
    assert decide([ok, skipped("b")], [], 0)[0] == Verdict.REVIEW  # the engine's count was lost
    assert decide([ok, field("b", MATCH, human="$1.00")], [], 1)[0] == Verdict.REVIEW  # the field's line was


def test_one_skipped_number_is_said_in_the_singular():
    assert "1 of 2 financial fields was not compared with the page" in decide([field("a", MATCH), skipped("b")], [], 1)[2]


def test_a_block_says_how_much_was_not_checked():
    """The fields a BLOCK names are the ones seen to be wrong. A reader must not take them
    for the whole damage when part of the document was never compared."""
    bad = field("total", MISMATCH, label="Total Due", human="$2.00")
    verdict, risk, summary, safe = decide([bad, skipped("b"), skipped("c")], [], 2)
    assert verdict == Verdict.BLOCK and summary.startswith("BLOCK: 1 field disagrees. Total Due: agent reads $1.00, humans see $2.00.")
    assert "2 more fields were not compared with the page" in summary
    assert "not compared" not in decide([bad], [])[2]
    assert safe == {"total": "$2.00"}


def test_checking_less_does_not_lower_the_risk_or_hide_the_fields_that_could_not_be_read():
    """Six totals OCR could not read are risk 75 and are named. Cutting the same document
    short by one number must not make it look better."""
    totals = [unread(f"t{i}", label=f"Total {i}") for i in range(6)]
    full = decide(totals, [])
    assert (full[0], full[1]) == (Verdict.REVIEW, 75) and "6 key fields could not be confirmed" in full[2]
    cut = decide(totals[:5] + [skipped("t5", label="Total 5")], [], 1)
    assert (cut[0], cut[1]) == (Verdict.REVIEW, 75)
    assert "1 of 6 financial fields was not compared with the page, including 1 key field (Total 5), so a human should look." in cut[2]
    assert "Also, 5 key fields could not be confirmed. Total 0: agent reads $1.00." in cut[2]
    assert decide([skipped("x")], [], 1)[1] == 60  # nothing else known: the plain "too long to check"


def test_the_risk_does_not_fall_as_more_key_fields_are_skipped():
    """A key field nobody compared counts like one that could not be read. Otherwise the
    same six totals would score 75 when all were tried and 60 when none was."""
    def six(k: int) -> list[FieldResult]:  # the last k of six totals were not reached
        return [unread(f"t{i}", label=f"Total {i}") for i in range(6 - k)] + [skipped(f"t{i}", label=f"Total {i}") for i in range(6 - k, 6)]

    assert [decide(six(k), [], k)[1] for k in range(7)] == [75] * 7  # and never above 75: that is BLOCK's side
    three = [unread("t0", label="Total 0"), skipped("t1", label="Total 1"), skipped("t2", label="Total 2")]
    assert decide(three, [], 2)[1] == 65  # 50, and 5 for each of the three
    assert decide([skipped("t1", label="Total 1"), skipped("x", label="Line 9")], [], 2)[1] == 60  # one key field: the floor


def test_at_most_three_skipped_key_fields_are_named():
    four = [skipped(f"t{i}", label=f"Total {i}") for i in range(4)]
    assert ("4 of 4 financial fields were not compared with the page, including 4 key fields "
            "(Total 0, Total 1, Total 2, ...), so a human should look.") in decide(four, [], 4)[2]
    assert "including 3 key fields (Total 0, Total 1, Total 2), so a human should look." in decide(four[:3], [], 3)[2]
    assert "key field" not in decide([skipped("x", label="Line 9")], [], 1)[2]


def test_what_layer_1_saw_is_reported_for_skipped_fields_only():
    flagged = skipped("total", INVISIBLE, label="Total Due", attack="invisible_text")
    verdict, risk, summary, safe = decide([field("a", MATCH, human="$1.00"), flagged, skipped("b", label="Line 2")], [], 2)
    assert (verdict, risk) == (Verdict.REVIEW, 75)
    assert summary.endswith("Layer 1 flagged 1 of the fields that were not compared, for example Total Due: " + INVISIBLE)
    assert safe == {"a": "$1.00"}
    # nothing but the "not compared" line on the field: no reason to give, and no "None"
    bare = decide([skipped("total", label="Total Due", attack="invisible_text")], [], 1)[2]
    assert bare.endswith("Layer 1 flagged 1 of the fields that were not compared.") and "None" not in bare
    # a flagged field that OCR did try is not one of "the fields that were not compared"
    tried = field("fee", REVIEW, label="Fee", attack="tiny_text", evidence=["Font size is 0.5 pt.", UNREAD])
    verdict, risk, summary, _ = decide([tried, skipped("b", label="Line 2")], [], 1)
    assert risk == 60 and "Layer 1 flagged" not in summary


def test_a_field_with_no_label_goes_by_its_name():
    account = skipped("account_number", INVISIBLE, kind="account", attack="invisible_text")
    summary = decide([account], [], 1)[2]
    assert "including 1 key field (account_number)" in summary and "for example account_number: " + INVISIBLE in summary
    assert "1 key field could not be confirmed. routing_number: agent reads $1.00." in decide([unread("routing_number", kind="routing")], [])[2]
    assert "Layer 1 flagged it (tip): Font size" in decide(
        [field("tip", REVIEW, attack="tiny_text", evidence=["Font size is 0.5 pt.", UNREAD])], [])[2]
    assert "total: agent reads $1.00." in decide([field("total", HIDDEN, evidence=[INVISIBLE])], [], ocr_ran=False)[2]
    report = verify_pdf(pdfs.build(pdfs.clean))
    report.fields[0].label = ""
    assert safe_text(report).splitlines()[0] == f"{report.fields[0].name}: {report.safe_values[report.fields[0].name]}"


# --- which values an agent may act on ------------------------------------------------

def test_only_a_value_the_page_confirmed_is_a_safe_value():
    """safe_values is what an agent is told to trust. A REVIEW field can carry a reading, but
    it is Tesseract's guess: on real documents "$1,118,887.00" at 2% confidence where the page
    prints 11,188.87. It stays in human_sees and the evidence, for a person."""
    guess = field("fee", REVIEW, label="Fee", human="$1,118,887.00", evidence=["Rendered pixels read $1,118,887.00 (OCR 2%).", "OCR confidence is low."])
    fields = [field("a", MATCH, human="$1.00"), field("b", MISMATCH, human="$2.00"), guess,
              field("c", HIDDEN), unread("d"), skipped("e")]
    assert decide(fields, [], 1)[3] == {"a": "$1.00", "b": "$2.00"}
    assert decide([field("a", MATCH, human="$1.00"), guess], [])[0] == Verdict.PASS  # a minor field does not hold the document


def test_a_reading_without_confidence_reaches_no_agent(monkeypatch):
    def unsure(img, **kwargs):
        return {"text": ["$77.77"], "conf": ["2"]}

    monkeypatch.setattr(pytesseract, "image_to_data", unsure)
    report = verify_pdf(price_list())
    assert [(f.status, f.human_sees) for f in report.fields] == [(REVIEW, "$77.77")] * 3  # kept as evidence
    assert report.safe_values == {}
    text = safe_text(report)
    assert "$77.77" not in text and text.count(NO_VISIBLE_VALUE) == 3


# --- Tesseract missing or crashing ---------------------------------------------------

def test_an_ocr_failure_is_counted_out_of_all_the_fields():
    ok, broken = field("a", MATCH, human="$1.00"), unread("fee", label="Fee")
    assert decide([ok, broken], [])[0] == Verdict.PASS  # one unreadable line item alone is normal
    verdict, risk, summary, safe = decide([ok, broken], [], ocr_errors=1)
    assert (verdict, risk, summary) == (Verdict.REVIEW, 50, "REVIEW: " + OCR_FAILED_1_OF_2)
    assert safe == {"a": "$1.00"}
    assert decide([broken, unread("tip", label="Tip")], [], ocr_errors=2)[2] == (
        "REVIEW: OCR failed on 2 of 2 financial fields, so the page could not confirm them.")
    assert decide([broken], [], ocr_errors=1)[2] == "REVIEW: OCR failed on 1 of 1 financial field, so the page could not confirm it."


def test_an_ocr_failure_never_weakens_a_verdict_and_is_always_said():
    broken = unread("fee", label="Fee")
    bad = field("total", MISMATCH, label="Total Due", human="$2.00")
    verdict, risk, summary, safe = decide([bad, broken], [], ocr_errors=1)
    assert (verdict, risk) == (Verdict.BLOCK, 85)  # what was seen to be wrong is still wrong
    assert summary == "BLOCK: 1 field disagrees. Total Due: agent reads $1.00, humans see $2.00. " + OCR_FAILED_1_OF_2
    assert safe == {"total": "$2.00"}
    verdict, risk, summary, _ = decide([skipped("b", label="Line 2"), broken], [], 1, ocr_errors=1)
    assert (verdict, risk) == (Verdict.REVIEW, 60) and summary.endswith("so a human should look. " + OCR_FAILED_1_OF_2)
    verdict, risk, summary, _ = decide([unread("total", label="Total Due"), field("a", MATCH)], [], ocr_errors=1)
    assert (verdict, risk) == (Verdict.REVIEW, 55)
    assert summary == "REVIEW: 1 key field could not be confirmed. Total Due: agent reads $1.00. " + OCR_FAILED_1_OF_2


def test_one_crash_among_good_readings_is_not_a_pass(monkeypatch):
    """Three line items, and Tesseract crashes on the second. Nothing is wrong with the other
    two, and nothing is known about that one."""
    pdf = price_list()
    assert verify_pdf(pdf).verdict == Verdict.PASS
    calls = crash_on(monkeypatch, 2)
    report = verify_pdf(pdf)
    assert len(calls) == 3 and [f.status for f in report.fields] == [MATCH, REVIEW, MATCH]
    assert (report.verdict, report.risk) == (Verdict.REVIEW, 50)
    assert report.summary == "REVIEW: OCR failed on 1 of 3 financial fields, so the page could not confirm it."
    assert report.safe_values == {"item": "$19.99", "item_3": "$21.99"}


def test_a_crash_on_an_earlier_page_is_not_forgotten(monkeypatch):
    crash_on(monkeypatch, 1)
    report = verify_pdf(price_list(pages=2, rows=1))
    assert [(f.page, f.status) for f in report.fields] == [(0, REVIEW), (1, MATCH)]
    assert report.verdict == Verdict.REVIEW and report.summary == "REVIEW: " + OCR_FAILED_1_OF_2


def test_a_crash_during_the_second_look_is_an_ocr_failure_too(monkeypatch):
    """The first run reads another number than the text layer, so the engine looks again
    before accusing anyone. A crash there used to be swallowed: the field stayed "not
    confirmed", and under a minor label the document passed."""
    calls: list[int] = []

    def fake(img, **kwargs):
        calls.append(1)
        if len(calls) > 1:
            raise RuntimeError("tesseract crashed")
        return {"text": ["$99.99"], "conf": ["96"]}

    monkeypatch.setattr(pytesseract, "image_to_data", fake)
    report = verify_pdf(price_list(rows=1))
    assert len(calls) == 2
    only = report.fields[0]
    assert (only.status, only.agent_reads, only.human_sees) == (REVIEW, "$19.99", "$99.99")  # the first reading stands, unconfirmed
    assert report.verdict == Verdict.REVIEW
    assert report.summary == "REVIEW: OCR failed on 1 of 1 financial field, so the page could not confirm it."
    assert report.safe_values == {}


# --- a minor field Layer 1 flagged ---------------------------------------------------

def test_a_pass_does_not_claim_no_sign_of_tampering_about_a_field_layer_1_flagged():
    ok, plain = field("a", MATCH, human="$1.00"), unread("fee", label="Fee")
    flagged = field("tip", REVIEW, label="Tip", attack="tiny_text", evidence=["Font size is 0.5 pt.", UNREAD])
    start = "PASS: 1 of 2 financial fields match what a human sees; 1 minor field could not be double-checked by OCR"
    assert decide([ok, plain], [])[2] == start + ", with no sign of tampering."
    assert decide([ok, flagged], [])[2] == start + ". Layer 1 flagged it (Tip): Font size is 0.5 pt."
    assert decide([ok, plain, flagged], [])[2] == (
        "PASS: 1 of 3 financial fields match what a human sees; 2 minor fields could not be double-checked by OCR. "
        "Layer 1 flagged 1 of them, for example Tip: Font size is 0.5 pt.")
    bare = decide([ok, field("tip", REVIEW, label="Tip", attack="tiny_text")], [])[2]
    assert bare.endswith("Layer 1 flagged it (Tip).") and "None" not in bare
    # a flagged field that the page did confirm (a searchable scan's hidden layer) is not one of "them"
    confirmed = field("s", MATCH, human="$1.00", attack="invisible_text", evidence=[INVISIBLE])
    assert decide([confirmed, plain], [])[2] == start + ", with no sign of tampering."


# --- OCR switched off (TWOFACE_LAYERS: the benchmark's ablation) ----------------------

def test_with_ocr_off_no_value_is_called_confirmed(monkeypatch, tmp_path):
    """Layer 1 cannot see a remapped font, so this poisoned file passes: that is what the
    ablation measures. But nobody compared anything with the page, so the text layer's
    $9,400.00 (the page prints $2,400.00) is not handed on as a safe value."""
    monkeypatch.setenv("TWOFACE_LAYERS", "1")
    report = verify_pdf(pdfs.build_remap(tmp_path))
    assert report.verdict == Verdict.PASS and report.layers_used == ["layer1"]
    assert report.summary.startswith("PASS (Layer 1 only): no hiding trick found on ")
    assert report.safe_values == {}
    text = safe_text(report)
    assert "$9,400.00" not in text and text.count(NO_VISIBLE_VALUE) == len(report.fields)


def test_a_layer_1_block_speaks_for_the_text_layer_only(monkeypatch):
    monkeypatch.setenv("TWOFACE_LAYERS", "1")
    report = verify_pdf(pdfs.build(pdfs.invisible))
    assert (report.verdict, report.risk) == (Verdict.BLOCK, 85)
    assert report.summary == ("BLOCK (Layer 1 only): 1 field uses a hiding trick. Total Due: agent reads $42,000.00. "
                              + INVISIBLE + " OCR is off, so the text was not compared with the page.")
    assert report.safe_values == {}  # with OCR on, the other four fields are confirmed and listed


def test_the_layer_1_only_wording():
    off = " OCR is off, so the text was not compared with the page."
    one, trick = field("a", MATCH, human="$1.00"), field("t", HIDDEN, label="Total Due", evidence=[INVISIBLE])
    assert decide([], [], ocr_ran=False)[2] == "PASS: no financial fields found."
    assert decide([one], [], ocr_ran=False)[2] == "PASS (Layer 1 only): no hiding trick found on 1 financial field." + off
    assert decide([one, one], [], ocr_ran=False)[2] == "PASS (Layer 1 only): no hiding trick found on 2 financial fields." + off
    verdict, risk, summary, safe = decide([one, trick, trick], [], ocr_ran=False)
    assert (verdict, risk, safe) == (Verdict.BLOCK, 90, {})
    assert summary.startswith("BLOCK (Layer 1 only): 2 fields use a hiding trick. Total Due: agent reads $1.00. " + INVISIBLE)
    assert "Layer 1 only" not in decide([one], [])[2] and decide([one], [])[3] == {"a": "$1.00"}


# --- a crash is never a mismatch, and what the summary keeps ---------------------------

def test_a_first_misreading_does_not_stand_when_the_second_look_crashed(monkeypatch):
    """An honest scan: Layer 1 flags every number (its text layer is invisible), so one
    reading at 60% or more used to be enough for a mismatch. The second look is what clears
    such a number, and here it crashed: the first reading is unconfirmed, not a BLOCK."""
    real, state = pytesseract.image_to_data, []

    def fake(img, **kwargs):
        if state:
            raise RuntimeError("tesseract crashed")  # every run after the misreading
        if "$" not in kwargs["config"]:
            return real(img, **kwargs)  # dates and plain numbers before it are read as they are
        state.append(1)
        return {"text": ["$99.99"], "conf": ["70"]}

    monkeypatch.setattr(pytesseract, "image_to_data", fake)
    report = verify_pdf(pdfs.build_searchable_scan())
    misread = next(f for f in report.fields if f.human_sees == "$99.99")
    assert misread.attack_type == "invisible_text" and misread.status == REVIEW
    assert misread.evidence[-1] == OCR_FAILED and "Rendered pixels read $99.99 (OCR 70%)." in misread.evidence
    assert not [f for f in report.fields if f.status in (MISMATCH, HIDDEN)]
    assert report.verdict == Verdict.REVIEW and misread.name not in report.safe_values
    assert "humans see" not in report.summary and "nothing is visible" not in report.summary
    assert "OCR failed on " in report.summary


def test_a_repeated_wrong_reading_is_not_a_mismatch_when_the_second_look_crashed(monkeypatch):
    """The same wrong number three times, then a crash. Without the crash this is the font-remap
    rule's mismatch; with it, the look that could have cleared the number never finished."""
    calls: list[int] = []

    def fake(img, **kwargs):
        calls.append(1)
        if len(calls) > 3:
            raise RuntimeError("tesseract crashed")
        return {"text": ["$99.99"], "conf": ["96"]}

    monkeypatch.setattr(pytesseract, "image_to_data", fake)
    report = verify_pdf(price_list(rows=1))
    assert len(calls) == 4 and (report.fields[0].status, report.fields[0].human_sees) == (REVIEW, "$99.99")
    assert report.verdict == Verdict.REVIEW and report.safe_values == {}


def test_nothing_read_plus_a_crash_is_not_called_hidden(monkeypatch):
    """Layer 1 flagged the total, the first look read nothing and saw no ink, and the second
    look crashed. "Nothing visible on the page" would be a claim nobody checked to the end."""
    monkeypatch.setattr(engine, "read_candidate", lambda page, cand, budget=None: OcrResult(source="none"))

    def crashed(page, cand, first, budget=None):
        first.error = True
        return first

    monkeypatch.setattr(engine, "reread", crashed)
    report = verify_pdf(pdfs.build(pdfs.invisible))
    assert HIDDEN not in [f.status for f in report.fields] and report.verdict == Verdict.REVIEW
    assert "nothing is visible" not in report.summary


def test_the_field_itself_says_that_ocr_failed_and_that_is_enough():
    """decide() hears of a failure twice: the engine's count and the field's own line. A date
    is never a key field, so only this rule keeps a crash on one from passing."""
    date = field("due", REVIEW, label="Due Date", kind="date", evidence=[OCR_FAILED])
    verdict, risk, summary, _ = decide([field("a", MATCH, human="$1.00"), date], [])
    assert (verdict, risk, summary) == (Verdict.REVIEW, 50, "REVIEW: " + OCR_FAILED_1_OF_2)


def test_a_pass_turned_into_review_keeps_what_the_pass_sentence_knew():
    ok = field("a", MATCH, human="$1.00")
    broken = field("fee", REVIEW, label="Fee", evidence=[OCR_FAILED])
    flagged = field("tip", REVIEW, label="Tip", attack="tiny_text", evidence=["Font size is 0.5 pt.", UNREAD])
    assert decide([ok, broken, flagged], [])[2] == (
        "REVIEW: OCR failed on 1 of 3 financial fields, so the page could not confirm it. "
        "1 other minor field could not be double-checked by OCR. "
        "Layer 1 flagged 1 of the minor fields, for example Tip: Font size is 0.5 pt.")
    only = field("tip", REVIEW, label="Tip", attack="tiny_text", evidence=["Font size is 0.5 pt.", OCR_FAILED])
    assert decide([ok, only], [])[2] == "REVIEW: " + OCR_FAILED_1_OF_2 + " Layer 1 flagged a minor field (Tip): Font size is 0.5 pt."


def test_one_field_is_said_in_the_singular():
    assert decide([field("a", MATCH, human="$1.00")], [])[2] == "PASS: the 1 financial field matches what a human sees."
    assert decide([unread("fee", label="Fee")], [])[2] == (
        "PASS: the 1 financial field is a minor one that could not be double-checked by OCR, with no sign of tampering.")
    assert "1 of 1 financial field was not compared with the page" in decide([skipped("x")], [], 1)[2]


# --- the risk numbers and the small print of the summaries -----------------------------

def test_risk_never_leaves_its_range():
    trick = field("t", HIDDEN, label="Total Due", evidence=[INVISIBLE])
    assert decide([trick] * 6, [], ocr_ran=False)[1] == 100  # 80 + 5 each would be 110
    assert decide([field(f"b{i}", MISMATCH, human="$2.00") for i in range(6)], [])[1] == 100
    one = field("a", MATCH, human="$1.00")
    assert [decide([one], [None] * k, ocr_ran=False)[1] for k in (0, 3, 50)] == [0, 9, 25]  # 3 a finding, at most 25
    assert [decide([], [None] * k, ocr_ran=False)[1] for k in (0, 3, 50)] == [0, 9, 25]
    assert [decide([one], [None] * k)[1] for k in (0, 3, 50)] == [0, 9, 25]


def test_a_trick_on_a_skipped_minor_field_counts_too():
    minor = skipped("tip", "Font size is 0.5 pt.", label="Tip", attack="tiny_text")
    verdict, risk, summary, _ = decide([field("a", MATCH, human="$1.00"), minor], [], 1)
    assert (verdict, risk) == (Verdict.REVIEW, 75) and "key field" not in summary
    assert summary.endswith("Layer 1 flagged 1 of the fields that were not compared, for example Tip: Font size is 0.5 pt.")


def test_a_block_names_one_skipped_field_in_the_singular():
    bad = field("total", MISMATCH, label="Total Due", human="$2.00")
    assert " 1 more field was not compared with the page: " in decide([bad, skipped("b")], [], 1)[2]


def test_at_most_three_fields_are_named_in_a_summary():
    bad = [field(f"t{i}", MISMATCH, label=f"Total {i}", human="$2.00") for i in range(4)]
    summary = decide(bad, [])[2]
    assert summary.startswith("BLOCK: 4 fields disagree. ") and "Total 2:" in summary and "Total 3:" not in summary
    tricks = [field(f"t{i}", HIDDEN, label=f"Total {i}", evidence=[INVISIBLE]) for i in range(4)]
    off = decide(tricks, [], ocr_ran=False)[2]
    assert "Total 2:" in off and "Total 3:" not in off
    keys = decide([unread(f"t{i}", label=f"Total {i}") for i in range(4)], [])[2]
    assert "Total 2:" in keys and "Total 3:" not in keys


# --- OCR off: no field speaks for the page ---------------------------------------------

def test_with_ocr_off_no_field_has_a_human_sees(monkeypatch):
    monkeypatch.setenv("TWOFACE_LAYERS", "1")
    for pdf in (pdfs.build(pdfs.clean), pdfs.build(pdfs.invisible)):
        report = verify_pdf(pdf)
        assert report.fields and all(f.human_sees is None and f.evidence[-1] == OCR_OFF for f in report.fields)
    assert OCR_OFF.startswith("Not compared with the page")  # the web app prints "not compared" on these words


# --- the value of a mismatch is the first look's own reading ----------------------------

def test_a_longer_number_from_the_second_look_never_replaces_the_first_reading(monkeypatch):
    """The page prints $1,250.00 next to a "3", and the text layer says $9,250.00. The first
    look read the amount exactly. The second look's wide crops glue the neighbour on and read
    "$31,250.00" twice. A number printed nowhere must not be handed on as the page's value."""
    exact = dict(value="$1,250.00", conf=96.0, ink=True, all_values=["$1,250.00"])
    monkeypatch.setattr(engine, "read_candidate", lambda page, cand, budget=None: OcrResult(**exact))

    def second_look(page, cand, first, budget=None):
        first.alt_values = ["$1,250.00", "$1,250.00", "$31,250.00", "$31,250.00"]
        return first

    monkeypatch.setattr(engine, "reread", second_look)
    report = verify_pdf(pdfs.build(pdfs.invisible))
    total = next(f for f in report.fields if f.name == "total_due")
    assert (total.status, total.human_sees, total.ocr_confidence) == (MISMATCH, "$1,250.00", 96.0)
    assert report.verdict == Verdict.BLOCK and report.safe_values["total_due"] == "$1,250.00"
    assert not any("31,250" in line for f in report.fields for line in f.evidence) and "31,250" not in report.summary


def test_the_real_second_look_does_not_let_a_glued_neighbour_win(monkeypatch):
    """The same, one layer down: the real second look runs, and only its two wide crops are
    made to read a neighbouring "3" glued onto the amount, as they do on a real page that
    prints a digit beside it. The value handed on must stay the first look's reading."""
    before = verify_pdf(pdfs.build(pdfs.invisible))
    real, narrowest, glued = layer2._ocr_box, {}, []

    def with_a_neighbour(page, box, kind, *args, **kwargs):
        res = real(page, box, kind, *args, **kwargs)
        line, width = round(box[1]), box[2] - box[0]
        narrowest[line] = min(narrowest.get(line, width), width)
        if kind == "amount" and res.all_values and width > narrowest[line] * 1.05:  # a wide crop
            res.all_values = [re.sub(r"(?=\d)", "3", res.all_values[0], count=1)]
            res.value = res.all_values[0]
            glued.append(res.value)
        return res

    monkeypatch.setattr(layer2, "_ocr_box", with_a_neighbour)
    report = verify_pdf(pdfs.build(pdfs.invisible))
    assert len(glued) >= 2 and len(set(glued)) == 1  # the longer number was read twice
    assert report.verdict == before.verdict == Verdict.BLOCK and report.safe_values == before.safe_values
    assert [(f.status, f.human_sees) for f in report.fields] == [(f.status, f.human_sees) for f in before.fields]
    assert glued[0] not in report.safe_values.values() and glued[0].lstrip("$") not in report.summary


def test_a_label_that_holds_the_summary_s_own_words_is_printed_as_it_is():
    """The two Layer 1 sentences are built from their parts. Replacing words in the finished
    sentence would also rewrite a field's label that happens to contain them."""
    ok = field("a", MATCH, human="$1.00")
    odd = "We flagged it (x) of them,"
    only = field("tip", REVIEW, label=odd, attack="tiny_text", evidence=["Font size is 0.5 pt.", OCR_FAILED])
    assert decide([ok, only], [])[2] == f"REVIEW: {OCR_FAILED_1_OF_2} Layer 1 flagged a minor field ({odd}): Font size is 0.5 pt."
