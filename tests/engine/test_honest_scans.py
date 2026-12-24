"""Honest pages that a check for a trick once held back. All of them are pages people really send."""
import pymupdf

import place_pdfs as make
from twoface import verify_pdf
from twoface.schema import Verdict


def passes(pdf: bytes):
    report = verify_pdf(pdf)
    assert report.verdict == Verdict.PASS, report.summary
    return report


def printed(*lines: str, size: float = 11, font: str = "helv", crop: float = 0) -> bytes:
    """A page that a program made: each line is "label|number". `crop` cuts off the bottom."""
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    for n, line in enumerate(lines):
        for x, words in zip((60, 260), line.split("|")):
            page.insert_text((x, 100 + 24 * n), words, fontsize=size, fontname=font)
    if crop:
        page.set_cropbox(pymupdf.Rect(0, 0, 612, 792 - crop))
    return doc.tobytes()


def right(x: float, number: str) -> tuple[float, str]:
    """The number, so that it ends at `x`."""
    return x - pymupdf.get_text_length(number, "helv", 10), number


# --- the number of another column ------------------------------------------------------

def test_a_table_whose_text_layer_lies_too_high_is_not_blocked():
    """With 0.4 of a line the token's own crop shows half a number, so its label's line is read. The
    first number there is that of the first column, and the other two were called a mismatch."""
    rows = [("Regular Pay", "64,653.43", "70,580.20", "6,812.15"), ("Dental", "43,459.02", "85,797.66", "81,545.13"),
            ("Net Pay", "67,956.67", "50,907.43", "79,979.70"), ("Vacation", "60,090.71", "36,668.60", "84,692.40"),
            ("Gross Pay", "23,386.25", "47,304.54", "23,465.45")]
    head = [(50, "Description"), (158, "Current"), (242, "YTD"), (311, "Prior")]
    table = [[(50, label)] + [right(192 + 70 * i, n) for i, n in enumerate(numbers)] for label, *numbers in rows]
    assert verify_pdf(make.scan([head] + table, up=4)).verdict != Verdict.BLOCK
