"""Turn per-field results into one verdict, risk score, summary, safe values.

Policy:
- BLOCK  if ANY field is MISMATCH or HIDDEN (confirmed tampering, any field).
- REVIEW if a decision-critical field (total, balance, net pay, account or
  routing number...) could not be confirmed. An agent acts on these numbers, so
  a human should glance first.
- REVIEW if any field was not checked at all, because the document needs more
  OCR work than one document gets (layer2_numeric_ocr.OcrBudget). A document
  must not earn a PASS by being too costly to check. Such a field is not called
  "unreadable" or "nothing visible" anywhere: nobody looked at the page for it.
- PASS   otherwise. Unconfirmed OCR wobble on a minor field (a line-item unit
  price) is listed in the report but does not stop the agent: Layer 1 found no
  trick there and the agent does not act on that number.
"""

from __future__ import annotations

import re

from .layer2_numeric_ocr import NOT_CHECKED
from .schema import FieldResult, FieldStatus, Finding, Verdict

_CRITICAL_LABEL = re.compile(
    r"total|due|balance|net|gross|pay|amount|payment|remit|deposit|account|acct|routing|aba|iban|owed|sum",
    re.I,
)


def is_critical(f: FieldResult) -> bool:
    """Fields an AI agent typically acts on (pays, approves, transfers to).

    Bank accounts and routing numbers always count. Money counts when its printed
    label says total / due / balance / net pay etc. Dates never do, and neither
    does a sentence fragment from fine print ("if the balance falls below"),
    which starts with a lower-case word, unlike a real field label.
    """
    if f.kind in ("account", "routing"):
        return True
    if f.kind != "amount" or not f.label:
        return False
    if f.label[0].islower():
        return False
    return bool(_CRITICAL_LABEL.search(f.label))


def not_compared(f: FieldResult) -> bool:
    """A field the document's OCR budget did not reach. Nobody looked at the page for it, so
    it is neither "unreadable" nor "nothing visible": those are claims about the page."""
    return f.status == FieldStatus.REVIEW and NOT_CHECKED in f.evidence


def _key_fields(fields: list[FieldResult]) -> str:
    n = len(fields)
    return f"{n} key field{'s' if n != 1 else ''} could not be confirmed. " + " ".join(
        f"{f.label or f.name}: agent reads {f.agent_reads}." for f in fields[:3])


def _line(f: FieldResult) -> str:
    who = f.label or f.name
    if f.human_sees is None:
        return f"{who}: agent reads {f.agent_reads}, but nothing is visible on the page."
    return f"{who}: agent reads {f.agent_reads}, humans see {f.human_sees}."


def decide(fields: list[FieldResult], findings: list[Finding], unchecked: int = 0) -> tuple[Verdict, int, str, dict[str, str]]:
    """`unchecked`: how many of `fields` the engine counted as not compared with the page (OCR
    budget spent). The fields say so themselves too (`not_compared`), and the larger number
    counts: losing either signal must not turn "nobody looked" into PASS."""
    bad = [f for f in fields if f.status in (FieldStatus.MISMATCH, FieldStatus.HIDDEN)]
    skipped = [f for f in fields if not_compared(f)]
    unchecked = max(unchecked, len(skipped))
    review = [f for f in fields if f.status == FieldStatus.REVIEW and not not_compared(f)]
    critical_review = [f for f in review if is_critical(f)]
    minor_review = [f for f in review if not is_critical(f)]
    if bad:
        verdict, risk = Verdict.BLOCK, min(100, 80 + 5 * len(bad))
        n = len(bad)
        summary = f"BLOCK: {n} field{'s' if n != 1 else ''} disagree{'' if n != 1 else 's'}. " + " ".join(_line(f) for f in bad[:3])
        if unchecked:  # the fields named above are not the whole story
            summary += (f" {unchecked} more field{'s were' if unchecked != 1 else ' was'} not compared with the page: "
                        "TwoFace stops checking a document after a fixed amount of work.")
    elif unchecked:
        # Checking less must never look better than checking more: the risk is at least what
        # the fields that were read would give, and more if Layer 1 saw a trick on one we skipped.
        flagged = [f for f in skipped if f.attack_type]
        key = [f for f in skipped if is_critical(f)]
        verdict = Verdict.REVIEW
        risk = max(60, min(75, 50 + 5 * len(critical_review)) if critical_review else 0, 75 if flagged else 0)
        summary = ("REVIEW: TwoFace stops checking a document after a fixed amount of work. "
                   f"{unchecked} of {len(fields)} financial fields {'were' if unchecked != 1 else 'was'} "
                   "not compared with the page")
        if key:
            summary += (f", {len(key)} of them key field{'s' if len(key) != 1 else ''} ("
                        + ", ".join(f.label or f.name for f in key[:3]) + (", ..." if len(key) > 3 else "") + ")")
        summary += ", so a human should look."
        if flagged:  # Layer 1 looks at every number whatever the budget: say what it saw
            first = flagged[0]
            why = next((line for line in first.evidence if line != NOT_CHECKED), None)
            summary += f" Layer 1 flagged {len(flagged)} of them" + (
                f", for example {first.label or first.name}: {why}" if why else ".")
        if critical_review:
            summary += " Also, " + _key_fields(critical_review)
    elif critical_review:
        verdict, risk = Verdict.REVIEW, min(75, 50 + 5 * len(critical_review))
        summary = "REVIEW: " + _key_fields(critical_review)
    else:
        verdict, risk = Verdict.PASS, min(25, 3 * len(findings) + 2 * len(minor_review))
        matched = len(fields) - len(minor_review)
        if not fields:
            summary = "PASS: no financial fields found."
        elif minor_review:
            summary = (f"PASS: {matched} of {len(fields)} financial fields match what a human sees; "
                       f"{len(minor_review)} minor field{'s' if len(minor_review) != 1 else ''} could not be "
                       f"double-checked by OCR, with no sign of tampering.")
        else:
            summary = f"PASS: all {len(fields)} financial fields match what a human sees."
    safe = {}
    for f in fields:
        if f.status == FieldStatus.MATCH:
            safe[f.name] = f.agent_reads  # the text layer and the pixels agree
        elif f.human_sees:
            safe[f.name] = f.human_sees  # what the page actually shows
        # Otherwise no human-visible value exists: the field is HIDDEN, OCR couldn't read it, or
        # the document's OCR budget ran out before its turn. Leave it out. Falling back to agent_reads would hand the agent the attacker's value
        # under the name "safe" (wrapper.safe_text and the MCP docs both trust this dict).
    return verdict, risk, summary, safe
