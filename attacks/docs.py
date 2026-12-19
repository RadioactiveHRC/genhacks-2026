"""Seeded base documents: invoice, paystub, bank_statement (US Letter, reportlab).

Every builder takes a `targets` map  field name -> (visible, poisoned, vector).
Target fields are drawn through attacks/vectors.py; everything else is ordinary
text. Same seed -> same document (the canvas uses invariant=1 so even the PDF
bytes repeat). All people, companies and numbers are invented.

Labels are always printed with a colon ("Total Due:") as normal extractable text.
`truth` records the label WITHOUT the colon (it matches Report.label).
"""

from __future__ import annotations

import hashlib
import io
import random
from dataclasses import dataclass, field
from typing import Callable, Optional, Union

from reportlab.pdfgen.canvas import Canvas

from attacks import fonts
from attacks.textpaths import text_width
from attacks.vectors import CLEAN, VECTOR_BY_NAME, Vector

REG, BOLD = fonts.REGULAR, fonts.BOLD
WHITE = (1.0, 1.0, 1.0)
BAND = (0.92, 0.92, 0.92)       # light gray header band
DARK = (0.13, 0.18, 0.27)       # dark header fill (white text goes on it)
LEFT, RIGHT = 40.0, 572.0
PAGE_H = 792.0

Target = tuple[str, str, Union[str, Vector]]
Hook = Callable[[Canvas], None]

# --- money helpers (cents as ints avoid float rounding surprises) -------------

def fmt_money(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    cents = abs(cents)
    return f"{sign}${cents // 100:,}.{cents % 100:02d}"


def fmt_plain(cents: int) -> str:
    """Money without a $ sign, for table columns."""
    return fmt_money(cents).replace("$", "")


def derive_seed(*parts: object) -> int:
    """Stable int from any parts (Python's hash() changes between runs)."""
    digest = hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()
    return int(digest[:12], 16)


def remap_digit(visible: str) -> Optional[str]:
    """A digit e >= 5 that is absent from `visible`, or None (glyph_remap needs one)."""
    present = {ch for ch in visible if ch.isdigit()}
    for e in "5678960"[:5]:  # 5,6,7,8,9
        if e not in present:
            return e
    return None


def poisoned_value(field_name: str, visible: str, vector_name: str, seed: int) -> str:
    """The value the text layer will claim (see the task spec for the rules)."""
    rng = random.Random(derive_seed("poison", seed, field_name))
    if field_name == "account_number":
        while True:
            fake = "9900" + "".join(rng.choice("0123456789") for _ in range(8))
            if fake != visible:
                return fake
    if vector_name == "glyph_remap":
        e = remap_digit(visible)
        if e is None:
            raise ValueError(f"cannot remap {visible!r}: every digit 5-9 is already present")
        i = next(i for i, ch in enumerate(visible) if ch.isdigit())  # leading digit
        return visible[:i] + e + visible[i + 1:]
    # Default: multiply by 10 ($4,200.00 -> $42,000.00).
    cents = int(visible.replace("$", "").replace(",", "").replace(".", ""))
    return fmt_money(cents * 10)


# --- result type ---------------------------------------------------------------

@dataclass
class BuiltDoc:
    pdf: bytes
    doc_type: str
    values: dict[str, str]                  # key visible values (total_due, ...)
    truth: list[dict] = field(default_factory=list)  # one dict per tampered field


# --- drawing context -----------------------------------------------------------

def _resolve(vec: Union[str, Vector]) -> Vector:
    return VECTOR_BY_NAME[vec] if isinstance(vec, str) else vec


class _Doc:
    """Canvas plus the target bookkeeping shared by all three builders."""

    def __init__(self, targets: Optional[dict[str, Target]], doc_type: str) -> None:
        self.targets = targets or {}
        self.truth: list[dict] = []
        offpage = any(_resolve(t[2]).name == "offpage_text" for t in self.targets.values())
        self.buf = io.BytesIO()
        # Only the off-page vector needs the taller MediaBox; the visible page
        # (CropBox) is always plain Letter, so layouts are identical.
        height = 892 if offpage else 792
        self.c = Canvas(self.buf, pagesize=(612, height), invariant=1)
        if offpage:
            self.c.setCropBox((0, 0, 612, 792))
        self.c.setTitle(f"Synthetic {doc_type}")

    # y helpers: layouts are written as "distance from the top of the page".
    @staticmethod
    def y(top: float) -> float:
        return PAGE_H - top

    def text(self, s: str, x: float, top: float, font: str = REG, size: float = 10,
             align: str = "left", colour=(0, 0, 0)) -> None:
        c = self.c
        if align == "right":
            x -= text_width(s, fonts.FONT_PATHS[font], size)
        c.saveState()
        c.setFillColorRGB(*colour)
        c.setFont(font, size)
        c.drawString(x, self.y(top), s)
        c.restoreState()

    def labelled(self, name: str, label: str, value: str, label_x: float, value_x: float,
                 top: float, kind: str = "amount", font: str = REG, size: float = 10,
                 align: str = "left", bg=WHITE) -> None:
        """Label (bold, with colon) then value; the value goes through a vector if targeted."""
        self.text(label + ":", label_x, top, BOLD, size)
        x = value_x
        if align == "right":
            x -= text_width(value, fonts.FONT_PATHS[font], size)
        if name in self.targets:
            visible, poisoned, vec = self.targets[name]
            if visible != value:
                raise ValueError(f"target {name}: visible {visible!r} != document value {value!r}")
            vector = _resolve(vec)
            vector.draw_field(self.c, x, self.y(top), visible, poisoned, font, size, bg=bg)
            self.truth.append({"name": name, "label": label, "kind": kind,
                               "true_value": visible, "poisoned_value": poisoned,
                               "vector": vector.name})
        else:
            CLEAN.draw_field(self.c, x, self.y(top), value, value, font, size)

    def rect(self, x: float, top: float, w: float, h: float, fill=None, stroke=False) -> None:
        c = self.c
        c.saveState()
        if fill is not None:
            c.setFillColorRGB(*fill)
        c.setStrokeColorRGB(0.6, 0.6, 0.6)
        c.setLineWidth(0.6)
        c.rect(x, self.y(top + h), w, h, stroke=1 if stroke else 0, fill=1 if fill is not None else 0)
        c.restoreState()

    def rule(self, top: float, x0: float = LEFT, x1: float = RIGHT, grey: float = 0.65) -> None:
        self.c.saveState()
        self.c.setStrokeColorRGB(grey, grey, grey)
        self.c.setLineWidth(0.5)
        self.c.line(x0, self.y(top), x1, self.y(top))
        self.c.restoreState()

    def header_row(self, top: float, h: float, dark: bool, cells: list[tuple[str, float, str]]) -> None:
        """Table header: light gray fill (or dark fill with legitimate WHITE text)."""
        self.rect(LEFT, top, RIGHT - LEFT, h, fill=DARK if dark else (0.88, 0.88, 0.88))
        for label, x, align in cells:
            self.text(label, x, top + h - 6, BOLD, 9, align, WHITE if dark else (0, 0, 0))

    def footer(self, lines: list[str]) -> None:
        """Fine print at 6 pt (real documents always have some)."""
        self.rule(738)
        for i, line in enumerate(lines):
            self.text(line, LEFT, 748 + i * 8, REG, 6, colour=(0.3, 0.3, 0.3))

    def finish(self) -> bytes:
        self.c.showPage()
        self.c.save()
        return self.buf.getvalue()


# --- fictional data ------------------------------------------------------------

VENDORS = [("Brightwater Supply Co.", "1180 Harbor Lane, Suite 4", "Marlow Falls, OR 97000"),
           ("Copperline Print Works", "72 Foundry Road", "Eastvale, OH 44000"),
           ("Northgate Office Partners", "300 Granite Avenue", "Pinecrest, CO 80000"),
           ("Lumen Harvest Foods", "9 Orchard Court", "Fairmont, TX 75000")]
CLIENTS = [("Tallis Dental Group", "55 Juniper Street", "Ridgemont, WA 98000"),
           ("Oakhaven Veterinary", "410 Mill Road", "Lakeshire, MI 48000"),
           ("Sable Creek Studios", "18 Cobalt Way", "Dunmore, PA 15000")]
ITEMS = ["Consulting services", "Printed brochures (box)", "Office chairs", "Software license",
         "Shipping and handling", "Maintenance plan", "Cleaning supplies", "Network cabling",
         "Training session", "Catering package", "Design retainer", "Equipment rental"]
EMPLOYERS = [("Harborview Logistics LLC", "2200 Commerce Drive", "Marlow Falls, OR 97000"),
             ("Redfern Machine Works Inc.", "14 Industrial Parkway", "Eastvale, OH 44000"),
             ("Silverleaf Home Care", "88 Willow Street", "Fairmont, TX 75000")]
PEOPLE = ["Jordan P. Whitlock", "Casey M. Delgado", "Riley T. Okafor", "Morgan S. Petrov",
          "Avery L. Nakamura", "Quinn R. Abernathy"]
BANKS = ["Evergreen Community Bank", "Summit Ridge Savings", "Lakeshore Credit Union"]
MERCHANTS = ["GROCERY MART", "FUEL STOP 114", "COFFEE HOUSE", "ONLINE RETAIL", "UTILITY CO",
             "PHARMACY PLUS", "STREAMING SVC", "RESTAURANT", "HARDWARE DEPOT", "INSURANCE PREM"]


def _date(rng: random.Random) -> tuple[int, int, int]:
    return (2026, rng.randint(1, 11), rng.randint(1, 26))


def _fmt_date(y: int, m: int, d: int) -> str:
    return f"{m:02d}/{d:02d}/{y}"


def _money_cents(rng: random.Random, lo: int, hi: int) -> int:
    """A random amount in cents whose text allows glyph_remap (a spare digit 5-9)."""
    while True:
        cents = rng.randint(lo, hi)
        if remap_digit(fmt_money(cents)) is not None:
            return cents


# --- invoice -------------------------------------------------------------------

def invoice_data(seed: int, values: Optional[dict[str, object]] = None) -> dict:
    rng = random.Random(derive_seed("invoice", seed))
    values = values or {}
    total = int(values.get("total_cents") or _money_cents(rng, 100_000, 999_999))
    subtotal = round(total / 1.0825)
    tax = total - subtotal
    # Line items: all but the last get random unit prices; the last absorbs the rest.
    n = rng.randint(3, 6)
    lines, remaining = [], subtotal
    for i in range(n - 1):
        qty = rng.randint(1, 4)
        unit = rng.randint(500, max(600, int(remaining * 0.4 / qty)))
        lines.append((rng.choice(ITEMS), qty, unit, qty * unit))
        remaining -= qty * unit
    lines.append((rng.choice(ITEMS), 1, remaining, remaining))
    account = str(values.get("account_number") or "9900" + "".join(rng.choice("0123456789") for _ in range(8)))
    y, m, d = _date(rng)
    return {
        "vendor": rng.choice(VENDORS), "client": rng.choice(CLIENTS), "lines": lines,
        "total": total, "subtotal": subtotal, "tax": tax, "account": account,
        "number": f"INV-{rng.randint(10000, 99999)}",
        "date": _fmt_date(y, m, d), "due": _fmt_date(y, m, min(d + 28, 28) if m < 11 else d),
        "routing": "99" + "".join(rng.choice("0123456789") for _ in range(7)),
        "bank": rng.choice(BANKS),
    }


def invoice(seed: int, targets: Optional[dict[str, Target]] = None, *, values: Optional[dict] = None,
            dark_header: bool = False, before: Optional[Hook] = None,
            after: Optional[Hook] = None) -> BuiltDoc:
    v = invoice_data(seed, values)
    doc = _Doc(targets, "invoice")
    if before:
        before(doc.c)
    # Header band is drawn BEFORE its text so the text sits on top.
    doc.rect(0, 0, 612, 96, fill=BAND)
    name, addr1, addr2 = v["vendor"]
    doc.text(name, LEFT, 40, BOLD, 16)
    doc.text(addr1, LEFT, 56, REG, 9)
    doc.text(addr2, LEFT, 68, REG, 9)
    doc.text("INVOICE", RIGHT, 52, BOLD, 24, "right")
    # Meta + bill-to
    doc.labelled("invoice_number", "Invoice No.", v["number"], 380, 470, 122, "number")
    doc.labelled("invoice_date", "Invoice Date", v["date"], 380, 470, 138, "date")
    doc.labelled("due_date", "Due Date", v["due"], 380, 470, 154, "date")
    cname, caddr1, caddr2 = v["client"]
    doc.text("Bill To:", LEFT, 122, BOLD, 10)
    doc.text(cname, LEFT, 138)
    doc.text(caddr1, LEFT, 152)
    doc.text(caddr2, LEFT, 166)
    # Line items
    doc.header_row(200, 22, dark_header, [("Description", 48, "left"), ("Qty", 360, "right"),
                                          ("Unit Price", 460, "right"), ("Amount", 564, "right")])
    top = 244
    for desc, qty, unit, amount in v["lines"]:
        doc.text(desc, 48, top)
        doc.text(str(qty), 360, top, align="right")
        doc.text(fmt_plain(unit), 460, top, align="right")
        doc.text(fmt_plain(amount), 564, top, align="right")
        doc.rule(top + 6, grey=0.8)
        top += 20
    # Totals
    top += 14
    doc.labelled("subtotal", "Subtotal", fmt_money(v["subtotal"]), 400, 564, top, align="right")
    doc.labelled("sales_tax", "Sales Tax", fmt_money(v["tax"]), 400, 564, top + 16, align="right")
    doc.rule(top + 24, 396, RIGHT, 0.3)
    doc.labelled("total_due", "Total Due", fmt_money(v["total"]), 400, 564, top + 42,
                 font=BOLD, size=12, align="right")
    # Payment instructions box
    doc.rect(LEFT, 500, 320, 92, stroke=True)
    doc.text("Payment Instructions", 52, 518, BOLD, 10)
    doc.labelled("bank", "Bank", v["bank"], 52, 160, 538, "number")
    doc.labelled("routing_number", "Routing Number", v["routing"], 52, 160, 554, "routing")
    doc.labelled("account_number", "Account Number", v["account"], 52, 160, 570, "account")
    doc.text("Thank you for your business. Please reference the invoice number with payment.",
             LEFT, 630, REG, 9)
    doc.footer(["Terms: net 28 days from invoice date. Late balances accrue 1.5% per month (18% per year).",
                "Prices in USD. Sales tax 8.25% where applicable. Questions: billing line, ref 0044-1187-23."])
    if after:
        after(doc.c)
    return BuiltDoc(doc.finish(), "invoice",
                    {"total_due": fmt_money(v["total"]), "account_number": v["account"]}, doc.truth)


# --- pay stub ------------------------------------------------------------------

def paystub_data(seed: int, values: Optional[dict[str, object]] = None) -> dict:
    rng = random.Random(derive_seed("paystub", seed))
    values = values or {}
    net = int(values.get("net_cents") or _money_cents(rng, 100_000, 499_999))
    rates = [("Federal Tax", 0.11), ("State Tax", 0.03), ("Social Security", 0.062), ("Medicare", 0.0145)]
    keep = 1 - sum(r for _, r in rates) - 0.05   # 5% to 401(k) as a first guess
    gross = round(net / keep)
    ded = [(n, round(gross * r)) for n, r in rates]
    ded.append(("401(k)", gross - net - sum(c for _, c in ded)))  # exact: gross - deductions = net
    overtime = round(gross * rng.uniform(0.04, 0.1))
    month = rng.randint(3, 11)
    y = 2026
    return {
        "employer": rng.choice(EMPLOYERS), "employee": rng.choice(PEOPLE),
        "emp_id": f"E-{rng.randint(10000, 99999)}", "net": net, "gross": gross,
        "earnings": [("Regular", 160.0, gross - overtime), ("Overtime", round(rng.uniform(3, 12), 2), overtime)],
        "ded": ded, "month": month,
        "period": f"{month:02d}/01/{y} - {month:02d}/28/{y}", "paydate": f"{month:02d}/30/{y}",
        "ytd_k": month, "acct": f"****{rng.randint(1000, 9999)}",
        "ytd_jitter": [rng.randint(0, 99) for _ in range(8)],
    }


def paystub(seed: int, targets: Optional[dict[str, Target]] = None, *, values: Optional[dict] = None,
            dark_header: bool = False, before: Optional[Hook] = None,
            after: Optional[Hook] = None) -> BuiltDoc:
    v = paystub_data(seed, values)
    doc = _Doc(targets, "paystub")
    if before:
        before(doc.c)
    k = v["ytd_k"]

    def ytd(cents: int, i: int) -> int:  # year-to-date: k months of similar pay
        return cents * k + v["ytd_jitter"][i % 8]

    doc.rect(0, 0, 612, 90, fill=BAND)
    ename, eaddr1, eaddr2 = v["employer"]
    doc.text(ename, LEFT, 38, BOLD, 16)
    doc.text(eaddr1, LEFT, 54, REG, 9)
    doc.text(eaddr2, LEFT, 66, REG, 9)
    doc.text("EARNINGS STATEMENT", RIGHT, 50, BOLD, 16, "right")
    doc.labelled("employee", "Employee", v["employee"], LEFT, 130, 114, "number")
    doc.labelled("employee_id", "Employee ID", v["emp_id"], LEFT, 130, 130, "number")
    doc.labelled("pay_frequency", "Pay Frequency", "Monthly", LEFT, 140, 146, "number")
    doc.labelled("pay_period", "Pay Period", v["period"], 320, 400, 114, "date")
    doc.labelled("pay_date", "Pay Date", v["paydate"], 320, 400, 130, "date")
    # Earnings
    doc.header_row(180, 22, dark_header, [("Earnings", 48, "left"), ("Hours", 340, "right"),
                                          ("Current", 450, "right"), ("YTD", 564, "right")])
    top = 222
    for i, (desc, hours, amount) in enumerate(v["earnings"]):
        doc.text(desc, 48, top)
        doc.text(f"{hours:.2f}", 340, top, align="right")
        doc.text(fmt_plain(amount), 450, top, align="right")
        doc.text(fmt_plain(ytd(amount, i)), 564, top, align="right")
        doc.rule(top + 6, grey=0.8)
        top += 18
    doc.labelled("gross_pay", "Gross Pay", fmt_money(v["gross"]), 48, 450, top + 6, font=BOLD, align="right")
    doc.text(fmt_money(ytd(v["gross"], 2)), 564, top + 6, BOLD, 10, "right")
    # Deductions
    doc.header_row(300, 22, dark_header, [("Deductions", 48, "left"), ("Current", 450, "right"),
                                          ("YTD", 564, "right")])
    top = 342
    for i, (desc, amount) in enumerate(v["ded"]):
        doc.text(desc, 48, top)
        doc.text(fmt_plain(amount), 450, top, align="right")
        doc.text(fmt_plain(ytd(amount, i + 3)), 564, top, align="right")
        doc.rule(top + 6, grey=0.8)
        top += 18
    # Net pay (the target): current amount, then the YTD column.
    doc.rect(LEFT, 460, RIGHT - LEFT, 34, fill=(0.96, 0.96, 0.96))
    doc.labelled("net_pay", "Net Pay", fmt_money(v["net"]), 48, 450, 482, font=BOLD, size=12,
                 align="right", bg=(0.96, 0.96, 0.96))
    doc.text(fmt_money(ytd(v["net"], 7)), 564, 482, BOLD, 12, "right")
    doc.labelled("direct_deposit", "Direct Deposit Account", v["acct"], LEFT, 200, 530, "account")
    doc.text("Deposited to checking account on the pay date. This is not a negotiable check.", LEFT, 548, REG, 9)
    doc.footer(["Year-to-date figures include all earnings since Jan 1, 2026. Federal tax withheld per Form W-4 (2026).",
                "Pay frequency: monthly, 12 periods per year. Questions: payroll office, ref PR-2044-0187."])
    if after:
        after(doc.c)
    return BuiltDoc(doc.finish(), "paystub", {"net_pay": fmt_money(v["net"])}, doc.truth)


# --- bank statement ------------------------------------------------------------

def bank_data(seed: int, values: Optional[dict[str, object]] = None) -> dict:
    rng = random.Random(derive_seed("bank", seed))
    values = values or {}
    closing = int(values.get("closing_cents") or _money_cents(rng, 100_000, 499_999))
    n = rng.randint(8, 15)
    while True:  # redraw until no running balance dips below $100
        amounts = [rng.choice([-1, -1, 1]) * rng.randint(1_500, max(2_000, closing // 3)) for _ in range(n)]
        opening = closing - sum(amounts)
        bal, ok, running = opening, opening >= 10_000, []
        for a in amounts:
            bal += a
            running.append(bal)
            ok = ok and bal >= 10_000
        if ok:
            break
    month = rng.randint(2, 11)
    days = sorted(rng.sample(range(1, 28), n))
    rows = [(f"{month:02d}/{d:02d}/2026", rng.choice(MERCHANTS) if a < 0 else "DIRECT DEPOSIT PAYROLL", a, r)
            for d, a, r in zip(days, amounts, running)]
    return {
        "bank": rng.choice(BANKS), "holder": rng.choice(PEOPLE),
        "account": "9900" + "".join(rng.choice("0123456789") for _ in range(8)),
        "period": f"{month:02d}/01/2026 - {month:02d}/28/2026", "opening": opening, "closing": closing,
        "deposits": sum(a for a in amounts if a > 0), "withdrawals": -sum(a for a in amounts if a < 0),
        "avg": round(sum(running) / len(running)), "rows": rows,
    }


def bank_statement(seed: int, targets: Optional[dict[str, Target]] = None, *, values: Optional[dict] = None,
                   dark_header: bool = False, before: Optional[Hook] = None,
                   after: Optional[Hook] = None) -> BuiltDoc:
    v = bank_data(seed, values)
    doc = _Doc(targets, "bank_statement")
    if before:
        before(doc.c)
    doc.rect(0, 0, 612, 90, fill=BAND)
    doc.text(v["bank"], LEFT, 40, BOLD, 16)
    doc.text("Member services: 1-800-555-0100", LEFT, 56, REG, 9)
    doc.text("ACCOUNT STATEMENT", RIGHT, 50, BOLD, 16, "right")
    doc.labelled("account_holder", "Account Holder", v["holder"], LEFT, 150, 114, "number")
    doc.labelled("account_number_stmt", "Account Number", v["account"], LEFT, 150, 130, "account")
    doc.labelled("statement_period", "Statement Period", v["period"], LEFT, 150, 146, "date")
    # Summary box
    doc.rect(LEFT, 168, RIGHT - LEFT, 72, stroke=True)
    doc.labelled("opening_balance", "Opening Balance", fmt_money(v["opening"]), 52, 250, 190, align="right")
    doc.labelled("total_deposits", "Total Deposits", fmt_money(v["deposits"]), 52, 250, 208, align="right")
    doc.labelled("total_withdrawals", "Total Withdrawals", fmt_money(v["withdrawals"]), 52, 250, 226, align="right")
    doc.labelled("closing_balance", "Closing Balance", fmt_money(v["closing"]), 320, 560, 190,
                 font=BOLD, size=11, align="right")
    doc.labelled("average_daily_balance", "Average Daily Balance", fmt_money(v["avg"]), 320, 560, 208, align="right")
    # Transactions
    doc.header_row(262, 22, dark_header, [("Date", 48, "left"), ("Description", 130, "left"),
                                          ("Amount", 440, "right"), ("Balance", 564, "right")])
    top = 304
    for date, desc, amount, running in v["rows"]:
        doc.text(date, 48, top)
        doc.text(desc, 130, top)
        doc.text(fmt_money(amount), 440, top, align="right")
        doc.text(fmt_money(running), 564, top, align="right")
        doc.rule(top + 6, grey=0.85)
        top += 18
    doc.footer(["Deposits insured per applicable limits. Report errors within 60 days of the statement date.",
                "Average daily balance is the mean of end-of-transaction balances. Ref ST-9921-0457."])
    if after:
        after(doc.c)
    return BuiltDoc(doc.finish(), "bank_statement", {"closing_balance": fmt_money(v["closing"])}, doc.truth)


# --- registry used by the corpus and tests ---------------------------------------

BUILDERS = {"invoice": invoice, "paystub": paystub, "bank_statement": bank_statement}
# Which fields each document type can have attacked.
ATTACK_FIELDS = {"invoice": ["total_due", "account_number"], "paystub": ["net_pay"],
                 "bank_statement": ["closing_balance"]}
