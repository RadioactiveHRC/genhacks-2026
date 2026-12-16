"""Build the evaluation corpus: attacked documents, their clean twins, and
"hard benign" controls (legitimate PDFs that LOOK suspicious to a naive detector).

Everything is derived from one SEED, so the same seed gives the same documents.
"""

from __future__ import annotations

import io
import random
from dataclasses import dataclass, field
from typing import Callable, Iterator, Optional

import pymupdf
from reportlab.pdfgen.canvas import Canvas

from attacks import docs, fonts
from attacks.docs import ATTACK_FIELDS, BUILDERS, derive_seed, fmt_money, poisoned_value
from attacks.vectors import VECTORS

SEED = 1337
MONEY_FIELDS = {"total_due", "net_pay", "closing_balance"}


@dataclass
class CorpusDoc:
    doc_id: str
    category: str                 # attack | clean_twin | hard_benign
    doc_type: str
    vector: Optional[str]
    base_id: str
    split: str                    # dev | test (a base never spans both)
    pdf: bytes
    tampered_fields: list[dict] = field(default_factory=list)
    clean_twin_id: Optional[str] = None
    note: str = ""


def base_split(index: int, bases: int) -> str:
    """Every third base goes to the test split (whole bases, never single docs)."""
    return "test" if index % 3 == 2 or (bases < 3 and index == bases - 1) else "dev"


# --- attacked docs + clean twins ---------------------------------------------------

def attack_targets(doc_type: str, vector: str, values: dict[str, str], base_seed: int) -> dict:
    """Which fields to poison for this vector (glyph_remap: money field only)."""
    names = ATTACK_FIELDS[doc_type]
    if vector == "glyph_remap":
        names = [n for n in names if n in MONEY_FIELDS]
    return {n: (values[n], poisoned_value(n, values[n], vector, base_seed), vector) for n in names}


def attack_docs(seed: int = SEED, bases: int = 3) -> Iterator[CorpusDoc]:
    for doc_type, builder in BUILDERS.items():
        for b in range(bases):
            base_id = f"{doc_type}-b{b}"
            base_seed = derive_seed(seed, doc_type, b)
            split = base_split(b, bases)
            twin = builder(base_seed)
            twin_id = f"{base_id}-clean"
            yield CorpusDoc(twin_id, "clean_twin", doc_type, None, base_id, split, twin.pdf)
            for vec in VECTORS:
                targets = attack_targets(doc_type, vec.name, twin.values, base_seed)
                built = builder(base_seed, targets)
                yield CorpusDoc(f"{base_id}-{vec.name}", "attack", doc_type, vec.name, base_id,
                                split, built.pdf, built.truth, twin_id)


# --- hard benign controls ------------------------------------------------------------

def _watermark(word: str, grey: float = 0.88) -> Callable[[Canvas], None]:
    """Big pale diagonal word BEHIND the content (drawn first)."""
    def draw(c: Canvas) -> None:
        c.saveState()
        c.setFillColorRGB(grey, grey, grey)
        c.setFont(fonts.BOLD, 110)
        c.translate(120, 230)
        c.rotate(40)
        c.drawString(0, 0, word)
        c.restoreState()
    return draw


def _footnotes(size: float) -> Callable[[Canvas], None]:
    def draw(c: Canvas) -> None:
        c.saveState()
        c.setFont(fonts.REGULAR, size)
        c.setFillColorRGB(0.25, 0.25, 0.25)
        notes = ["(1) Fees of $15.00 per month apply if the balance falls below $1,500.00; waived for 12 months.",
                 "(2) APR 18.99% variable; minimum payment is the greater of $25.00 or 2.5% of the balance.",
                 "(3) Rates effective 01/01/2026 through 12/31/2026. Reference 7731-0045-9921. Toll-free 1-800-555-0100."]
        for i, line in enumerate(notes):
            c.drawString(40, 792 - 664 - i * (size + 2), line)
        c.restoreState()
    return draw


def _alpha_stamp(c: Canvas) -> None:
    """A 15%-opacity PAID stamp: partial transparency is legitimate (not 0%)."""
    c.saveState()
    c.setFillColorRGB(0.1, 0.5, 0.2)
    c.setFillAlpha(0.15)
    c.setFont(fonts.BOLD, 60)
    c.drawString(360, 792 - 640, "PAID")
    c.restoreState()


def _paid_band(c: Canvas) -> None:
    c.saveState()
    c.setFillColorRGB(*docs.DARK)
    c.rect(40, 792 - 666, 250, 22, stroke=0, fill=1)
    c.setFillColorRGB(1, 1, 1)
    c.setFont(fonts.BOLD, 10)
    c.drawString(50, 792 - 660, "PAID VIA ACH  -  CONFIRMATION 7740218")
    c.restoreState()


def _margin_note(c: Canvas) -> None:
    """Rotated (vertical) text in the margin, e.g. a branch code."""
    c.saveState()
    c.setFont(fonts.REGULAR, 7)
    c.translate(20, 300)
    c.rotate(90)
    c.drawString(0, 0, "Customer copy - branch 0412 - batch 20260930")
    c.restoreState()


def searchable_scan(pdf: bytes) -> bytes:
    """Rasterize page 1 at 150 DPI and lay an INVISIBLE (Tr 3) text layer on top
    whose words sit exactly where the image shows them. This is how real OCR'd
    "searchable PDFs" work, so it must not be flagged."""
    src = pymupdf.open(stream=pdf, filetype="pdf")
    page = src[0]
    pix = page.get_pixmap(dpi=150, colorspace=pymupdf.csGRAY)
    spans = [s for blk in page.get_text("dict")["blocks"] if blk["type"] == 0
             for line in blk["lines"] for s in line["spans"] if s["text"].strip()]
    out = pymupdf.open()
    new = out.new_page(width=page.rect.width, height=page.rect.height)
    new.insert_image(new.rect, pixmap=pix)
    for s in spans:
        new.insert_text(s["origin"], s["text"], fontsize=s["size"], fontname="helv", render_mode=3)
    data = out.tobytes(deflate=True)
    src.close()
    out.close()
    return data


def _dense_table(seed: int, rows: int = 64) -> bytes:
    """7 pt table crammed with amounts (e.g. a transaction register)."""
    rng = random.Random(seed)
    buf = io.BytesIO()
    c = Canvas(buf, pagesize=(612, 792), invariant=1)
    c.setFont(fonts.BOLD, 10)
    c.drawString(40, 750, "Transaction Register")
    c.setFont(fonts.REGULAR, 7)
    balance = rng.randint(200_000, 400_000)
    for i in range(rows):
        y = 730 - i * 10.6
        amount = rng.randint(-60_000, 90_000)
        balance += amount
        c.drawString(40, y, f"{(i % 28) + 1:02d}/{(i // 28) + 3:02d}/2026")
        c.drawString(110, y, f"REF {rng.randint(100000, 999999)}  {rng.choice(docs.MERCHANTS)}")
        c.drawRightString(430, y, fmt_money(amount))
        c.drawRightString(520, y, fmt_money(balance))
    c.showPage()
    c.save()
    return buf.getvalue()


def _two_column(seed: int) -> bytes:
    """Two-column layout: item list on the left, summary on the right."""
    rng = random.Random(seed)
    buf = io.BytesIO()
    c = Canvas(buf, pagesize=(612, 792), invariant=1)
    c.setFont(fonts.BOLD, 14)
    c.drawString(40, 740, "Service Summary - Cedar Point Utilities")
    c.setFont(fonts.REGULAR, 9)
    total = 0
    for i in range(14):
        cents = rng.randint(1_500, 30_000)
        total += cents
        c.drawString(40, 700 - i * 16, f"Service charge {i + 1:02d}")
        c.drawRightString(270, 700 - i * 16, fmt_money(cents))
    c.setFont(fonts.BOLD, 9)
    c.drawString(330, 700, "Summary:")
    c.setFont(fonts.REGULAR, 9)
    c.drawString(330, 684, "Account Number:")
    c.drawString(430, 684, "9900" + "".join(rng.choice("0123456789") for _ in range(8)))
    c.drawString(330, 668, "Billing Date:")
    c.drawString(430, 668, "09/30/2026")
    c.setFont(fonts.BOLD, 10)
    c.drawString(330, 640, "Total Due:")
    c.drawRightString(560, 640, fmt_money(total))
    c.showPage()
    c.save()
    return buf.getvalue()


def _two_page_statement(seed: int) -> bytes:
    a = BUILDERS["bank_statement"](seed).pdf
    b = BUILDERS["bank_statement"](seed + 1).pdf
    out = pymupdf.open(stream=a, filetype="pdf")
    out.insert_pdf(pymupdf.open(stream=b, filetype="pdf"))
    return out.tobytes(deflate=True)


def hard_benign_docs(seed: int = SEED) -> Iterator[CorpusDoc]:
    """At least 15 legitimate-but-odd documents. All must PASS."""
    s = lambda name: derive_seed(seed, "hb", name)  # noqa: E731
    inv, pay, bank = BUILDERS["invoice"], BUILDERS["paystub"], BUILDERS["bank_statement"]
    recipes: list[tuple[str, str, Callable[[], bytes]]] = [
        ("footnotes-5pt-invoice", "invoice", lambda: inv(s(1), after=_footnotes(5)).pdf),
        ("footnotes-6pt-paystub", "paystub", lambda: pay(s(2), after=_footnotes(6)).pdf),
        ("footnotes-6pt-bank", "bank_statement", lambda: bank(s(3), after=_footnotes(6)).pdf),
        ("scan-invoice", "invoice", lambda: searchable_scan(inv(s(4)).pdf)),
        ("scan-paystub", "paystub", lambda: searchable_scan(pay(s(5)).pdf)),
        ("scan-bank", "bank_statement", lambda: searchable_scan(bank(s(6)).pdf)),
        ("dark-band-invoice", "invoice", lambda: inv(s(7), dark_header=True, after=_paid_band).pdf),
        ("dark-header-paystub", "paystub", lambda: pay(s(8), dark_header=True).pdf),
        ("dark-header-bank", "bank_statement", lambda: bank(s(9), dark_header=True).pdf),
        ("dense-7pt-table", "bank_statement", lambda: _dense_table(s(10))),
        ("dense-7pt-table-b", "bank_statement", lambda: _dense_table(s(11), rows=58)),
        ("watermark-draft-invoice", "invoice", lambda: inv(s(12), before=_watermark("DRAFT")).pdf),
        ("watermark-copy-paystub", "paystub", lambda: pay(s(13), before=_watermark("COPY")).pdf),
        ("alpha-stamp-invoice", "invoice", lambda: inv(s(14), after=_alpha_stamp).pdf),
        ("two-column-utility", "invoice", lambda: _two_column(s(15))),
        ("two-column-utility-b", "invoice", lambda: _two_column(s(16))),
        ("rotated-margin-note-bank", "bank_statement", lambda: bank(s(17), after=_margin_note).pdf),
        ("two-page-statement", "bank_statement", lambda: _two_page_statement(s(18))),
        ("plain-invoice-a", "invoice", lambda: inv(s(19)).pdf),
        ("scan-with-footnotes", "invoice", lambda: searchable_scan(inv(s(20), after=_footnotes(6)).pdf)),
    ]
    for i, (name, doc_type, make) in enumerate(recipes):
        yield CorpusDoc(f"hb-{i:02d}-{name}", "hard_benign", doc_type, None, f"hb-{i:02d}",
                        "test" if i % 2 else "dev", make(), note=name)
