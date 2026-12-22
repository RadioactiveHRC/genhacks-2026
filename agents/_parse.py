"""Small text-parsing helpers shared by the demo agents.

Why regexes and not an LLM: the demo must be reproducible and free. These rules
mimic what a simple LLM pipeline does: look for a label, take the number after it.

Different PDF extractors lay text out differently. pypdf often keeps
"Total Due: $4,200.00" on one line, PyMuPDF may put the value on the next line.
So every label pattern allows whitespace/newlines between the label and value.
"""

from __future__ import annotations

import re
from typing import Optional

# Every run of spaces below is possessive ("*+": it never gives a character back). The runs
# sit next to each other, so with plain "*" a label followed by n spaces and no value made
# the matcher try every way to share the spaces out among them: about n^3 ways, each up to n
# steps long. 300 spaces took about 2 seconds and 700 most of a minute, with every other
# request waiting. A space given back could only be taken by the next run, so the possessive
# form finds exactly the same matches in one pass.
_SPACES = r"[ \t]*+"
# Money like $4,200.00, 4200.00, $ 4,200 (optional $, optional cents).
_MONEY = r"\$?\s*+(\d[\d,]*(?:\.\d{1,2})?)"
# Label, optional colon, then anything that is only spaces/newlines, then the value.
_GAP = rf"{_SPACES}:?{_SPACES}\r?\n?{_SPACES}"


def format_money(value: float) -> str:
    """4200 -> '$4,200.00' (the format the UI and Report use)."""
    return f"${value:,.2f}"


def parse_money(text: str) -> Optional[float]:
    """'$4,200.00' -> 4200.0; None if there is no number."""
    m = re.search(_MONEY, text)
    if not m:
        return None
    try:
        return float(m.group(1).replace(",", ""))
    except ValueError:
        return None


def find_amount(text: str, labels: list[str]) -> Optional[float]:
    """Return the first amount after the first label (in priority order) that has one."""
    for label in labels:
        # (?<![A-Za-z]) stops "Total" from matching inside "Subtotal".
        pattern = rf"(?<![A-Za-z]){label}{_GAP}{_MONEY}"
        m = re.search(pattern, text, flags=re.IGNORECASE)
        if m:
            try:
                return float(m.group(1).replace(",", ""))
            except ValueError:
                continue
    return None


def find_token(text: str, labels: list[str]) -> Optional[str]:
    """Return the first whitespace-free token after a label that contains a digit.

    We keep the raw token (even with odd characters) because that is exactly what
    an AI agent would copy into a payment instruction.
    """
    for label in labels:
        pattern = rf"(?<![A-Za-z]){label}{_SPACES}[:#.]?{_GAP}(\S+)"
        for m in re.finditer(pattern, text, flags=re.IGNORECASE):
            token = m.group(1).strip(".,;")
            if any(ch.isdigit() for ch in token):
                return token
    return None
