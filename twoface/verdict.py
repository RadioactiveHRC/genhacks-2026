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
- REVIEW if OCR itself failed on a field (Tesseract missing or crashed): the
  check did not run to the end, whatever the field is called.
- PASS   otherwise. An unconfirmed reading of a minor field (a line-item unit
  price) is listed in the report but does not stop the agent, which does not
  act on that number. The summary counts such fields, and says so when Layer 1
  flagged one of them.

safe_values holds a field only when the page confirmed its value: MATCH (text
and pixels agree) and MISMATCH (what the page shows). A HIDDEN field has no
visible value. A REVIEW field's human_sees, when it has one, is an OCR reading
that could not be confirmed: evidence for a person, not a value to act on.
With OCR switched off nothing is compared, so nothing is confirmed.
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


def _layer1_only(fields: list[FieldResult], findings: list[Finding],
                 tricks: list[FieldResult]) -> tuple[Verdict, int, str, dict[str, str]]:
    """OCR is switched off (TWOFACE_LAYERS: the benchmark's ablation, or a machine with no
    Tesseract). Layer 1's findings are all there is. Nothing was compared with the page, so no
    sentence here may say what a human sees, and no value is confirmed: safe_values is empty."""
    tail = " OCR is off, so the text was not compared with the page."
    if tricks:
        n = len(tricks)
        named = " ".join(f"{f.label or f.name}: agent reads {f.agent_reads}." + (f" {f.evidence[0]}" if f.evidence else "")
                         for f in tricks[:3])
        return (Verdict.BLOCK, min(100, 80 + 5 * n),
                f"BLOCK (Layer 1 only): {n} field{'s use' if n != 1 else ' uses'} a hiding trick. {named}{tail}", {})
    if not fields:
        return Verdict.PASS, min(25, 3 * len(findings)), "PASS: no financial fields found.", {}
    return (Verdict.PASS, min(25, 3 * len(findings)),
            f"PASS (Layer 1 only): no hiding trick found on {len(fields)} financial "
            f"field{'s' if len(fields) != 1 else ''}.{tail}", {})


def decide(fields: list[FieldResult], findings: list[Finding], unchecked: int = 0, *,
           ocr_errors: int = 0, ocr_ran: bool = True) -> tuple[Verdict, int, str, dict[str, str]]:
    """`unchecked`: how many of `fields` the engine counted as not compared with the page (OCR
    budget spent). The fields say so themselves too (`not_compared`), and the larger number
    counts: losing either signal must not turn "nobody looked" into PASS.
    `ocr_errors`: on how many of `fields` Tesseract was missing or crashed.
    `ocr_ran`: False when TWOFACE_LAYERS switched OCR off."""
    bad = [f for f in fields if f.status in (FieldStatus.MISMATCH, FieldStatus.HIDDEN)]
    if not ocr_ran:
        return _layer1_only(fields, findings, bad)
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
        # Checking less must never look better than checking more. A key field that was skipped
        # counts like one that could not be read, and a trick Layer 1 saw on a skipped field
        # counts most.
        flagged = [f for f in skipped if f.attack_type]
        key = [f for f in skipped if is_critical(f)]
        unconfirmed_key = len(critical_review) + len(key)
        verdict = Verdict.REVIEW
        risk = max(60, min(75, 50 + 5 * unconfirmed_key) if unconfirmed_key else 0, 75 if flagged else 0)
        summary = ("REVIEW: TwoFace stops checking a document after a fixed amount of work. "
                   f"{unchecked} of {len(fields)} financial fields {'were' if unchecked != 1 else 'was'} "
                   "not compared with the page")
        if key:
            summary += (f", including {len(key)} key field{'s' if len(key) != 1 else ''} ("
                        + ", ".join(f.label or f.name for f in key[:3]) + (", ..." if len(key) > 3 else "") + ")")
        summary += ", so a human should look."
        if flagged:  # Layer 1 looks at every number whatever the budget: say what it saw
            first = flagged[0]
            why = next((line for line in first.evidence if line != NOT_CHECKED), None)
            summary += f" Layer 1 flagged {len(flagged)} of the fields that were not compared" + (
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
            n = len(minor_review)
            summary = (f"PASS: {matched} of {len(fields)} financial fields match what a human sees; "
                       f"{n} minor field{'s' if n != 1 else ''} could not be double-checked by OCR")
            flagged = [f for f in minor_review if f.attack_type]
            if flagged:  # "no sign of tampering" would contradict the report's own evidence
                first = flagged[0]
                who, why = first.label or first.name, (first.evidence[0] if first.evidence else None)
                summary += (f". Layer 1 flagged it ({who})" if n == 1 else
                            f". Layer 1 flagged {len(flagged)} of them, for example {who}") + (f": {why}" if why else ".")
            else:
                summary += ", with no sign of tampering."
        else:
            summary = f"PASS: all {len(fields)} financial fields match what a human sees."
    if ocr_errors:
        # Tesseract was missing or crashed on some field, so the check did not run to the end.
        # verdict.py lets an unread "minor" field through, because one unreadable line item is
        # normal. A broken OCR engine is different: no PASS, however the fields are labelled.
        failed = (f"OCR failed on {ocr_errors} of {len(fields)} financial field{'s' if len(fields) != 1 else ''}, "
                  f"so the page could not confirm {'it' if ocr_errors == 1 else 'them'}.")
        if verdict == Verdict.PASS:
            verdict, risk, summary = Verdict.REVIEW, max(risk, 50), "REVIEW: " + failed
        else:
            summary += " " + failed
    safe = {}
    for f in fields:
        if f.status == FieldStatus.MATCH:
            safe[f.name] = f.agent_reads  # the text layer and the pixels agree
        elif f.status == FieldStatus.MISMATCH and f.human_sees:
            safe[f.name] = f.human_sees  # what the page shows, read with confidence
        # Anything else was not confirmed on the page, so it is left out: a HIDDEN field shows
        # nothing, and a REVIEW field was not read, was not reached, or was read without
        # confidence. That last kind has a human_sees, and it can be far off ("$1,118,887.00"
        # at 2% confidence where the page prints 11,188.87). Falling back to agent_reads would
        # be worse still: in a poisoned file that is the attacker's value. wrapper.safe_text and
        # the MCP docs both tell an agent to trust this dict.
    return verdict, risk, summary, safe
