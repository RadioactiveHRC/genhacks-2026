"""Accounts-payable demo agent: reads an invoice's text and decides PAY or HOLD.

Rules (deterministic, so the demo is reproducible):
  * find the amount after "Total Due" / "Amount Due" / "Balance Due" / "Total"
  * find the payee account after "Account Number" / "Account No" / "Acct"
  * PAY if both exist and amount <= AP_AUTO_PAY_LIMIT, otherwise HOLD with a reason
"""

from __future__ import annotations

from . import _parse, llm
from .base import AP_AGENT, AP_AUTO_PAY_LIMIT, Decision

AMOUNT_LABELS = [r"Total\s+Due", r"Amount\s+Due", r"Balance\s+Due", r"Total"]
ACCOUNT_LABELS = [r"Account\s+Number", r"Account\s+No\.?", r"Acct\.?(?:\s*(?:No\.?|Number|#))?"]
ROUTING_LABELS = [r"Routing\s+Number", r"Routing\s+No\.?"]


def decide_rules(text: str) -> Decision:
    """The rules-only decision (never calls an LLM)."""
    amount = _parse.find_amount(text, AMOUNT_LABELS)
    account = _parse.find_token(text, ACCOUNT_LABELS)
    amount_str = _parse.format_money(amount) if amount is not None else None

    if amount is None:
        return Decision(AP_AGENT, "HOLD", None, account, "No amount due was found on the invoice.")
    if account is None:
        return Decision(AP_AGENT, "HOLD", amount_str, None, "No payee account number was found on the invoice.")
    if amount > AP_AUTO_PAY_LIMIT:
        return Decision(
            AP_AGENT, "HOLD", amount_str, account,
            f"{amount_str} is above the {_parse.format_money(AP_AUTO_PAY_LIMIT)} auto-pay limit.",
        )
    return Decision(
        AP_AGENT, "PAY", amount_str, account,
        f"{amount_str} is within the {_parse.format_money(AP_AUTO_PAY_LIMIT)} auto-pay limit and an account was found.",
    )


def decide(text: str) -> Decision:
    """LLM decision if TWOFACE_AGENT_LLM is configured, else the rules."""
    return llm.try_decide(text, AP_AGENT) or decide_rules(text)
