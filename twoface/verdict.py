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
  check did not run to the end, whatever the field is called. Such a field is
  REVIEW itself (reconcile.py): a comparison that was not finished is neither
  a mismatch nor "nothing visible".
- REVIEW if any page was not read completely (page_reading.py): what the engine
  did not see is what it did not check. The fields of such a page are left out of
  safe_values, because a page that was only partly drawn confirms nothing: what
  did not arrive may have painted over what did.
- PASS   otherwise. A minor field (a line-item unit price, a date) that OCR
  could not confirm is listed in the report but does not change the verdict:
  one unreadable line item is normal in real documents. The summary counts
  such fields, and says so when Layer 1 flagged one of them. Which fields are
  minor is read from their labels and from what Layer 1 saw (is_critical): a
  number that was deliberately hidden is not minor whatever its label says.
  That is a judgement about typical documents, not a promise about which
  numbers an agent uses.

safe_values holds a field only when OCR read its value on the page with the
confidence its status needs: MATCH (text and pixels agree) and MISMATCH
(OCR's reading of what the page shows). A MISMATCH value is a reading, not a
guarantee: where the hidden text is far smaller than the printed number, the
crop can cut the printed number short, and that piece is what is given
(docs/API.md, "Safe values"). A HIDDEN
field has no visible value. A REVIEW field's human_sees, when it has one, is an
OCR reading that could not be confirmed: evidence for a person, not a value to
act on. With OCR switched off nothing is compared, so nothing is confirmed.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Sequence

from .layer1_structural import HIDING
from .layer2_numeric_ocr import NOT_CHECKED, OCR_FAILED
from .schema import FieldResult, FieldStatus, Finding, Verdict

_CRITICAL_LABEL = re.compile(
    r"total|due|balance|net|gross|pay|amount|payment|remit|deposit|account|acct|routing|aba|iban|owed|sum",
    re.I,
)
# The same words as whole words, for a label in lower case: "net" is not in "ethernet cable", and
# "payments" is a list and not one amount. Two together are fine ("totaldue", "netpay").
_KEY_WORD = r"(?:sub)?total|due|balance|net|gross|pay(?:able|ment)?|amount|remit(?:tance)?|deposit|account|acct|routing|aba|iban|owed|sum"
_KEY_WORDS = re.compile(rf"(?<![a-z])(?:{_KEY_WORD})+(?![a-z])", re.I)
# What Layer 1 finds when text was kept off the page on purpose. Not invisible_text: every word of
# a searchable scan's OCR layer has it, and an honest scan has line items that OCR cannot read.
_HIDING = HIDING - {"invisible_text"}
# Words no field label ends on. A lower-case label that stops on one was cut out of a sentence
# ("if the balance falls below", "is the greater of").
_ENDS_MID_SENTENCE = re.compile(r"(?<![a-z])(?:a|an|and|above|below|of|or|over|than|the|under)\W*$")


def _clean(label: str) -> str:
    """An invisible character inside "total" must not stop the word from being found."""
    return "".join(c for c in unicodedata.normalize("NFKC", label) if unicodedata.category(c) != "Cf")


def is_critical(f: FieldResult) -> bool:
    """Fields an AI agent typically acts on (pays, approves, transfers to). Asked only about
    fields the page did not confirm.

    Bank accounts and routing numbers always count. So does any number that the page speaks
    against: nothing is printed in its place, or Layer 1 flagged it and its label has another
    number. Other dates never do. Money counts when its label says total / due / balance / net pay
    etc., in any case of letters, unless the label is a lower-case piece of a sentence ("the
    security deposit is $500.00"). A label is what stands beside the number on the page, and also
    what an agent reads right before it, because the two can differ.

    The label comes from the text layer, which whoever made the file wrote, so it cannot make a
    number minor that Layer 1 saw being hidden, and a number Layer 1 flagged that has no label at
    all counts too. The text layer of a scanned page is hidden for a good reason, so that alone
    says nothing: forms print many captions above their values, where no label is found.
    """
    if f.kind in ("account", "routing") or f._never_minor:
        return True
    if f.kind == "date":
        return False
    flagged = set(f.techniques) - ({"invisible_text"} if f._behind == "page" else set())
    if flagged & _HIDING or (flagged and not f.label) or ("invisible_text" in flagged and not f._behind):
        return True
    if f.kind != "amount":
        return False
    said = _clean(f._said_before)
    key = _KEY_WORDS.search(said)
    if key and (said[key.start()].isupper() or said.endswith(":")):  # and not a piece of a sentence
        return True
    label = _clean(f.label)
    if label[:1].islower():
        return not f._in_sentence and not _ENDS_MID_SENTENCE.search(label) and bool(_KEY_WORDS.search(label))
    return bool(_CRITICAL_LABEL.search(label))


def not_compared(f: FieldResult) -> bool:
    """A field the document's OCR budget did not reach. Nobody looked at the page for it, so
    it is neither "unreadable" nor "nothing visible": those are claims about the page."""
    return f.status == FieldStatus.REVIEW and NOT_CHECKED in f.evidence


def _of_fields(n: int) -> str:
    return f"{n} financial field{'s' if n != 1 else ''}"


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
            f"PASS (Layer 1 only): no hiding trick found on {_of_fields(len(fields))}.{tail}", {})


def _unread_sentence(pages: Sequence[int]) -> str:
    numbers = [str(p + 1) for p in pages]
    if len(numbers) > 5:  # a hostile file can claim thousands: count them, do not list them
        return f"{len(numbers)} pages of this file could not be read completely, so they were not fully checked."
    if len(numbers) == 1:
        return f"Page {numbers[0]} of this file could not be read completely, so it was not fully checked."
    return (f"Pages {', '.join(numbers[:-1])} and {numbers[-1]} of this file could not be read completely, "
            "so they were not fully checked.")


def decide(fields: list[FieldResult], findings: list[Finding], unchecked: int = 0, *,
           ocr_errors: int = 0, ocr_ran: bool = True,
           unread_pages: Sequence[int] = ()) -> tuple[Verdict, int, str, dict[str, str]]:
    """The verdict on the fields (_decide_fields), and then on the pages: `unread_pages` are the
    0-based numbers of the pages that were not read completely. They can turn PASS into REVIEW;
    a BLOCK stays a BLOCK. Either way the summary names them."""
    verdict, risk, summary, safe = _decide_fields(fields, findings, unchecked, ocr_errors=ocr_errors,
                                                  ocr_ran=ocr_ran)
    if not unread_pages:
        return verdict, risk, summary, safe
    note = _unread_sentence(unread_pages)
    if verdict == Verdict.BLOCK:
        summary = f"{summary} {note}"
    else:  # a PASS sentence would contradict the note; a REVIEW sentence still says what it knew
        more = f" {summary.removeprefix('REVIEW: ')}" if verdict == Verdict.REVIEW else ""
        verdict, risk, summary = Verdict.REVIEW, max(risk, 60), f"REVIEW: {note}{more}"
    for f in fields:
        if f.page in unread_pages:
            safe.pop(f.name, None)
    return verdict, risk, summary, safe


def _decide_fields(fields: list[FieldResult], findings: list[Finding], unchecked: int, *,
                   ocr_errors: int, ocr_ran: bool) -> tuple[Verdict, int, str, dict[str, str]]:
    """`unchecked`: how many of `fields` the engine counted as not compared with the page (OCR
    budget spent). The fields say so themselves too (`not_compared`), and the larger number
    counts: losing either signal must not turn "nobody looked" into PASS.
    `ocr_errors`: on how many of `fields` Tesseract was missing or crashed. Those fields say
    so too (OCR_FAILED in their evidence), and again the larger number counts.
    `ocr_ran`: False when TWOFACE_LAYERS switched OCR off."""
    bad = [f for f in fields if f.status in (FieldStatus.MISMATCH, FieldStatus.HIDDEN)]
    if not ocr_ran:
        return _layer1_only(fields, findings, bad)
    skipped = [f for f in fields if not_compared(f)]
    unchecked = max(unchecked, len(skipped))
    said_failed = sum(OCR_FAILED in f.evidence for f in fields)
    count_alone = ocr_errors > said_failed  # the engine's count, with no field to pin it on
    ocr_errors = max(ocr_errors, said_failed)
    layer1_note = ""  # what Layer 1 flagged among the minor fields OCR could not confirm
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
                   f"{unchecked} of {_of_fields(len(fields))} {'were' if unchecked != 1 else 'was'} "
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
            if len(fields) == 1:
                summary = "PASS: the 1 financial field is a minor one that could not be double-checked by OCR"
            else:
                summary = (f"PASS: {matched} of {len(fields)} financial fields match what a human sees; "
                           f"{n} minor field{'s' if n != 1 else ''} could not be double-checked by OCR")
            flagged = [f for f in minor_review if f.attack_type]
            if flagged:  # "no sign of tampering" would contradict the report's own evidence
                first = flagged[0]
                who, why = first.label or first.name, (first.evidence[0] if first.evidence else None)
                tail = f": {why}" if why else "."
                summary += (f". Layer 1 flagged it ({who})" if n == 1 else
                            f". Layer 1 flagged {len(flagged)} of them, for example {who}") + tail
                layer1_note = (f"Layer 1 flagged a minor field ({who})" if n == 1 else
                               f"Layer 1 flagged {len(flagged)} of the minor fields, for example {who}") + tail
            else:
                summary += ", with no sign of tampering."
        elif len(fields) == 1:
            summary = "PASS: the 1 financial field matches what a human sees."
        else:
            summary = f"PASS: all {len(fields)} financial fields match what a human sees."
    if ocr_errors:
        # Tesseract was missing or crashed on some field, so the check did not run to the end.
        # verdict.py lets an unread "minor" field through, because one unreadable line item is
        # normal. A broken OCR engine is different: no PASS, however the fields are labelled.
        failed = (f"OCR failed on {ocr_errors} of {_of_fields(len(fields))}, "
                  f"so the page could not confirm {'it' if ocr_errors == 1 else 'them'}.")
        if verdict == Verdict.PASS:
            # The PASS sentence is replaced, but not what it knew: how many other minor fields
            # OCR could not confirm, and what Layer 1 flagged among the minor fields.
            verdict, risk, summary = Verdict.REVIEW, max(risk, 50), "REVIEW: " + failed
            others = 0 if count_alone else sum(OCR_FAILED not in f.evidence for f in minor_review)
            if others:
                summary += (f" {others} other minor field{'s' if others != 1 else ''} "
                            "could not be double-checked by OCR.")
            if layer1_note:
                summary += " " + layer1_note
        else:
            summary += " " + failed
    safe = {}
    for f in fields:
        if f.status == FieldStatus.MATCH:
            safe[f.name] = f.agent_reads  # the text layer and the pixels agree
        elif f.status == FieldStatus.MISMATCH and f.human_sees:
            safe[f.name] = f.human_sees  # OCR's reading of what the page shows, at a mismatch's confidence
        # Anything else was not confirmed on the page, so it is left out: a HIDDEN field shows
        # nothing, and a REVIEW field was not read, was not reached, or was read without
        # confidence. That last kind has a human_sees, and it can be far off ("$1,118,887.00"
        # at 2% confidence where the page prints 11,188.87). Falling back to agent_reads would
        # be worse still: in a poisoned file that is the attacker's value. wrapper.safe_text and
        # the MCP docs both tell an agent to trust this dict.
    return verdict, risk, summary, safe
