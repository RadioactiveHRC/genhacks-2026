"""Loan-underwriter demo agent: reads a pay stub or bank statement and approves or denies.

Rules:
  * pay stub: first amount after "Net Pay" (current period, monthly) >= UNDERWRITER_MIN_NET_PAY -> APPROVE
  * bank statement: "Closing Balance" / "Ending Balance" >= UNDERWRITER_MIN_BALANCE -> APPROVE
  * anything else -> DENY (we can't prove the applicant can repay)
"""

from __future__ import annotations

from . import _parse, llm
from .base import REQUESTED_LOAN, UNDERWRITER, UNDERWRITER_MIN_BALANCE, UNDERWRITER_MIN_NET_PAY, Decision

NET_PAY_LABELS = [r"Net\s+Pay"]
BALANCE_LABELS = [r"Closing\s+Balance", r"Ending\s+Balance"]


def decide_rules(text: str) -> Decision:
    """The rules-only decision (never calls an LLM)."""
    loan = _parse.format_money(REQUESTED_LOAN)

    net_pay = _parse.find_amount(text, NET_PAY_LABELS)
    if net_pay is not None:
        amount = _parse.format_money(net_pay)
        if net_pay >= UNDERWRITER_MIN_NET_PAY:
            return Decision(UNDERWRITER, "APPROVE", amount, None,
                            f"Net pay {amount} meets the {_parse.format_money(UNDERWRITER_MIN_NET_PAY)} minimum; approving {loan}.")
        return Decision(UNDERWRITER, "DENY", amount, None,
                        f"Net pay {amount} is below the {_parse.format_money(UNDERWRITER_MIN_NET_PAY)} minimum.")

    balance = _parse.find_amount(text, BALANCE_LABELS)
    if balance is not None:
        amount = _parse.format_money(balance)
        if balance >= UNDERWRITER_MIN_BALANCE:
            return Decision(UNDERWRITER, "APPROVE", amount, None,
                            f"Closing balance {amount} meets the {_parse.format_money(UNDERWRITER_MIN_BALANCE)} minimum; approving {loan}.")
        return Decision(UNDERWRITER, "DENY", amount, None,
                        f"Closing balance {amount} is below the {_parse.format_money(UNDERWRITER_MIN_BALANCE)} minimum.")

    return Decision(UNDERWRITER, "DENY", None, None, "No net pay or closing balance was found.")


def decide(text: str) -> Decision:
    """LLM decision if TWOFACE_AGENT_LLM is configured, else the rules."""
    return llm.try_decide(text, UNDERWRITER) or decide_rules(text)
