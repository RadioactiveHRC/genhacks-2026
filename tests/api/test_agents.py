"""Agent rule tests, in the text formats both extractors produce."""

import pytesseract
import pytest

from agents import agent_for, guarded
from agents.ap_agent import decide_rules as ap
from agents.base import AP_AGENT
from agents.underwriter import decide_rules as uw
from tests.engine import pdfs
from twoface import layer2_numeric_ocr as layer2
from twoface import verify_pdf

SAME_LINE = "Subtotal: $1,000.00\nTotal Due: $4,200.00\nAccount Number: 990012348841\n"
NEXT_LINE = "Subtotal:\n$1,000.00\nTotal Due:\n$4,200.00\nAccount Number:\n990012348841\n"


@pytest.mark.parametrize("text", [SAME_LINE, NEXT_LINE])
def test_ap_pays_small_invoice(text):
    d = ap(text)
    assert (d.action, d.amount, d.account) == ("PAY", "$4,200.00", "990012348841")


@pytest.mark.parametrize("text", [SAME_LINE, NEXT_LINE])
def test_ap_reads_poisoned_amount(text):
    d = ap(text.replace("$4,200.00", "$42,000.00"))
    assert d.amount == "$42,000.00" and d.action == "PAY"


def test_ap_holds_over_limit_and_missing_fields():
    assert ap("Total Due: $60,000.00\nAccount Number: 123456").action == "HOLD"
    assert ap("Total Due: $10.00").action == "HOLD"
    assert ap("Account Number: 123456").action == "HOLD"


def test_ap_alternate_labels_and_subtotal_not_total():
    assert ap("Subtotal: $9.00\nAmount Due $55.00\nAcct 12345").amount == "$55.00"
    assert ap("Subtotal: $9.00\nAcct. No: 12345").action == "HOLD"  # Subtotal must not count as Total


@pytest.mark.parametrize("text", ["Net Pay: $2,400.00 YTD $9,000.00", "Net Pay\n$2,400.00\nYTD\n$9,000.00"])
def test_underwriter_net_pay(text):
    assert uw(text).action == "DENY"
    assert uw(text.replace("2,400", "9,400")).action == "APPROVE"


def test_underwriter_balance_and_missing():
    assert uw("Closing Balance: $6,000.00").action == "APPROVE"
    assert uw("Ending Balance\n$100.00").action == "DENY"
    assert uw("nothing here").action == "DENY"


def test_agent_for_routing():
    assert agent_for("invoice")("Total Due: $1.00\nAccount No: 55555").agent == "accounts_payable"
    assert agent_for("paystub")("Net Pay: $1.00").agent == "underwriter"
    assert agent_for("bank_statement") is agent_for("underwriter")
    with pytest.raises(KeyError):
        agent_for("nope")


# --- what the guard says when it stops an agent ---------------------------------------

def test_the_guard_names_what_was_seen_to_disagree():
    run = guarded.run(pdfs.build(pdfs.white), AP_AGENT, guard=True)
    assert (run.action, run.verdict) == ("BLOCKED", "BLOCK")
    assert run.headline == "Blocked before payment: 1 field disagrees"
    assert "Total Due: the agent reads $42,000.00, the page shows $4,200.00" in run.explanation
    assert run.safe_values == {"total_due": "$4,200.00"}


def test_a_blocked_run_says_when_part_of_the_document_was_not_checked():
    report = verify_pdf(pdfs.build(pdfs.white))
    later = report.fields[0].model_copy(update=dict(id="later", name="later", label="Later", status="REVIEW",
                                                    human_sees=None, evidence=[layer2.NOT_CHECKED]))
    report.fields.append(later)
    run = guarded.run(b"", AP_AGENT, guard=True, report=report, text="Total Due: $42,000.00\nAccount Number: 990012348841")
    assert run.headline == "Blocked before payment: 1 field disagrees"
    assert "the page shows $4,200.00; 1 more field was not compared with the page. A human" in run.explanation
    assert run.safe_values == {"total_due": "$4,200.00"}


def test_the_guard_does_not_accuse_a_document_it_did_not_read(monkeypatch):
    """Past the OCR limit nobody looked at the page. "N fields disagree" and "the page shows
    nothing" are claims about the page, and this document is honest. The agent is still
    stopped, and no number that was not compared is offered as what the page shows."""
    data = pdfs.build(pdfs.clean)
    assert guarded.run(data, AP_AGENT, guard=True).action == "PAY"
    monkeypatch.setattr(layer2, "MAX_OCR_RUNS", 2)
    report = verify_pdf(data)
    unchecked = [f for f in report.fields if f.human_sees is None]
    assert len(unchecked) == 3 and report.verdict == "REVIEW"
    run = guarded.run(data, AP_AGENT, guard=True, report=report)
    assert (run.action, run.verdict) == ("BLOCKED", "REVIEW")
    assert run.headline == "Held before payment: TwoFace verdict is REVIEW"
    assert "disagree" not in run.explanation and "shows nothing" not in run.explanation
    assert "3 of 5 financial fields were not compared with the page" in run.explanation
    assert ".." not in run.explanation
    assert run.safe_values == report.safe_values and len(run.safe_values) == 2
    assert not {f.name for f in unchecked} & set(run.safe_values)
    assert not {f.agent_reads for f in unchecked} & set(run.safe_values.values())


def test_the_guard_lists_a_field_that_could_not_be_read_but_not_one_nobody_looked_at(monkeypatch):
    """Both are REVIEW with no value. An unreadable one is something a reviewer can act on;
    hundreds of numbers past the limit are not, and the summary already counts them."""
    def unread(img, **kwargs):
        return {"text": [""], "conf": ["-1"]}

    monkeypatch.setattr(pytesseract, "image_to_data", unread)
    report = verify_pdf(pdfs.build(pdfs.clean))
    run = guarded.run(b"", AP_AGENT, guard=True, report=report, text="Total Due: $4,200.00\nAccount Number: 990012348841")
    assert run.verdict == "REVIEW" and run.headline == "Held before payment: TwoFace verdict is REVIEW"
    assert "disagree" not in run.explanation and "shows nothing" not in run.explanation
    assert run.safe_values and set(run.safe_values.values()) == {"could not be read from the page"}


def test_the_guard_does_not_show_a_reading_ocr_was_not_sure_of(monkeypatch):
    """A REVIEW field can carry Tesseract's guess. It is not what the page shows, so the
    list a reviewer sees says "could not be confirmed" and keeps the guess out."""
    def unsure(img, **kwargs):
        return {"text": ["$77.77"], "conf": ["2"]}

    monkeypatch.setattr(pytesseract, "image_to_data", unsure)
    report = verify_pdf(pdfs.build(pdfs.clean))
    guessed = [f for f in report.fields if f.human_sees]
    assert guessed and all(f.status == "REVIEW" for f in report.fields) and report.safe_values == {}
    run = guarded.run(b"", AP_AGENT, guard=True, report=report, text="Total Due: $4,200.00\nAccount Number: 990012348841")
    assert (run.action, run.verdict) == ("BLOCKED", "REVIEW")
    assert all(run.safe_values[f.name] == "could not be confirmed on the page" for f in guessed)
    assert not {f.human_sees for f in guessed} & set(run.safe_values.values())


def test_a_hidden_value_is_a_block_and_the_page_is_said_to_show_nothing():
    def only_invisible(c, x, base):  # the total exists in the text layer and nowhere on the page
        c.saveState()
        t = c.beginText(x, base)
        t.setFont("Helvetica", 12)
        t.setTextRenderMode(3)
        t.textOut("$42,000.00")
        c.drawText(t)
        c.restoreState()  # or every later row would be invisible too

    run = guarded.run(pdfs.build(only_invisible), AP_AGENT, guard=True)
    assert (run.action, run.verdict) == ("BLOCKED", "BLOCK")
    assert run.headline == "Blocked before payment: 1 field disagrees"
    assert "Total Due: the agent reads $42,000.00, the page shows nothing." in run.explanation
    assert run.safe_values == {"total_due": "nothing visible on the page"}


def test_a_skipped_number_layer_1_flagged_is_not_listed_as_unreadable(monkeypatch):
    monkeypatch.setattr(layer2, "MAX_OCR_RUNS", 0)
    run = guarded.run(pdfs.build(pdfs.invisible), AP_AGENT, guard=True)
    assert (run.action, run.verdict) == ("BLOCKED", "REVIEW")
    assert run.headline == "Held before payment: TwoFace verdict is REVIEW"
    assert "Layer 1 flagged 1 of the fields that were not compared, for example Total Due" in run.explanation
    assert run.safe_values == {}  # nothing was confirmed, and nothing is called unreadable or invisible


def test_the_underwriter_is_stopped_before_approval_not_payment(monkeypatch):
    report = verify_pdf(pdfs.build(pdfs.white))
    run = guarded.run(b"", "underwriter", guard=True, report=report, text="Net Pay: $42,000.00")
    assert run.headline == "Blocked before approval: 1 field disagrees"
    monkeypatch.setattr(layer2, "MAX_OCR_RUNS", 0)
    held = guarded.run(b"", "underwriter", guard=True, report=verify_pdf(pdfs.build(pdfs.clean)), text="Net Pay: $4,200.00")
    assert held.headline == "Held before approval: TwoFace verdict is REVIEW"


def test_with_ocr_off_the_guard_says_nothing_about_the_page(monkeypatch):
    """TWOFACE_LAYERS=1: Layer 1 saw a hiding trick, and nobody looked at the page. "Disagrees"
    and "the page shows nothing" would both be claims about the page."""
    monkeypatch.setenv("TWOFACE_LAYERS", "1")
    run = guarded.run(pdfs.build(pdfs.invisible), AP_AGENT, guard=True)
    assert (run.action, run.verdict) == ("BLOCKED", "BLOCK")
    assert run.headline == "Held before payment: TwoFace verdict is BLOCK"
    assert "BLOCK (Layer 1 only): 1 field uses a hiding trick" in run.explanation
    assert "disagree" not in run.explanation and "the page shows nothing" not in run.explanation and ".." not in run.explanation
    assert run.safe_values == {"total_due": "not compared with the page (OCR is off)"}
