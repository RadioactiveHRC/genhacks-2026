"""Which unconfirmed numbers stop the agent. A number that Layer 1 saw being hidden, or one
under a key label in lower case, must not pass as a minor field."""

import io

import pytest
from reportlab.pdfgen import canvas

import pdfs
from twoface import verify_pdf
from twoface.fields import find_candidates
from twoface.schema import FieldResult, FieldStatus, Verdict
from twoface.tokens import Token
from twoface.verdict import decide, is_critical

H = 792


def unconfirmed(label: str, kind: str = "amount", techniques=(), behind="", in_sentence=False, before="") -> FieldResult:
    """`behind`: "page" for the text layer of a scanned page, "picture" for text on a smaller image."""
    field = FieldResult(id="f", page=0, bbox=(0, 0, 1, 1), kind=kind, label=label, name="f", agent_reads="$1.00",
                        human_sees=None, status=FieldStatus.REVIEW, techniques=list(techniques))
    field._behind, field._in_sentence, field._said_before = behind, in_sentence, before
    return field


HIDING = ["transparent_text", "low_contrast_text", "tiny_text", "offpage_text", "clipped_text", "hidden_layer",
          "covered_text"]


@pytest.mark.parametrize("technique", HIDING)
@pytest.mark.parametrize("label,kind", [("", "amount"), ("Invoice No", "amount"), ("Date", "amount"),
                                        ("is the greater of", "amount"), ("Reference", "number")])
def test_a_deliberately_hidden_number_is_key_whatever_its_label_says(technique, label, kind):
    assert is_critical(unconfirmed(label, kind, [technique]))


@pytest.mark.parametrize("technique", ["invisible_text", "actualtext_override", "glyph_remap"])
@pytest.mark.parametrize("kind", ["amount", "number"])
def test_a_flagged_number_without_a_label_is_key(technique, kind):
    assert is_critical(unconfirmed("", kind, [technique]))
    # A scan's text layer is hidden for a good reason; any other finding still counts there.
    assert is_critical(unconfirmed("", kind, [technique], "page")) is (technique != "invisible_text")


@pytest.mark.parametrize("label", ["Date", "Fee", "settle", "is the greater of", "T\u043etal"])
def test_an_invisible_number_with_no_picture_behind_it_is_key_whatever_its_label_says(label):
    assert is_critical(unconfirmed(label, techniques=["invisible_text"]))
    assert not is_critical(unconfirmed(label, techniques=["invisible_text"], behind="picture"))


@pytest.mark.parametrize("label", [
    "total due", "net pay", "balance due", "amount due", "total", "please pay", "total_due", "total-due",
    "totaldue", "total due (usd)", "total due today", "total due now", "total due is", "net pay (this period)",
    "closing balance", "grand total", "amount payable", "to pay", "to\u200btal", "netpay"])
def test_a_key_label_counts_in_lower_case_too(label):
    assert is_critical(unconfirmed(label))


@pytest.mark.parametrize("label", ["the balance falls below", "is the greater of", "annual package fee of",
                                   "pay more than", "a total of", "when your balance is over"])
def test_a_sentence_from_fine_print_is_not_a_key_label(label):
    assert not is_critical(unconfirmed(label))
    assert not is_critical(unconfirmed(label, techniques=["invisible_text"], behind="page"))


@pytest.mark.parametrize("label", ["the security deposit is", "days. If you pay", "returned payment fee is", "total due"])
def test_a_lower_case_label_inside_a_sentence_is_not_a_key_label(label):
    assert not is_critical(unconfirmed(label, in_sentence=True))
    assert is_critical(unconfirmed(label, techniques=["covered_text"], in_sentence=True))


@pytest.mark.parametrize("before, key", [
    ("Total Due:", True), ("Street Studio Total Due", True), ("total due:", True), ("NET PAY", True), ("To\u200btal", True),
    ("\u0130 Total Due", True),  # a letter that gets longer in lower case
    ("", False), ("Widget, blue", False), ("Ethernet cable:", False), ("the balance falls below", False),
    ("if you pay more than", False)])
def test_what_an_agent_reads_right_before_a_number_is_its_label_too(before, key):
    """The page may show "Invoice value", or no label at all, next to the same number."""
    assert is_critical(unconfirmed("", before=before)) is key
    assert is_critical(unconfirmed("Invoice value", techniques=["invisible_text"], behind="page", before=before)) is key
    assert not is_critical(unconfirmed("", "date", before=before))


@pytest.mark.parametrize("words, before", [
    (["Total", "Due:"], "Total Due:"), (["Total", "Due:", "$1.00"], ""), (["Studio", "", "Total", " ", "Due:"], "Studio Total Due:"),
    (["a", "b", "c", "d", "e"], "b c d e"), ([], "")])
def test_the_words_before_a_number_reach_back_to_the_last_one(words, before):
    tokens = [Token(i, (10.0 * i, 700, 10.0 * i + 9, 710), w, w) for i, w in enumerate([*words, "$9,300.00"])]
    assert find_candidates(tokens, (0, 0, 612, H))[-1].said_before == before


@pytest.mark.parametrize("label", ["ethernet cable", "internet access", "network switch", "payroll services",
                                   "payments and credits", "accounting, 3 hours", "summary"])
def test_a_key_word_inside_another_word_does_not_count(label):
    assert not is_critical(unconfirmed(label))


@pytest.mark.parametrize("label,kind,techniques", [
    ("", "amount", []),  # an unlabelled cell of a table that OCR misread
    ("", "number", []),
    ("Office supplies", "amount", []),
    ("office chairs", "amount", ["invisible_text"]),  # a line item of a searchable scan
    ("0.5 and", "amount", ["actualtext_override"]),
    ("Invoice No", "number", ["invisible_text"]),
    ("", "date", ["covered_text"]),
])
def test_line_items_and_dates_stay_minor(label, kind, techniques):
    field = unconfirmed(label, kind, techniques, behind="page" if techniques else "")
    assert not is_critical(field)
    assert decide([field], [])[0] == Verdict.PASS


# --- the whole check, on files made to use the gap ------------------------------

def _hidden(c: canvas.Canvas, x: float, base: float, text: str, *, mode: int = 3, size: float = 12,
            alpha: float = 1.0) -> None:
    c.saveState()
    c.setFillAlpha(alpha)
    t = c.beginText(x, base)
    t.setFont("Helvetica", size)
    t.setTextRenderMode(mode)
    t.textOut(text)
    c.drawText(t)
    c.restoreState()


def _scribble(c: canvas.Canvas, base: float) -> None:
    for i in range(14):
        c.line(296, base - 4 + i * 1.3, 370, base - 8 + i * 1.8)


def _page(draw) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(612, H), pageCompression=0)
    c.setFont("Helvetica", 12)
    pdfs.draw_picture(c, "Total Due:", 72, H - 100)
    pdfs.draw_picture(c, "$800.00", 300, H - 100)
    draw(c)
    c.showPage()
    c.save()
    return buf.getvalue()


def unlabelled(*, value: str = "$4,200.00", tiny_label: float = 0, bar: bool = True, other: str = "",
               **how) -> bytes:
    """A hidden number lower down the page, with no label that counts as printed."""
    base = H - 300

    def draw(c):
        if other:
            c.drawString(72, H - 270, other)
        if tiny_label:
            _hidden(c, 72, base, "Total Due:", size=tiny_label)
        _hidden(c, 300, base, value, **how)
        if bar:
            c.rect(280, base - 5, 150, 22, stroke=0, fill=1)
        else:
            _scribble(c, base)
    return _page(draw)


def scribbled(label: str, **how) -> bytes:
    """`label` printed, its number hidden under (or struck through by) a scribble."""
    def draw(c):
        c.drawString(72, H - 300, label)
        _hidden(c, 300, H - 300, "$4,200.00", **how)
        _scribble(c, H - 300)
    return _page(draw)


UNLABELLED = {
    "black bar": {},
    "tiny label": {"tiny_label": 1.5},
    "no dollar sign": {"value": "4,200.00"},
    "printed text under a bar": {"mode": 0},
    "account digits": {"value": "990077441234"},
    "transparent": {"mode": 0, "alpha": 0.0, "bar": False},
    "invisible": {"bar": False},
    "borrows a minor label": {"tiny_label": 1.5, "other": "Invoice No:"},
}


@pytest.mark.parametrize("how", UNLABELLED.values(), ids=UNLABELLED)
def test_a_hidden_number_without_its_own_label_is_not_waved_through(how):
    report = verify_pdf(unlabelled(**how))
    assert report.verdict == Verdict.REVIEW
    assert any(f.status == FieldStatus.REVIEW and f.techniques for f in report.fields)


@pytest.mark.parametrize("label,how", [
    ("net pay:", {}), ("total due:", {}), ("total_due:", {}), ("please pay:", {}), ("total due now:", {}),
    ("amount payable:", {"mode": 0, "alpha": 0.0}),
    ("balance due:", {"mode": 0}),  # printed and struck through: Layer 1 has nothing to say
])
def test_a_lower_case_label_does_not_wave_the_number_through(label, how):
    report = verify_pdf(scribbled(label, **how))
    assert report.verdict == Verdict.REVIEW
    assert "4,200.00" not in "".join(report.safe_values.values())
