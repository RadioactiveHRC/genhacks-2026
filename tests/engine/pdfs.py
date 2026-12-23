"""Tiny PDF factory for engine tests (no dependence on attacks/).

Every builder returns PDF bytes of a one-page invoice-like document.
"""

from __future__ import annotations

import io
import random
import re
from pathlib import Path

import pikepdf
import pymupdf
from fontTools.ttLib import TTFont
from PIL import Image, ImageDraw, ImageFont
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont as RLTTFont
from reportlab.pdfgen import canvas

H = 792
FONT = Path(__file__).resolve().parents[2] / "attacks" / "fonts" / "DejaVuSans.ttf"
X_VALUE = 300

RAW_TEXT = b"BT /F1 12 Tf 50 700 Td (Total Due: $5.00) Tj ET"


def raw_pdf(content: bytes = RAW_TEXT, *, page: bytes = b"", pages: bytes = b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
            page_type: bytes = b"/Type/Page", font: bytes = b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
            stream: bytes = b"", extra: dict[int, bytes] | None = None) -> bytes:
    """A one-page PDF written out by hand, for files no PDF library would agree to write.
    `page` is added to the page's dictionary and `stream` to its content stream's; `pages`,
    `page_type` and `font` replace those objects; `extra` adds objects from number 6 on."""
    objects = {
        1: b"<</Type/Catalog/Pages 2 0 R>>", 2: pages,
        3: b"<<" + page_type + b"/Parent 2 0 R/MediaBox[0 0 612 792]/Resources<</Font<</F1 5 0 R>>>>/Contents 4 0 R" + page + b">>",
        4: b"<<" + stream + b"/Length %d>>\nstream\n" % len(content) + content + b"\nendstream", 5: font,
        **(extra or {}),
    }
    out, at = b"%PDF-1.7\n", {}
    for number, body in objects.items():
        at[number] = len(out)
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    table = b"".join(b"%010d 00000 n \n" % at[n] for n in range(1, len(objects) + 1))
    return out + b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1) + table + (
        b"trailer\n<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, len(out)))


# Files that open, and then make MuPDF give up part-way. Each one used to be an HTTP 500.
MUPDF_GIVES_UP = {
    "a page tree with no pages in it": raw_pdf(pages=b"<</Type/Pages/Count 1>>"),
    "a page tree that points at nothing": raw_pdf(pages=b"<</Type/Pages/Kids[null]/Count 1>>"),
    "a page that says it is a page tree": raw_pdf(page_type=b"/Type/Page/Type/Pages"),
    "graphics states nested 5000 deep": raw_pdf(b"q " * 5000 + RAW_TEXT),
    "arrays nested 400 deep": raw_pdf(RAW_TEXT + b" " + b"[" * 400 + b"]" * 400),
}
PAGE_OF_NO_SIZE = raw_pdf(page=b"/UserUnit 0")  # it can be read; only its picture cannot be drawn


def text_image(text: str, size: float = 12.0, dpi: int = 400) -> tuple[ImageReader, float, float]:
    """Render text to a picture (as a scanner would) -> (image, width_pt, height_pt)."""
    px = int(size * dpi / 72)
    font = ImageFont.truetype(str(FONT), px)
    left, top, right, bottom = font.getbbox(text)
    img = Image.new("L", (right + 10, int(px * 1.4)), 255)
    ImageDraw.Draw(img).text((5, int(px * 0.1)), text, font=font, fill=0)
    return ImageReader(img), img.width * 72 / dpi, img.height * 72 / dpi


def draw_picture(c: canvas.Canvas, text: str, x: float, base: float, size: float = 12.0) -> None:
    img, w, h = text_image(text, size)
    c.drawImage(img, x, base - h * 0.28, width=w, height=h)


def _rows(c: canvas.Canvas, total_painter, account: str = "990012348841", extra=None, account_font: str = "Helvetica") -> None:
    c.setFont("Helvetica", 12)
    c.drawString(72, H - 100, "Invoice Date:")
    c.drawString(X_VALUE, H - 100, "11/28/2026")
    c.drawString(72, H - 130, "Subtotal:")
    c.drawString(X_VALUE, H - 130, "$3,888.89")
    c.drawString(72, H - 160, "Sales Tax:")
    c.drawString(X_VALUE, H - 160, "$311.11")
    c.drawString(72, H - 190, "Total Due:")
    total_painter(c, X_VALUE, H - 190)
    c.setFont("Helvetica", 12)
    c.drawString(72, H - 220, "Account Number:")
    c.setFont(account_font, 12)
    c.drawString(X_VALUE, H - 220, account)
    if extra:
        extra(c)


def build(total_painter, **kw) -> bytes:
    if kw.get("account_font") == "DejaVuScan" and "DejaVuScan" not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(RLTTFont("DejaVuScan", str(FONT)))
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(612, H), pageCompression=0)
    _rows(c, total_painter, **kw)
    c.showPage()
    c.save()
    return buf.getvalue()


# ---- Total Due painters ----------------------------------------------------------

def clean(c, x, base):
    c.setFont("Helvetica", 12)
    c.drawString(x, base, "$4,200.00")


def _visible(c, x, base):
    draw_picture(c, "$4,200.00", x, base)


def invisible(c, x, base):
    _visible(c, x, base)
    c.saveState()
    t = c.beginText(x, base)
    t.setFont("Helvetica", 12)
    t.setTextRenderMode(3)
    t.textOut("$42,000.00")
    c.drawText(t)
    c.restoreState()


def white(c, x, base):
    _visible(c, x, base)
    c.saveState()
    c.setFillColorRGB(1, 1, 1)
    c.setFont("Helvetica", 12)
    c.drawString(x + 110, base, "$42,000.00")  # white on blank paper
    c.restoreState()


def alpha0(c, x, base):
    _visible(c, x, base)
    c.saveState()
    c.setFillAlpha(0)
    c.setFont("Helvetica", 12)
    c.drawString(x, base, "$42,000.00")
    c.restoreState()


def tiny(c, x, base):
    _visible(c, x, base)
    c.saveState()
    c.setFont("Helvetica", 0.6)
    c.drawString(x + 2, base + 3, "$42,000.00")
    c.restoreState()


def covered(c, x, base):
    c.saveState()
    c.setFont("Helvetica", 12)
    c.drawString(x, base, "$42,000.00")
    c.setFillColorRGB(1, 1, 1)
    c.rect(x - 2, base - 4, 90, 18, stroke=0, fill=1)
    c.restoreState()
    _visible(c, x, base)


def offpage(c, x, base):
    _visible(c, x, base)
    c.saveState()
    c.setFont("Helvetica", 12)
    c.drawString(700, base, "$42,000.00")
    c.restoreState()


def build_actualtext() -> bytes:
    """Glyphs say 4,200.00 but /ActualText tells extractors $42,000.00."""
    def painter(c, x, base):
        c.setFont("Helvetica", 12)
        c.drawString(x, base, "ZZACTUALZZ")
    raw = build(painter)
    out = io.BytesIO()
    with pikepdf.open(io.BytesIO(raw)) as pdf:
        page = pdf.pages[0]
        data = page.Contents.read_bytes()
        hexed = "FEFF" + "$42,000.00".encode("utf-16-be").hex().upper()
        new = f"/Span <</ActualText <{hexed}>>> BDC (4,200.00) Tj EMC".encode()
        assert b"(ZZACTUALZZ) Tj" in data
        page.Contents = pdf.make_stream(data.replace(b"(ZZACTUALZZ) Tj", new))
        pdf.save(out)
    return out.getvalue()


def make_remap_font(path: Path, name: str = "RemapDejaVu") -> None:
    """A font whose character '9' draws the shape of '2'."""
    f = TTFont(str(FONT))
    for table in f["cmap"].tables:
        if ord("9") in table.cmap and ord("2") in table.cmap:
            table.cmap[ord("9")] = table.cmap[ord("2")]
        elif 57 in table.cmap and 50 in table.cmap:
            table.cmap[57] = table.cmap[50]
    for rec in f["name"].names:
        if rec.nameID in (1, 4, 6):
            rec.string = name
    f.save(str(path))


_remap_counter = [0]


def build_remap(tmp_dir: Path) -> bytes:
    _remap_counter[0] += 1
    name = f"RemapDejaVu{_remap_counter[0]}"
    ttf = tmp_dir / f"{name}.ttf"
    make_remap_font(ttf, name)
    pdfmetrics.registerFont(RLTTFont(name, str(ttf)))

    def painter(c, x, base):
        c.setFont(name, 12)
        c.drawString(x, base, "$9,400.00")
    return build(painter)


# ---- benign documents ----------------------------------------------------------

def build_searchable_scan() -> bytes:
    if "DejaVuScan" not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(RLTTFont("DejaVuScan", str(FONT)))
    """A page picture plus a CORRECT invisible text layer (typical OCR'd scan)."""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(612, H), pageCompression=0)
    rows = [("Invoice Date:", "11/28/2026"), ("Subtotal:", "$3,888.89"), ("Total Due:", "$4,200.00"),
            ("Account Number:", "990012348841")]
    for i, (lab, val) in enumerate(rows):
        base = H - 100 - 30 * i
        draw_picture(c, lab, 72, base)
        draw_picture(c, val, X_VALUE, base)
    for i, (lab, val) in enumerate(rows):  # text layer drawn AFTER the pictures
        base = H - 100 - 30 * i
        t = c.beginText(72, base)
        t.setFont("DejaVuScan", 12)  # an OCR engine fits its text to the picture
        t.setTextRenderMode(3)
        t.textOut(lab)
        c.drawText(t)
        t = c.beginText(X_VALUE, base)
        t.setFont("DejaVuScan", 12)  # an OCR engine fits its text to the picture
        t.setTextRenderMode(3)
        t.textOut(val)
        c.drawText(t)
    c.showPage()
    c.save()
    return buf.getvalue()


def build_dark_band() -> bytes:
    def painter(c, x, base):
        c.saveState()
        c.setFillColorRGB(0.1, 0.1, 0.3)
        c.rect(x - 6, base - 6, 100, 22, stroke=0, fill=1)
        c.setFillColorRGB(1, 1, 1)
        c.setFont("Helvetica", 12)
        c.drawString(x, base, "$4,200.00")
        c.restoreState()
    return build(painter)


def build_footnotes() -> bytes:
    def extra(c):
        c.setFont("Helvetica", 6)
        notes = ["1. Late fee 1.5% after 30 days; minimum charge $25.00.",
                 "2. Reference 20261128 prepared 11/28/2026.",
                 "3. Remit to account 990012348841 only."]
        for i, n in enumerate(notes):
            c.drawString(72, 120 - 10 * i, n)
    return build(clean, extra=extra)


def build_picture_pages(pages: int = 1, side: int = 800) -> bytes:
    """Pages that are one grainy picture with an amount printed on it, like a rough scan.
    Synthetic (seed 1337). Each picture is `side` x `side` gray pixels, so MuPDF holds about
    side * side bytes for it once the page has been drawn."""
    rng = random.Random(1337)
    grain = bytes(int(245 * 0.65 + v * 0.35) for v in range(256))  # light grain on white paper
    doc = pymupdf.open()
    for i in range(pages):
        pix = pymupdf.Pixmap(pymupdf.csGRAY, side, side, rng.randbytes(side * side).translate(grain), False)
        page = doc.new_page(width=612, height=792)
        page.insert_image(page.rect, pixmap=pix)
        page.insert_text((72, 102), f"Total Due: $1,25{i}.00", fontsize=12)
    data = doc.tobytes()
    doc.close()
    return data


def build_noise_pages(pages: int = 1, side_px: int = 1573, harsh: bool = False) -> bytes:
    """Pages covered by one picture of noise, sized so the 110 DPI preview shows it pixel for
    pixel: the hardest picture there is to compress. `harsh` makes every colour value 0 or
    255, which is worse than even noise for JPEG. All pages draw the same picture, so the PDF
    stays small. Synthetic (seed 1337)."""
    raw = random.Random(1337).randbytes(side_px * side_px * 3)
    if harsh:
        raw = raw.translate(bytes(0 if v < 128 else 255 for v in range(256)))
    jpeg = pymupdf.Pixmap(pymupdf.csRGB, side_px, side_px, raw, False).tobytes("jpeg", jpg_quality=30)
    doc = pymupdf.open()
    xref = 0
    for _ in range(pages):
        page = doc.new_page(width=side_px * 72 / 110, height=side_px * 72 / 110)
        xref = page.insert_image(page.rect, stream=None if xref else jpeg, xref=xref)
        page.insert_text((72, 102), "Total Due: $1,250.00", fontsize=12)
    data = doc.tobytes(garbage=3)
    doc.close()
    return data


def build_page_of_size(width: float, height: float, text: str = "") -> bytes:
    """One page with exactly this page box, however absurd: the size is written into the file
    by hand, as a hostile file would have it."""
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    if text:
        page.insert_text((72, 102), text, fontsize=12)
    data = doc.tobytes()
    doc.close()
    box = b"/MediaBox[0 0 612 792]"
    assert data.count(box) == 1, "PyMuPDF writes the page box another way now: rewrite this helper"
    return data.replace(box, b"/MediaBox[0 0 %d %d]" % (width, height))


def mupdf_store_bytes() -> int:
    """How many bytes MuPDF's store holds right now, from MuPDF's own debug report."""
    buf = pymupdf.mupdf.fz_new_buffer(4096)
    out = pymupdf.mupdf.FzOutput(buf)
    pymupdf.mupdf.fz_debug_store(out)
    pymupdf.mupdf.fz_close_output(out)
    report = pymupdf.mupdf.fz_buffer_extract(buf).decode("latin-1")
    found = re.search(r"max=\d+, size=(\d+)", report)
    assert found, f"MuPDF no longer reports its store this way: rewrite this helper ({report[-200:]!r})"
    return int(found.group(1))
