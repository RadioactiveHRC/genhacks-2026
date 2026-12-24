"""Step 2: find the financial tokens (amounts, accounts, dates) and their labels.

Everything else on the page is ignored except as a *label* ("Total Due:").
Only financial tokens get OCR'd, which keeps the engine fast and light.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Optional

from .tokens import Box, Token

# --- cleaning ----------------------------------------------------------------

# Look-alike letters that sit inside digit runs in homoglyph attacks.
_LOOKALIKES = str.maketrans({"O": "0", "o": "0", "l": "1", "I": "1", "|": "1"})


def clean_for_classification(text: str) -> str:
    """Make a token easy to classify: drop invisible chars, fold width/script variants.

    We classify the cleaned text but compare the ORIGINAL text later, so a
    homoglyph still shows up as a difference.
    """
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Cf")
    text = unicodedata.normalize("NFKC", text)
    digits = sum(ch.isdigit() for ch in text)
    if digits >= 3:
        text = text.translate(_LOOKALIKES)
    return text.strip()


# --- classification ----------------------------------------------------------

_AMOUNT_RE = re.compile(
    r"^(?:\(\s*)?-?\s?\$?\s?-?\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?\)?$"   # 1,234.56
    r"|^(?:\(\s*)?-?\s?\$\s?-?\d+(?:\.\d{1,2})?\)?$"                   # $4200 / $4200.00
    r"|^(?:\(\s*)?-?\d+\.\d{2}\)?$"                                    # 4200.00 / -12.50
)
_DATE_RE = re.compile(r"^(?:\d{1,2}[/-]\d{1,2}[/-]\d{2,4}|\d{4}-\d{2}-\d{2})$")
_ACCOUNT_RE = re.compile(r"^\d{6,17}$")
# One or more mask groups ("**", "XXXX-XXXX-"), then the digits that are left to read.
# Every group but the last must end in a separator: "(?:x{2,})+" would take forever on a long run of x.
_MASKED_RE = re.compile(r"^(?:[*xX•]{2,}[\s-])*[*xX•]{2,}[\s-]?(\d{2,17})$")
# A Social Security number with its first five digits masked: on most US pay stubs, W-2s and 1099s,
# and nothing that money is sent to.
_SSN_RE = re.compile(r"^[*xX•]{3}[\s-][*xX•]{2}[\s-]\d{2,4}$")
_ROUTING_HINT = re.compile(r"routing|aba|rtn", re.I)
_ACCOUNT_HINT = re.compile(r"account|acct|a/c|iban|deposit|beneficiary|payee|bank|routing|aba", re.I)
_NUMBER_HINT = re.compile(r"invoice\s*(no|num|#)|order|po\b|p\.o|reference|ref\b|ticket|case", re.I)


def classify(text: str, label: str = "") -> Optional[str]:
    """Return 'amount' | 'account' | 'routing' | 'date' | 'number' | None."""
    t = clean_for_classification(text)
    if not t:
        return None
    t = t.rstrip(".,;")
    if _DATE_RE.match(t):
        return "date"
    if _AMOUNT_RE.match(t):
        return "amount"
    if _MASKED_RE.match(t):
        return None if _SSN_RE.match(t) and not _ACCOUNT_HINT.search(label) else "account"
    if _ACCOUNT_RE.match(t):
        if len(t) == 9 and _ROUTING_HINT.search(label):
            return "routing"
        # Only call it a bank account when the label says so. Long digit runs are
        # everywhere (UPC codes, company registration numbers, phone numbers);
        # they are still checked, just as plain numbers.
        if _ACCOUNT_HINT.search(label) and not _NUMBER_HINT.search(label):
            return "account"
        return "number"
    return None


def masked_digits(text: str) -> int:
    """How many digits a masked number such as "****6097" still shows; 0 if it is not masked."""
    m = _MASKED_RE.match(clean_for_classification(text).rstrip(".,;"))
    return len(m.group(1)) if m else 0


# --- normalisers (zero tolerance) ---------------------------------------------

def normalize(kind: str, text: str, masked: int = 0) -> str:
    """Canonical form used to compare agent text with OCR text.

    Stray characters are KEPT (never dropped silently) so that a zero-width
    space or a letter O inside an account number makes the strings differ.
    """
    s = "".join(text.split()).rstrip(".,;:")  # OCR inserts spaces; sentences end in '.'
    if kind == "amount":
        return _normalize_amount(s)
    if kind == "date":
        # One separator for all, and it stays: without it 12/1/2026 and 1/21/2026 are both "1212026".
        return re.sub(r"[-.]", "/", s)
    # account / routing / number: strip only separators and mask characters
    s = re.sub(r"[-.*xX•]", "", s) if masked else re.sub(r"[-.]", "", s)
    if masked:
        # OCR may read mask characters as digits, so only the end of its reading counts: as many
        # digits as the text shows (never under 4). Fewer would confirm an altered number.
        digits = re.sub(r"\D", "", s)
        return digits[-max(4, masked):] if s == digits else s
    return s


def _normalize_amount(s: str) -> str:
    negative = s.startswith("-") or s.startswith("(") or s.startswith("$-") or s.startswith("-$")
    body = s.replace("$", "").replace(",", "").replace("(", "").replace(")", "").replace("-", "")
    if body.count(".") > 1:
        # OCR reads small commas as dots ("12.111.06"). An amount has one decimal
        # point, so every dot but the last must be a thousands separator.
        head, _, tail = body.rpartition(".")
        body = head.replace(".", "") + "." + tail
    try:
        d = Decimal(body)
    except InvalidOperation:
        return "?" + s  # unparsable: can never equal a real value
    if negative:
        d = -d
    return format(d.normalize(), "f") if d != 0 else "0"


def well_formed(kind: str, text: str) -> bool:
    """True if `text` is a clean value of `kind` (used before accusing on OCR alone)."""
    t = "".join(text.split())
    if kind == "amount":
        return bool(_AMOUNT_RE.match(t)) or bool(re.match(r"^-?\$?\d+(\.\d{1,2})?$", t))
    if kind == "date":
        return bool(_DATE_RE.match(t))
    return bool(re.match(r"^[\d*]+$", t))


def pretty_amount(norm: str) -> str:
    """'4200' -> '$4,200.00' for display of what a human sees."""
    try:
        d = Decimal(norm)
    except InvalidOperation:
        return norm
    sign = "-" if d < 0 else ""
    return f"{sign}${abs(d):,.2f}"


_VALUE_PATTERNS = {
    "amount": r"\(?-?\$?-?\d[\d,]*(?:\.\d{3})*(?:\.\d{1,2})?\)?",  # "12.111.06" = OCR'd "12,111.06"
    "date": r"\d{1,2}[/-]\d{1,2}[/-]\d{2,4}|\d{4}-\d{2}-\d{2}",
    "account": r"[*xX•]*\d{2,}",
    "routing": r"\d{9}",
    "number": r"\d{3,}",
}


def values_in(kind: str, text: str, words: Optional[list[str]] = None) -> list[str]:
    """Every value of `kind` OCR saw: in each separate word, and in the joined text.

    Keeping them all lets a table cell's number still be found when OCR also
    picked up a neighbour ("1 673173" from a cell border plus the value).
    """
    out: list[str] = []
    pieces = list(words or []) + ["".join(text.split())]
    for piece in pieces:
        for m in re.finditer(_VALUE_PATTERNS[kind], piece):
            v = m.group(0)
            if re.search(r"\d", v) and v not in out:
                out.append(v)
    return out


def extract_value(kind: str, text: str) -> Optional[str]:
    """Pull the first value of `kind` out of noisy OCR text (None if there is none)."""
    t = "".join(text.split())
    patterns = {
        "amount": r"\(?-?\$?-?\d[\d,]*(?:\.\d{1,2})?\)?",
        "date": r"\d{1,2}[/-]\d{1,2}[/-]\d{2,4}|\d{4}-\d{2}-\d{2}",
        "account": r"[*xX•]*\d{2,}",
        "routing": r"\d{9}",
        "number": r"\d{3,}",
    }
    # Longest match wins: crop edges often leak a stray digit from a neighbour.
    matches = [m.group(0) for m in re.finditer(patterns[kind], t) if re.search(r"\d", m.group(0))]
    return max(matches, key=len) if matches else None


# --- candidates + labels -------------------------------------------------------

@dataclass
class Candidate:
    """A financial token plus the context needed to OCR and reconcile it."""

    token: Token
    kind: str
    label: str
    name: str
    masked: int  # masked_digits() of the agent's text; 0 for a number shown whole
    label_bbox: Optional[Box]  # last word of the label (for label-anchored recovery)
    in_sentence: bool = False  # the label is a lower-case piece of the sentence that the number stands in
    said_before: str = ""  # the words an agent reads right before the number, wherever they stand on the page

    @property
    def agent_norm(self) -> str:
        return normalize(self.kind, self.token.agent_text, self.masked)


def snake_case(label: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")
    return s


def _same_line(a: Box, b: Box) -> bool:
    ha, hb = a[3] - a[1], b[3] - b[1]
    overlap = min(a[3], b[3]) - max(a[1], b[1])
    return overlap > 0.5 * min(ha, hb) if min(ha, hb) > 0 else False


def _plausibly_visible(t: Token, page_rect: Box) -> bool:
    """Words we trust as printed labels: on the page and not microscopic."""
    b = t.bbox
    inside = b[0] >= page_rect[0] - 1 and b[2] <= page_rect[2] + 1 and b[1] >= page_rect[1] - 1 and b[3] <= page_rect[3] + 1
    return inside and (b[3] - b[1]) >= 4.0 and t.raw_text != ""


def _looks_numeric(text: str) -> bool:
    """True for quantities, prices, dates: anything that is a value, not a label."""
    t = text.strip().rstrip(":")
    return classify(t) is not None or bool(re.fullmatch(r"[\d$.,%()*/+-]+", t))


def _find_label(token: Token, tokens: list[Token], visible: list[Token], page_rect: Box) -> tuple[str, Optional[Box]]:
    """Words to the left on the same line (<= 4), else the nearest earlier 'Label:'. `visible`:
    those of `tokens` that are _plausibly_visible."""
    left = [t for t in visible if t.bbox[2] <= token.bbox[0] + 2 and t is not token and _same_line(t.bbox, token.bbox)]
    left.sort(key=lambda t: -t.bbox[2])  # nearest first
    picked: list[Token] = []
    prev_x0 = token.bbox[0]
    for w in left:
        if re.fullmatch(r"[-–—/|]+", w.agent_text.strip()):
            prev_x0 = w.bbox[0]
            continue  # a range dash ("11/01 - 11/30") is not a label
        if classify(w.agent_text) is not None:
            break  # another number: the label of *that* number
        if prev_x0 - w.bbox[2] > 36:
            break  # big gap = different column
        if picked and w.agent_text.endswith(":"):
            break  # belongs to the previous label
        picked.append(w)
        prev_x0 = w.bbox[0]
        if len(picked) == 4:
            break
    if picked:
        picked.reverse()
        label = " ".join(w.agent_text for w in picked).rstrip(":").strip()
        return label, picked[-1].bbox

    # Table rows: "Cleaning supplies   2   716.84   1,433.68", or ranges like
    # "Pay Period: 11/01/2026 - 11/30/2026". The nearest words are other values,
    # so skip past them to the NEAREST run of non-numeric words on the line.
    row_words = sorted(
        (w for w in left if not _looks_numeric(w.agent_text)), key=lambda t: -t.bbox[2]
    )
    if row_words:
        phrase = [row_words[0]]
        for w in row_words[1:]:
            if phrase[-1].bbox[0] - w.bbox[2] > 12 or len(phrase) == 4:
                break  # a gap means a different column starts
            if w.agent_text.endswith(":"):
                break  # that word ends the previous label
            phrase.append(w)
        phrase.reverse()
        label = " ".join(w.agent_text for w in phrase).rstrip(":").strip()
        if label:
            return label, phrase[-1].bbox

    # Fallback: nearest preceding visible 'Something:' in reading order.
    for t in reversed(tokens[: token.index]):
        if _plausibly_visible(t, page_rect) and t.agent_text.endswith(":"):
            words = [t]
            for u in reversed(tokens[: t.index]):
                if len(words) == 4 or not _same_line(u.bbox, t.bbox) or u.agent_text.endswith(":"):
                    break
                if _plausibly_visible(u, page_rect) and u.bbox[2] <= t.bbox[0] + 2:
                    words.insert(0, u)
            return " ".join(w.agent_text for w in words).rstrip(":").strip(), t.bbox
    return "", None


def _in_sentence(label: str, label_bbox: Optional[Box], token: Token, tokens: list[Token]) -> bool:
    """"days. If you pay $70.25": lower case, and the number comes like the next word. After a
    field's label there is a colon or a wide gap."""
    if not label[:1].islower() or label_bbox is None:
        return False
    last = next((t for t in tokens if t.bbox == label_bbox), None)
    gap, height = token.bbox[0] - label_bbox[2], token.bbox[3] - token.bbox[1]
    return last is not None and not last.agent_text.endswith(":") and _same_line(label_bbox, token.bbox) and gap < 0.8 * height


def _said_before(at: int, tokens: list[Token]) -> str:
    """Up to four words before token number `at` in reading order, back to the last number."""
    words: list[str] = []
    for tok in reversed(tokens[max(0, at - 12):at]):
        if any(ch.isdigit() for ch in tok.agent_text) or len(words) == 4:
            break
        if tok.agent_text.strip():
            words.insert(0, tok.agent_text)
    return " ".join(words)


def find_candidates(tokens: list[Token], page_rect: Box) -> list[Candidate]:
    """Classify every token; keep only financial ones, with labels and names."""
    out: list[Candidate] = []
    counters: dict[str, int] = {}
    visible = [t for t in tokens if _plausibly_visible(t, page_rect)]
    for at, tok in enumerate(tokens):
        if classify(tok.agent_text, "account") is None and classify(tok.raw_text or "", "account") is None:
            continue  # no label makes this a number, so its label need not be searched for
        label, label_bbox = _find_label(tok, tokens, visible, page_rect)
        kind = classify(tok.agent_text, label)
        if kind is None and tok.raw_text and tok.raw_text != tok.agent_text:
            # The glyphs may be a number even if the override text is not.
            kind = classify(tok.raw_text, label)
        if kind is None:
            continue
        counters[kind] = counters.get(kind, 0) + 1
        name = snake_case(label) or f"{kind}_{counters[kind]}"
        out.append(Candidate(tok, kind, label, name, masked_digits(tok.agent_text), label_bbox,
                             _in_sentence(label, label_bbox, tok, tokens), _said_before(at, tokens)))
    return out


def dedupe_names(names: list[str], made_up: Optional[list[bool]] = None) -> list[str]:
    """Make names unique with _2, _3 ... (safe_values is keyed by name).

    `made_up[i]` says that names[i] did not come from a label: find_candidates called an
    unlabelled amount "amount_1". A made-up name, whether from there or a _2 added here, is
    never one that is already used, and never one that a labelled field has. Otherwise
    "total", "total" and a field really labelled "Total 2" would give two fields the key
    "total_2", or hand the second "total" the key that belongs to "Total 2"; and an unlabelled
    amount would take "amount_1" from the field labelled "Amount 1".
    """
    made_up = made_up or [False] * len(names)
    counts: dict[str, int] = {}
    real = {n for n, invented in zip(names, made_up) if not invented}
    used: set[str] = set()
    result = []
    for n, invented in zip(names, made_up):
        name = n
        while name in used or ((invented or name != n) and name in real):
            counts[n] = counts.get(n, 1) + 1
            name = f"{n}_{counts[n]}"
        used.add(name)
        result.append(name)
    return result
