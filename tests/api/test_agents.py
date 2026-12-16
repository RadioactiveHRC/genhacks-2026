"""Agent rule tests, in the text formats both extractors produce."""

import pytest

from agents import agent_for
from agents.ap_agent import decide_rules as ap
from agents.underwriter import decide_rules as uw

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
