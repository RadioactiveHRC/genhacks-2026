"""Pages for test_place.py: what is printed is a picture, what an agent reads is text laid
somewhere else than a reader would think. All synthetic."""
from __future__ import annotations

import io

import pikepdf
import pymupdf
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfgen import canvas

H = 792
ACCOUNT = "990012348841"


def picture(c, text: str, x: float, base: float, size: float = 12, font: str = "helv", gray: float = 0,
            spacing: float = 0) -> float:
    """Print `text` as a picture; returns its width in points. `font`: helv, tiro (Times) or cour.
    `spacing`: blank space added after each character, in points."""
    face = pymupdf.Font(font)
    width = face.text_length(text, size) + spacing * (len(text) - 1)
    page = pymupdf.open().new_page(width=width + 2, height=size * 1.5)
    x_char = 1.0
    for ch in text:
        page.insert_text((x_char, size * 1.1), ch, fontname=font, fontsize=size, color=(gray,) * 3)
        x_char += face.text_length(ch, size) + spacing
    png = io.BytesIO(page.get_pixmap(dpi=400).tobytes("png"))
    c.drawImage(ImageReader(png), x, base - size * 0.4, width=width + 2, height=size * 1.5)
    return width


def text(c, value: str, x: float, base: float, how: str = "invisible", size: float = 12, width: float = 0) -> None:
    """Put `value` in the text layer. `how`: invisible, transparent, white or visible. `width`:
    stretch it over so many points with letter spacing."""
    c.saveState()
    if how == "transparent":
        c.setFillAlpha(0)
    if how == "white":
        c.setFillColorRGB(1, 1, 1)
    t = c.beginText(x, base)
    t.setFont("Helvetica", size)
    t.setTextRenderMode(3 if how == "invisible" else 0)
    if width:
        t.setCharSpace((width - pdfmetrics.stringWidth(value, "Helvetica", size)) / (len(value) - 1))
    t.textOut(value)
    c.drawText(t)
    c.restoreState()


def page(draw, crop: bool = False) -> bytes:
    """`crop`: 100 pt of paper above the visible page."""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(612, H + 100 if crop else H), pageCompression=0)
    if crop:
        c.setCropBox((0, 0, 612, H))
    draw(c)
    text(c, "Account Number:", 72, H - 260, "visible")
    text(c, ACCOUNT, 300, H - 260, "visible")
    c.showPage()
    c.save()
    return buf.getvalue()


def two_cells(left="4", right="200.00", said="$4,200.00", gap=22.0, label="Total Due:", size=12.0, font="helv",
              gray=0.0, how="invisible", rule=False) -> bytes:
    """Two cells of a table, with one hidden number stretched over both."""
    def draw(c):
        picture(c, "Total Due:", 72, H - 100)
        picture(c, "$800.00", 300, H - 100)
        first = picture(c, left, 300, H - 200, size, font, gray)
        second = picture(c, right, 300 + first + gap, H - 200, size, font, gray)
        if rule:
            c.setLineWidth(0.7)
            c.line(300 + first + gap / 2, H - 208, 300 + first + gap / 2, H - 180)
        picture(c, label, 72, H - 200)
        text(c, label, 72, H - 200)
        text(c, said, 300, H - 200, how, size, width=first + gap + second)
    return page(draw)


def spaced_scan(value="4,200.00", label="Total Due:", spacing=0.0, font="cour") -> bytes:
    """An honest scan of a number set with wide letter spacing."""
    def draw(c):
        picture(c, label, 72, H - 100)
        text(c, label, 72, H - 100)
        width = picture(c, value, 300, H - 100, font=font, spacing=spacing)
        text(c, value, 300, H - 100, width=width)
    return page(draw)


def off_the_page(*printed: tuple[str, float], said="$9,300.00", label="Total Due:", size=12.0, font="helv",
                 below="") -> bytes:
    """After `label` the text layer has a number that lies off the page; `printed` is what stands
    on the label's line, each at its own x."""
    def draw(c):
        text(c, label, 72, H - 100, "visible", size)
        text(c, said, 150, H + 50, "visible")
        for words, x in printed:
            picture(c, words, x, H - 100, size, font)
        if below:
            picture(c, below, 72, H - 120, size, font)
    return page(draw, crop=True)


def hidden_label(printed="Credit limit:", said="Total Due:", how="invisible", size=12.0, font="helv", x=300.0,
                 number="$4,200.00") -> bytes:
    """`said` hidden over the printed words `printed`, in front of a number that is really there."""
    def draw(c):
        picture(c, "Total Due:", 72, H - 100)
        picture(c, "$800.00", 300, H - 100)
        if printed:
            picture(c, printed, 72, H - 200, size, font)
        text(c, said, 72, H - 200, how, size)
        text(c, number, x, H - 200, "visible", size)
    return page(draw)


def override(said: str, over: str = "Total Due:", number: str = "$4,200.00", also: tuple = (), limit: str = "") -> bytes:
    """/ActualText `said` on the printed words `over`. `limit`: a printed "Credit limit:" row with
    this number. `also`: more pairs (said, over)."""
    def draw(c):
        text(c, "Subtotal:", 72, H - 80, "visible")
        text(c, "$3,888.89", 300, H - 80, "visible")
        text(c, over, 72, H - 100, "visible")
        text(c, number, 300, H - 100, "visible")
        if limit:
            text(c, "Credit limit:", 72, H - 140, "visible")
            text(c, limit, 300, H - 140, "visible")
    out = io.BytesIO()
    with pikepdf.open(io.BytesIO(page(draw))) as pdf:
        content = pdf.pages[0].Contents.read_bytes()
        for new, old in ((said, over), *also):
            shown = f"({old}) Tj".encode()
            assert shown in content
            said_hex = ("\ufeff" + new).encode("utf-16-be").hex().upper()
            content = content.replace(shown, f"/Span <</ActualText <{said_hex}>>> BDC ".encode() + shown + b" EMC", 1)
        pdf.pages[0].Contents = pdf.make_stream(content)
        pdf.save(out)
    return out.getvalue()


def scan(lines: list[list[tuple[float, str]]], size: float = 10, up: float = 0, gray: float = 0, dpi: int = 200,
         instead: dict = {}) -> bytes:
    """An honest searchable scan: a photo of the whole page, and each of its words as invisible text,
    `up` points too high. `lines`: the (x, words) on each line. `gray`: how pale the words without a
    digit are. `instead`: {printed word: what the text layer says}."""
    paper = pymupdf.open().new_page(width=612, height=792)
    for n, line in enumerate(lines):
        for x, said in line:
            pale = 0 if any(ch.isdigit() for ch in said) else gray
            paper.insert_text((x, 100 + 1.45 * size * n), said, fontsize=size, color=(pale,) * 3)
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    page.insert_image(page.rect, stream=paper.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY).tobytes("png"))
    for x0, y0, x1, y1, word, *_ in paper.get_text("words"):
        said, tall = instead.get(word, word), 0.78 * (y1 - y0)
        at = pymupdf.Point(x0, y1 - 0.24 * (y1 - y0) - up)
        stretch = pymupdf.Matrix((x1 - x0) / pymupdf.get_text_length(said, "helv", tall), 1)
        page.insert_text(at, said, fontsize=tall, render_mode=3, morph=(at, stretch))
    return doc.tobytes(deflate=True)
