"""The pixel caps in twoface/render.py: they hold for every page size, and change nothing for a normal one."""

import pymupdf
import pytest

from tests.engine import pdfs
from twoface import layer2_numeric_ocr as layer2
from twoface.engine import verify_pdf
from twoface.render import MAX_CROP_PIXELS, MAX_PAGE_PIXELS, MAX_SIDE_PIXELS, render_capped

PAPER = {"Letter": (612, 792), "A4": (595, 842), "Legal": (612, 1008), "Tabloid": (792, 1224), "A3": (842, 1191)}

# (width, height) in points. PyMuPDF reports these page boxes as the file gives them.
ABSURD = [
    (14_400, 14_400),    # 200 inches: the largest page Acrobat makes
    (1e6, 1e6),          # at 1 DPI still 193 megapixels: this one got a 512 MB container killed
    (1e9, 1e9),
    (7.7e18, 7.7e18),    # about the largest box MuPDF reports
    (2e10, 1),           # a strip: almost no area, but never less than a pixel high
    (1, 2e10),
    (1e9, 2),
    (612, 1e7),
    (3e7, 792),
]


@pytest.mark.parametrize("name", PAPER)
def test_paper_sizes_up_to_a3_keep_their_110_dpi_preview(name):
    doc = pymupdf.open()
    page = doc.new_page(width=PAPER[name][0], height=PAPER[name][1])
    page.insert_text((72, 102), "Total Due: $1,250.00", fontsize=12)
    pix, dpi = render_capped(page, 110, MAX_PAGE_PIXELS)
    assert dpi == 110 and isinstance(dpi, int)
    assert pix.tobytes("png") == page.get_pixmap(dpi=110, alpha=False).tobytes("png")  # byte for byte what it always was


def test_a_normal_crop_is_drawn_exactly_as_before():
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((300, 200), "$4,200.00", fontsize=12)
    clip = pymupdf.Rect(290, 185, 370, 205)
    pix, dpi = render_capped(page, 600, MAX_CROP_PIXELS, clip=clip, gray=True)
    plain = page.get_pixmap(dpi=600, clip=clip, colorspace=pymupdf.csGRAY, alpha=False)
    assert dpi == 600 and pix.n == 1
    assert (pix.width, pix.height, pix.samples) == (plain.width, plain.height, plain.samples)


def test_a_page_right_at_the_cap_stays_under_it_once_its_edges_are_rounded():
    """By its exact size this page is 100 pixels under the cap at 110 DPI. MuPDF rounds each
    edge outward to a whole pixel, and that alone would put the picture over the cap."""
    side = (MAX_PAGE_PIXELS - 100) ** 0.5 * 72 / 110
    doc = pymupdf.open()
    page = doc.new_page(width=side, height=side)
    assert page.rect.width * page.rect.height * (110 / 72) ** 2 < MAX_PAGE_PIXELS
    plain = page.get_pixmap(dpi=110, alpha=False)
    assert plain.width * plain.height > MAX_PAGE_PIXELS  # what the cap by exact area alone would draw
    pix, dpi = render_capped(page, 110, MAX_PAGE_PIXELS)
    assert pix.width * pix.height <= MAX_PAGE_PIXELS and dpi == 109


@pytest.mark.parametrize("width,height", ABSURD)
@pytest.mark.parametrize("cap,gray", [(MAX_PAGE_PIXELS, False), (MAX_CROP_PIXELS, True)])
def test_the_pixel_caps_hold_for_any_page_size(width, height, cap, gray):
    """A whole-number DPI stops at 1, and at 1 DPI a big enough page is still hundreds of
    megapixels. So is a thin enough strip, because MuPDF never draws less than one pixel."""
    doc = pymupdf.open(stream=pdfs.build_page_of_size(width, height), filetype="pdf")
    page = doc[0]
    assert page.rect.width == pytest.approx(width) and page.rect.height == pytest.approx(height)
    pix, dpi = render_capped(page, 110, cap, clip=page.rect if gray else None, gray=gray)
    assert pix.width * pix.height <= cap
    assert min(pix.width, pix.height) >= 1 and max(pix.width, pix.height) <= MAX_SIDE_PIXELS
    assert 0 < dpi < 110
    assert pix.n == (1 if gray else 3)


def test_a_huge_square_page_keeps_its_shape():
    doc = pymupdf.open(stream=pdfs.build_page_of_size(1e6, 1e6), filetype="pdf")
    pix, dpi = render_capped(doc[0], 110, MAX_PAGE_PIXELS)
    assert pix.width == pix.height and pix.width * pix.height > 0.99 * MAX_PAGE_PIXELS  # as many pixels as the cap allows
    assert dpi == pytest.approx(pix.width / 1e6 * 72, rel=0.01)  # and the DPI it reports is the one it used


def test_an_ocr_crop_keeps_its_own_cap_not_the_previews():
    """The cap for a crop (4 megapixels) is higher than the cap for a preview (2.5). A crop of
    3 megapixels must therefore reach Tesseract at full size: drawn at the preview's cap it
    would lose a fifth of its pixels, on exactly the large type that is hard to read small."""
    assert MAX_PAGE_PIXELS < 3_000_000 < MAX_CROP_PIXELS
    doc = pymupdf.open()
    page = doc.new_page(width=1200, height=800)
    clip = pymupdf.Rect(0, 0, 720, 144)  # 10 x 2 inches: 3.0 megapixels at 387 DPI
    img, _ = layer2._prepare(page, clip, dpi=387)
    assert (img.width - 40, img.height - 40) == (3870, 774)  # the white border is 20 pixels a side


def test_giant_type_on_a_giant_page_stays_inside_the_memory_cap():
    """The 600 pt amount of test_engine.py, 500 times bigger. Its crop is the whole page."""
    doc = pymupdf.open(stream=pdfs.build_page_of_size(2e6, 1e6), filetype="pdf")
    page = doc[0]
    page.insert_text((40_000, 700_000), "$42,000.00", fontsize=300_000)
    img, ink = layer2._prepare(page, page.rect, dpi=layer2.SMALL_DPI)
    assert ink  # the digits are still there
    assert img.width * img.height <= 1.1 * MAX_CROP_PIXELS  # 10% slack for the white border


@pytest.mark.parametrize("width,height", [(1e6, 1e6), (2e10, 792)])
def test_a_document_with_an_absurd_page_is_still_checked(width, height):
    report = verify_pdf(pdfs.build_page_of_size(width, height, "Total Due: $1,250.00"))
    assert report.pages[0].width == pytest.approx(width)
    assert [f.agent_reads for f in report.fields] == ["$1,250.00"]
    assert pdfs.mupdf_store_bytes() == 0
