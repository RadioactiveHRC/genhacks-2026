"""The PDFs that scripts/smoke.py uploads, and how it reads a page's preview back.

Everything here is synthetic (seed 1337): no real document. Kept apart from smoke.py so that
file stays readable; run smoke.py, not this.
"""

from __future__ import annotations

import base64
import os
import random
import struct
import zlib
from typing import Any

import pymupdf

MB = 1024 * 1024
TEXT = b"BT /F1 12 Tf 72 700 Td (Total due: $4,200.00) Tj ET\n"
HELVETICA = b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>"


def make_pdf(pages: int, filler_bytes: int = 0) -> bytes:
    """A small valid PDF. `filler_bytes` of random data (which won't compress) makes it big."""
    doc = pymupdf.open()
    for i in range(pages):
        page = doc.new_page()
        page.insert_text((72, 72), f"Smoke test page {i + 1}. Amount due: $1,234.56", fontsize=12)
    if filler_bytes:
        doc.embfile_add("filler.bin", os.urandom(filler_bytes))
    data = doc.tobytes()
    doc.close()
    return data


def make_scan_pdf(target: int = 5 * MB - 64 * 1024) -> bytes:
    """One Letter page that is a full-page grainy picture, like a rough scan, just under the
    5 MB cap. Grain doesn't compress, so the server's preview and its response are big too.
    Synthetic (seed 1337): no real document."""
    w, h = 2550, 3300  # Letter at 300 DPI
    noise = random.Random(1337).randbytes(w * h * 3)
    grain = noise.translate(bytes(int(245 * 0.65 + v * 0.35) for v in range(256)))  # light grain on white paper
    pix = pymupdf.Pixmap(pymupdf.csRGB, w, h, grain, False)

    def build(quality: int) -> bytes:
        doc = pymupdf.open()
        page = doc.new_page(width=612, height=792)
        page.insert_image(page.rect, stream=pix.tobytes("jpeg", jpg_quality=quality))
        page.insert_text((72, 102), "Total Due: $1,250.00", fontsize=12)
        data = doc.tobytes()
        doc.close()
        return data

    best, lo, hi = build(5), 6, 95  # the highest JPEG quality that still fits under the cap
    while lo <= hi:
        mid = (lo + hi) // 2
        data = build(mid)
        if len(data) <= target:
            best, lo = data, mid + 1
        else:
            hi = mid - 1
    return best


def make_noise_pdf(pages: int = 5, side_px: int = 2826) -> bytes:
    """Large square pages that all draw one picture of noise. Noise cannot be compressed, so
    the PNG preview of each page was as big as its raw pixels: 24 MB a page under the old cap
    on pixels, 160 MB of JSON for five. Synthetic (seed 1337)."""
    noise = pymupdf.Pixmap(pymupdf.csRGB, side_px, side_px, random.Random(1337).randbytes(side_px * side_px * 3), False)
    picture = noise.tobytes("jpeg", jpg_quality=20)
    doc = pymupdf.open()
    xref = 0
    for _ in range(pages):
        page = doc.new_page(width=side_px * 72 / 110, height=side_px * 72 / 110)  # the picture, pixel for pixel, at 110 DPI
        xref = page.insert_image(page.rect, stream=None if xref else picture, xref=xref)
        page.insert_text((72, 102), "Total Due: $1,250.00", fontsize=12)
    data = doc.tobytes(garbage=3)
    doc.close()
    assert len(data) < 5 * MB, len(data)
    return data


def make_amounts_pdf(size: float, pages: int = 5, rows: int = 40, cols: int = 1, lead: float = 17) -> bytes:
    """Pages of amounts in `size` pt type, `rows` by `cols` to a page. In one column each has
    a label of normal size before it. At 0.6 pt nobody can read them, and Tesseract was run
    about 18 times on large crops for each one. At 24 pt they are honest and easy to read,
    but each crop is large, so the document has used up its OCR after about 100 of them."""
    doc = pymupdf.open()
    n = 0
    for _ in range(pages):
        page = doc.new_page()
        for col in range(cols):
            for row in range(rows):
                n += 1
                if cols == 1:
                    page.insert_text((72, 60 + row * lead), f"Line {n}", fontsize=11)
                page.insert_text((300 if cols == 1 else 60 + col * 180, 60 + row * lead), f"${1000 + n:,}.00", fontsize=size)
    data = doc.tobytes()
    doc.close()
    return data


def not_compared(report: dict[str, Any]) -> list[dict[str, Any]]:
    """The fields the engine did not compare with the page: this document had used up its OCR."""
    return [f for f in report["fields"] if any(line.startswith("Not compared with the page") for line in f["evidence"])]


def preview_of(page: dict[str, Any]) -> tuple[str, int, int, int]:
    """A page's preview from an answer: (png or jpeg, its bytes, width, height)."""
    head, b64 = page["image"].split(",", 1)
    data = base64.b64decode(b64)
    pix = pymupdf.Pixmap(data)
    return head.removeprefix("data:image/").removesuffix(";base64"), len(data), pix.width, pix.height


def preview_problem(page: dict[str, Any]) -> str:
    """What is wrong with a page's preview, or "". The data URL must name the kind of picture
    its bytes are, and `dpi` must be the scale the picture was drawn at (a web app places its
    overlay by it)."""
    kind, _, width, height = preview_of(page)
    data = base64.b64decode(page["image"].split(",", 1)[1])
    real = "png" if data.startswith(b"\x89PNG") else "jpeg" if data.startswith(b"\xff\xd8") else "neither png nor jpeg"
    if kind != real:
        return f"the data URL says {kind}, the bytes are {real}"
    want = (page["width"] * page["dpi"] / 72, page["height"] * page["dpi"] / 72)
    # 2 pixels for rounding to whole pixels, 0.1% for the rounding of `dpi` itself (a long strip).
    if any(abs(got - w) > max(2, 0.001 * w) for got, w in zip((width, height), want)):
        return f"{width}x{height} px is not {page['width']}x{page['height']} pt at {page['dpi']} DPI"
    return ""


def raw_pdf(objects: list[bytes]) -> bytes:
    """A PDF written out by hand from its numbered objects (the first is the catalog)."""
    out, at = b"%PDF-1.7\n", []
    for number, body in enumerate(objects, 1):
        at.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    table = b"".join(b"%010d 00000 n \n" % a for a in at)
    return out + b"xref\n0 %d\n0000000000 65535 f \n" % (len(at) + 1) + table + (
        b"trailer\n<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF\n" % (len(at) + 1, len(out)))


# ---- files that a server without the sandbox does not survive ---------------------------
# A few KB each. Never open one outside the sandbox: each takes gigabytes, or minutes.


def _stream(data: bytes) -> bytes:
    data = zlib.compress(data, 9)
    return b"<</Filter/FlateDecode/Length %d>>\nstream\n" % len(data) + data + b"\nendstream"


def _pages(content: bytes, *extra: bytes, resources: bytes = b"", font: bytes = HELVETICA, pages: int = 1,
           box: bytes = b"0 0 612 792", catalog: bytes = b"") -> bytes:
    """`pages` pages that all draw `content`. The font is object 4, and `extra` are the objects
    from number 5 on."""
    first = 5 + len(extra)
    kids = b" ".join(b"%d 0 R" % (first + i) for i in range(pages))
    page = (b"<</Type/Page/Parent 2 0 R/MediaBox[" + box + b"]/Resources<</Font<</F1 4 0 R>>" + resources
            + b">>/Contents 3 0 R>>")
    return raw_pdf([b"<</Type/Catalog/Pages 2 0 R" + catalog + b">>",
                    b"<</Type/Pages/Kids[%s]/Count %d>>" % (kids, pages), _stream(content), font, *extra, *[page] * pages])


def _picture_page(filter_name: bytes, data: bytes, side: int) -> bytes:
    """One page covered by one gray picture that says it is side x side pixels."""
    image = (b"<</Type/XObject/Subtype/Image/Width %d/Height %d/ColorSpace/DeviceGray/BitsPerComponent 8/Filter/%s"
             b"/Length %d>>\nstream\n" % (side, side, filter_name, len(data))) + data + b"\nendstream"
    return _pages(b"q 612 0 0 792 0 0 cm /Im0 Do Q\n" + TEXT, image, resources=b"/XObject<</Im0 5 0 R>>")


def make_jpx_bomb(side: int = 16_000) -> bytes:
    """A JPEG 2000 picture: the header declares the size, and the data is one empty packet.
    MuPDF decodes it at full size, whatever size the page is drawn at."""
    codestream = (b"\xff\x4f"  # start; then the size: side x side, one tile, one 8-bit gray channel
                  + b"\xff\x51" + struct.pack(">HHIIIIIIIIHBBB", 41, 0, side, side, 0, 0, side, side, 0, 0, 1, 7, 1, 1)
                  + b"\xff\x52" + struct.pack(">HBBHBBBBBB", 12, 0, 0, 1, 0, 0, 4, 4, 0, 1)  # coding style
                  + b"\xff\x5c" + struct.pack(">HBB", 4, 0x40, 0x40)                          # quantization
                  + b"\xff\x90" + struct.pack(">HHIBB", 10, 0, 0, 0, 1)                       # the only tile
                  + b"\xff\x93\x00\xff\xd9")                                                   # its data; the end
    return _picture_page(b"JPXDecode", codestream, side)


def make_jpeg_bomb(side: int = 60_000) -> bytes:
    """A progressive JPEG with almost no data. libjpeg keeps the whole picture while it reads
    one of these, 7 GB at 60,000 x 60,000, even to draw it small."""
    jpeg = (b"\xff\xd8"
            + b"\xff\xdb\x00\x43\x00" + b"\x01" * 64                                      # quantization table
            + b"\xff\xc2" + struct.pack(">HBHHBBBB", 11, 8, side, side, 1, 1, 0x11, 0)      # progressive, gray
            + b"\xff\xc4" + struct.pack(">HB", 20, 0) + b"\x01" + b"\x00" * 15 + b"\x00"       # one Huffman code
            + b"\xff\xda" + struct.pack(">HBBBBBB", 8, 1, 1, 0, 0, 0, 0)                     # the first scan
            + b"\x00" * 16 + b"\xff\xd9")
    return _picture_page(b"DCTDecode", jpeg, side)


def make_hidden_text_bomb(pages: int = 5, codes: int = 40_000, reps: int = 256) -> bytes:
    """Text in a switched-off layer, so that only the agent's reader sees it, in a font whose
    character map says that the byte "A" means `reps` characters: 51 million characters here."""
    cmap = (b"/CIDInit /ProcSet findresource begin 12 dict begin begincmap /CMapName /X def /CMapType 2 def\n"
            b"1 begincodespacerange <00> <FF> endcodespacerange\n1 beginbfchar <41> <" + b"0041" * reps
            + b"> endbfchar\nendcmap end end\n")
    lines = b"".join(b"BT /F1 1 Tf 20 %d Td (" % (780 - i % 700) + b"A" * 500 + b") Tj ET\n" for i in range(codes // 500))
    return _pages(TEXT + b"/OC /MC0 BDC\n" + lines + b"EMC\n", _stream(cmap), b"<</Type/OCG/Name(hidden)>>",
                  resources=b"/Properties<</MC0 6 0 R>>", font=HELVETICA[:-2] + b"/ToUnicode 5 0 R>>", pages=pages,
                  catalog=b"/OCProperties<</OCGs[6 0 R]/D<</OFF[6 0 R]/Order[6 0 R]>>>>")


def make_long_string_pdf(length: int = 3_000_000) -> bytes:
    """One text string of 3,000,000 characters, in type too small to see."""
    return _pages(b"BT /F1 0.001 Tf 20 700 Td (" + b"A" * length + b") Tj ET\n" + TEXT)


def make_stalling_pdf(groups: int = 400, pages: int = 5) -> bytes:
    """Each page draws one knockout transparency group 400 times over. MuPDF stays in one call
    for over a minute, and Python cannot interrupt it."""
    drawing = b"/G0 gs 0.2 0.5 0.9 rg 0 0 1030 1030 re f 0.9 0.5 0.1 rg 100 100 800 800 re f\n"
    group = (b"<</Type/XObject/Subtype/Form/BBox[0 0 1030 1030]/Group<</S/Transparency/I true/K true/CS/DeviceRGB>>"
             b"/Resources<</ExtGState<</G0<</ca 0.5/BM/Multiply>>>>>>/Length %d>>\nstream\n" % len(drawing)
             + drawing + b"\nendstream")
    return _pages(b"/G1 gs\n" + b"/Fm0 Do\n" * groups + TEXT, group, pages=pages, box=b"0 0 1030 1030",
                  resources=b"/XObject<</Fm0 5 0 R>>/ExtGState<</G1<</ca 0.3/BM/Screen>>>>")
