"""Turn per-field results into one verdict, risk score, summary, safe values.

Policy:
- BLOCK  if ANY field is MISMATCH or HIDDEN (confirmed tampering, any field).
- REVIEW if a decision-critical field (total, balance, net pay, account or
  routing number...) could not be confirmed. An agent acts on these numbers, so
  a human should glance first.
- REVIEW if any field was not checked at all, because the document needs more
  OCR work than one document gets (layer2_numeric_ocr.OcrBudget). A document
  must not earn a PASS by being too costly to check.
- PASS   otherwise. Unconfirmed OCR wobble on a minor field (a line-item unit
  price) is listed in the report but does not stop the agent: Layer 1 found no
  trick there and the agent does not act on that number.
"""

from __future__ import annotations

import re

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


def _line(f: FieldResult) -> str:
    who = f.label or f.name
    if f.human_sees is None:
        return f"{who}: agent reads {f.agent_reads}, but nothing is visible on the page."
    return f"{who}: agent reads {f.agent_reads}, humans see {f.human_sees}."


def decide(fields: list[FieldResult], findings: list[Finding], unchecked: int = 0) -> tuple[Verdict, int, str, dict[str, str]]:
    """`unchecked`: how many of `fields` were not compared with the page (OCR budget spent)."""
    bad = [f for f in fields if f.status in (FieldStatus.MISMATCH, FieldStatus.HIDDEN)]
    review = [f for f in fields if f.status == FieldStatus.REVIEW]
    critical_review = [f for f in review if is_critical(f)]
    minor_review = [f for f in review if not is_critical(f)]
    if bad:
        verdict, risk = Verdict.BLOCK, min(100, 80 + 5 * len(bad))
        n = len(bad)
        summary = f"BLOCK: {n} field{'s' if n != 1 else ''} disagree{'' if n != 1 else 's'}. " + " ".join(_line(f) for f in bad[:3])
    elif unchecked:
        verdict, risk = Verdict.REVIEW, 60
        summary = (f"REVIEW: TwoFace stops checking a document after a fixed amount of work. "
                   f"{unchecked} of {len(fields)} numbers were not compared with the page, so a human should look.")
    elif critical_review:
        verdict, risk = Verdict.REVIEW, min(75, 50 + 5 * len(critical_review))
        n = len(critical_review)
        summary = f"REVIEW: {n} key field{'s' if n != 1 else ''} could not be confirmed. " + " ".join(
            f"{f.label or f.name}: agent reads {f.agent_reads}." for f in critical_review[:3])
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
        # Otherwise no human-visible value exists: the field is HIDDEN, or OCR couldn't run.
        # Leave it out. Falling back to agent_reads would hand the agent the attacker's value
        # under the name "safe" (wrapper.safe_text and the MCP docs both trust this dict).
    return verdict, risk, summary, safe
