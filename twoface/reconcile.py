"""Decide each field: does what the agent reads equal what a human sees?

Zero tolerance: one wrong digit is a mismatch.  Layer-1 findings are only
evidence; they matter once the rendered value disagrees (or is absent).
"""

from __future__ import annotations

from typing import Callable, Optional

from .fields import Candidate, normalize, pretty_amount, well_formed, extract_value
from .layer1_structural import techniques_for
from .layer2_numeric_ocr import NOT_CHECKED, OCR_FAILED, OCR_OFF, OcrResult
from .schema import FieldResult, FieldStatus, Finding

MIN_CONF_TECHNIQUE = 60.0   # a trick is present, or a vision model agrees: moderate OCR confidence is enough
MIN_CONF_FALLBACK = 85.0    # no trick found: demand a confident read
NO_HELP = "The vision model did not settle this, so the verdict is the one without it."

VisionFn = Callable[[bytes, str], Optional[str]]


def _human_text(c: Candidate, value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    if c.kind == "amount":
        n = normalize("amount", value)
        return pretty_amount(n) if not n.startswith("?") else value
    return value


def _digit_count(s: str) -> int:
    return sum(ch.isdigit() for ch in s)


# Techniques that a legitimate searchable scan also shows (an invisible OCR layer).
SCAN_TECHNIQUES = {"invisible_text"}


def _scan_noise(kind: str, agent_norm: str, ocr_norm: str) -> bool:
    """Is the difference small enough to be OCR noise on a blurry scan?

    Only tiny differences qualify: an amount off by less than $1.00 with the same
    number of digits, or one swapped digit (same length) in an account / date.
    A changed magnitude ($4,200 -> $42,000) or a changed leading digit is never
    noise: those are exactly the attacks TwoFace exists to stop.
    """
    if len(agent_norm) != len(ocr_norm) or agent_norm == ocr_norm:
        return False
    if kind == "amount":
        try:
            from decimal import Decimal
            return abs(Decimal(agent_norm) - Decimal(ocr_norm)) < Decimal("1.00")
        except Exception:
            return False
    return sum(x != y for x, y in zip(agent_norm, ocr_norm)) == 1


def reconcile_field(
    c: Candidate,
    page: int,
    fid: str,
    findings: list[Finding],
    ocr: Optional[OcrResult],
    vision: Optional[VisionFn] = None,
    over_image: bool = False,
    on_scan: bool = False,
) -> FieldResult:
    """`over_image`: the number lies on a picture. `on_scan`: on a picture of the whole page."""
    hits = techniques_for(findings, c.token.bbox)
    techniques: list[str] = []
    for h in hits:
        if h.attack_type not in techniques:
            techniques.append(h.attack_type)
    evidence = list(dict.fromkeys(h.detail for h in hits))
    base = dict(id=fid, page=page, bbox=tuple(float(v) for v in c.token.bbox), kind=c.kind, label=c.label,
                name=c.name, agent_reads=c.token.agent_text, techniques=techniques)
    primary = techniques[0] if techniques else None

    def result(status, human, attack, by, conf=None, extra=()):
        f = FieldResult(**base, human_sees=human, status=status, attack_type=attack,
                        evidence=evidence + list(extra), ocr_confidence=conf, decided_by=by)
        f._behind = "page" if on_scan else "picture" if over_image else ""
        f._in_sentence, f._said_before = c.in_sentence, c.said_before
        # Agents read a number where nothing at all is printed. Layer 1 need not know the trick.
        f._never_minor = status == FieldStatus.REVIEW and ocr is not None and ocr.blank
        return f

    # Layer 2 switched off: any technique means we cannot vouch for the number. Nobody looked
    # at the page, so no field has a human_sees, and every field says why.
    if ocr is None:
        if primary:
            return result(FieldStatus.HIDDEN, None, primary, "layer1", None, [OCR_OFF])
        return result(FieldStatus.MATCH, None, None, "layer1", None, [OCR_OFF])

    # The document's OCR budget ran out before this field was read to the end. Whatever
    # Layer 1 saw, nothing was compared, so a human has to look.
    if ocr.skipped:
        return result(FieldStatus.REVIEW, None, primary, "layer2", None, [NOT_CHECKED])

    conf = round(ocr.conf, 1) if ocr.value else None
    human = _human_text(c, ocr.value)
    seen = f"Rendered pixels read {human} (OCR {ocr.conf:.0f}%)." if human else None
    if ocr.source == "label" and seen:
        seen = f"Value next to the label '{c.label}' reads {human} (OCR {ocr.conf:.0f}%)."

    # Tesseract failed on this field: on the first look, or part-way through the second look,
    # which is the one that clears an honest number of a first misreading. The comparison was
    # not finished, so this is neither a mismatch nor "nothing visible", and no vision model is
    # asked to settle it. What was read before the failure stays, as an unconfirmed reading.
    if ocr.error:
        return result(FieldStatus.REVIEW, human, primary, "layer2", conf, ([seen] if seen else []) + [OCR_FAILED])
    agent_norm = c.agent_norm
    ocr_norm = normalize(c.kind, ocr.value, c.masked) if ocr.value else None

    if ocr_norm is not None and ocr_norm == agent_norm:
        extra = [seen] if seen else []
        if ocr.source == "reread":
            extra.append("Confirmed on a second, sharper reading of the pixels.")
        return result(FieldStatus.MATCH, c.token.agent_text, None, "layer2", conf, extra)

    def scan_noise(seen_norm: str) -> bool:
        return over_image and set(techniques) <= SCAN_TECHNIQUES and _scan_noise(c.kind, agent_norm, seen_norm)

    # --- they differ, or nothing is visible ---
    if primary:
        if ocr_norm is None:
            if ocr.ink:
                f = result(FieldStatus.REVIEW, None, primary, "layer2", None,
                           ["Something is printed here but OCR could not read it."])
                # Another number stands beside the label. While this one cannot be read, that proves
                # no lie, but it is a disagreement: an unimportant label must not wave it through.
                other = normalize(c.kind, ocr.beside, c.masked) if ocr.beside else None
                if other is not None and ocr.beside_conf >= MIN_CONF_TECHNIQUE and not scan_noise(other):
                    f._never_minor = True
                return f
            return result(FieldStatus.HIDDEN, None, primary, "layer1", None,
                          ["Nothing visible on the page shows this value."])
        if ocr.conf < MIN_CONF_TECHNIQUE:
            return result(FieldStatus.REVIEW, human, primary, "layer2", conf, [seen] + ["OCR confidence is low."])
        if scan_noise(ocr_norm):
            # Searchable scans legitimately hide an OCR text layer over the page
            # image, and two OCR engines often disagree on one blurry character.
            # Ask a human instead of accusing the document.
            return result(FieldStatus.REVIEW, human, primary, "layer2", conf,
                          [seen, "Scanned page: its hidden OCR layer and the pixels differ only slightly "
                                 "(cents, or one digit of an account/date), which is often OCR noise; a human should check."])
        return result(FieldStatus.MISMATCH, human, primary, "layer1", conf, [seen])

    if ocr_norm is None:
        return result(FieldStatus.REVIEW, None, None, "layer2", None, ["No visible value could be read for this field."])

    # No structural trick: the font itself may lie (cmap / ToUnicode remap).
    note: list[str] = []
    if vision is not None and ocr.png:
        v = vision(ocr.png, c.kind)
        v_norm = normalize(c.kind, extract_value(c.kind, v) or v, c.masked) if v else None
        if v_norm == agent_norm:
            return result(FieldStatus.MATCH, c.token.agent_text, None, "layer3", conf,
                          ["Vision model agrees with the text layer; OCR was likely wrong."])
        if v_norm == ocr_norm:
            # Two readers of the same crop. If OCR was guessing, a blurry crop can mislead both,
            # so this is no more certain than OCR's reading: same floor as with a trick found.
            if ocr.conf < MIN_CONF_TECHNIQUE:
                return result(FieldStatus.REVIEW, human, None, "layer3", conf,
                              [seen, "A vision model reads the same value as OCR, but OCR confidence is low."])
            return result(FieldStatus.MISMATCH, human, "encoding_mismatch", "layer3", conf,
                          [seen, "A vision model reads the same value as OCR."])
        # Unreachable, a refusal, or a third value: none of these says the pixels are fine, so
        # none may soften what Layers 1 and 2 would decide. Carry on as without Layer 3.
        note = [NO_HELP]

    # Agreement: a re-read (other DPI / binarized / wider crop) must see the SAME
    # human value. Font remaps are crisp and read identically every time; OCR
    # noise on honest documents wobbles between readings.
    stable = any(normalize(c.kind, v, c.masked) == ocr_norm for v in ocr.alt_values)
    if (stable and ocr.conf >= MIN_CONF_FALLBACK and well_formed(c.kind, c.token.agent_text)
            and well_formed(c.kind, ocr.value) and _digit_count(agent_norm) == _digit_count(ocr_norm)):
        return result(FieldStatus.MISMATCH, human, "encoding_mismatch", "fallback", conf,
                      [seen, "Same number of digits but different digits: the font likely draws one digit as another."]
                      + note)
    return result(FieldStatus.REVIEW, human, None, "layer2", conf,
                  [seen, "Disagreement not confirmed; please review."] + note)
