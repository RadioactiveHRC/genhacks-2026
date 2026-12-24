"""Page previews: a normal page gets what it always got, and no page can make the answer huge."""

import base64

import pymupdf
import pytest
from fastapi.testclient import TestClient

from tests.engine.pdfs import build_noise_pages, build_page_of_size, build_picture_pages
from twoface import api
from twoface.render import MAX_CROP_PIXELS, MAX_PAGE_PIXELS, MAX_SIDE_PIXELS


def test_the_limits_are_the_ones_the_docs_give():
    """docs/API.md ("Page previews") gives these numbers to whoever builds on the API. The
    other tests read them from the code, so they would follow a changed number without a
    word. A change here is a change to the contract: change docs/API.md in the same commit."""
    assert api.RENDER_DPI == 110                      # "A normal page is a PNG at 110 DPI"
    assert MAX_PAGE_PIXELS == 2_500_000               # "more than 2.5 megapixels at 110 DPI"
    assert api.MAX_PREVIEW_BYTES == 1024 * 1024       # "A picture is at most 1 MB"
    assert api.MAX_PAGES * api.MAX_PREVIEW_BYTES == 5 * 1024 * 1024  # "add up to at most 5 MB"
    # Not in the docs, but each one decides what an upload can cost or how a scan looks:
    assert (MAX_CROP_PIXELS, MAX_SIDE_PIXELS, api.PREVIEW_JPEG_QUALITY) == (4_000_000, 30_000, 80)


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setenv("TWOFACE_MOCK", "1")
    api._verify_cache.clear(); api._agent_cache.clear(); api._assets_cache.clear()
    return TestClient(api.app)


def upload(client, data: bytes) -> list[dict]:
    r = client.post("/api/verify", files={"file": ("page.pdf", data, "application/pdf")})
    assert r.status_code == 200, r.text[:200]
    return r.json()["pages"]


def picture(page: dict) -> tuple[str, bytes, pymupdf.Pixmap]:
    """(the data URL's type, the picture's bytes, the picture decoded)."""
    head, b64 = page["image"].split(",", 1)
    data = base64.b64decode(b64)
    kind = {b"\x89PNG": "png", b"\xff\xd8\xff\xe0": "jpeg"}.get(data[:4], "something else")
    assert head == f"data:image/{kind};base64"  # the type it claims is the type it is
    return kind, data, pymupdf.Pixmap(data)


def first_page_as(data: bytes) -> tuple[int, int]:
    """Sizes of a page's 110 DPI preview as (PNG, JPEG), made here without the API."""
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        pix = doc[0].get_pixmap(dpi=api.RENDER_DPI, alpha=False)
        return len(pix.tobytes("png")), len(pix.tobytes("jpeg", jpg_quality=api.PREVIEW_JPEG_QUALITY))


def test_a_normal_page_gets_the_png_it_always_got(client):
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "Total Due: $1,250.00")
    data = doc.tobytes()
    page = upload(client, data)[0]
    kind, sent, _ = picture(page)
    assert kind == "png" and page["dpi"] == 110 and isinstance(page["dpi"], int)
    assert sent == pymupdf.open(stream=data, filetype="pdf")[0].get_pixmap(dpi=110, alpha=False).tobytes("png")


@pytest.mark.parametrize("harsh", [False, True])
def test_five_pages_of_noise_come_back_small(client, harsh):
    """Noise cannot be compressed. Five pages of it, each as big as a preview may be, came
    back as 47 MB of JSON (160 MB with the older, larger cap on pixels), and building that
    answer took several times as much memory. Each picture now fits MAX_PREVIEW_BYTES."""
    r = client.post("/api/verify", files={"file": ("noise.pdf", build_noise_pages(5, harsh=harsh), "application/pdf")})
    assert r.status_code == 200
    pages = r.json()["pages"]
    assert len(pages) == 5
    for page in pages:
        kind, sent, pix = picture(page)
        assert kind == "jpeg" and len(sent) <= api.MAX_PREVIEW_BYTES
        assert page["dpi"] < api.RENDER_DPI
        assert abs(pix.width - page["width"] * page["dpi"] / 72) <= 2  # the DPI it reports is the one it used
    assert len(r.content) <= 5 * api.MAX_PREVIEW_BYTES * 4 / 3 + 64 * 1024  # base64 is 4 bytes for every 3
    assert len(r.content) < 7 * 1024 * 1024  # what docs/API.md promises, in plain numbers


def test_a_page_larger_than_a3_gets_a_preview_of_at_most_two_and_a_half_megapixels(client):
    """docs/API.md gives this number to the web app, so it is written out here, not read from the code."""
    doc = pymupdf.open()
    doc.new_page(width=1440, height=1440).insert_text((72, 72), "Total Due: $1,250.00")  # 20 x 20 inches: 4.8 MP at 110 DPI
    page = upload(client, doc.tobytes())[0]
    kind, _, pix = picture(page)
    assert kind == "png" and 2_000_000 < pix.width * pix.height <= 2_500_000
    assert page["dpi"] == 78 and isinstance(page["dpi"], int)


def test_a_picture_page_under_the_limit_stays_a_png(client):
    data = build_picture_pages()
    png, _ = first_page_as(data)
    assert api.MAX_PREVIEW_BYTES // 2 < png <= api.MAX_PREVIEW_BYTES  # a real test of the limit: it is close
    page = upload(client, data)[0]
    kind, sent, _ = picture(page)
    assert (kind, len(sent), page["dpi"]) == ("png", png, 110)


@pytest.mark.parametrize("over_by", [0, 1])
def test_the_limit_counts_the_last_byte(client, monkeypatch, over_by):
    data = build_picture_pages()
    png, _ = first_page_as(data)
    monkeypatch.setattr(api, "MAX_PREVIEW_BYTES", png - over_by)
    assert picture(upload(client, data)[0])[0] == ("jpeg" if over_by else "png")


def test_a_scan_becomes_a_jpeg_with_all_its_pixels(client, monkeypatch):
    """Grain is what PNG is worst at and JPEG is made for: same pixels, a quarter of the bytes."""
    data = build_picture_pages()
    png, jpeg = first_page_as(data)
    assert jpeg < png / 2
    monkeypatch.setattr(api, "MAX_PREVIEW_BYTES", (png + jpeg) // 2)
    page = upload(client, data)[0]
    kind, sent, pix = picture(page)
    assert (kind, len(sent), page["dpi"]) == ("jpeg", jpeg, 110)
    assert (pix.width, pix.height) == (935, 1210)  # Letter at 110 DPI


def test_a_picture_jpeg_cannot_shrink_enough_gets_fewer_pixels(client, monkeypatch):
    data = build_picture_pages()
    _, jpeg = first_page_as(data)
    monkeypatch.setattr(api, "MAX_PREVIEW_BYTES", jpeg // 3)
    page = upload(client, data)[0]
    kind, sent, pix = picture(page)
    assert kind == "jpeg" and len(sent) <= jpeg // 3
    assert 45 < page["dpi"] < 110 and pix.width < 935  # a third of the bytes: about half the DPI, not a tenth
    assert abs(pix.width - 612 * page["dpi"] / 72) <= 2 and abs(pix.height - 792 * page["dpi"] / 72) <= 2


@pytest.mark.parametrize("limit", [None, 60_000, 2_000, 10])
def test_a_page_is_drawn_once_however_far_its_preview_must_shrink(monkeypatch, limit):
    """Each try at fewer pixels used to draw the page again. The page is drawn under the PDF
    lock, so a page that is slow to draw kept every other upload waiting two or three times
    as long. Now the first picture is scaled."""
    drawn: list[float] = []
    draw = api.render_capped
    monkeypatch.setattr(api, "render_capped", lambda page, dpi, *a, **k: drawn.append(dpi) or draw(page, dpi, *a, **k))
    if limit is not None:
        monkeypatch.setattr(api, "MAX_PREVIEW_BYTES", limit)
    page = api._render_pages(build_noise_pages(1, harsh=True))[0]
    kind, sent, pix = picture(page)
    assert kind == "jpeg" and page["dpi"] < api.RENDER_DPI  # it did have to shrink
    assert len(sent) <= api.MAX_PREVIEW_BYTES or pix.width * pix.height <= 4
    assert drawn == [api.RENDER_DPI]


def test_a_preview_that_shrank_still_shows_the_page_the_right_way_up(monkeypatch):
    """The smaller picture is the first one scaled, so check that it is still the whole page:
    a black band across the top quarter and one down the left quarter, light grain elsewhere."""
    with pymupdf.open(stream=build_picture_pages(), filetype="pdf") as doc:
        page = doc[0]
        page.draw_rect(pymupdf.Rect(0, 0, 612, 792 / 4), color=None, fill=(0, 0, 0))
        page.draw_rect(pymupdf.Rect(0, 0, 612 / 4, 792), color=None, fill=(0, 0, 0))
        data = doc.tobytes()
    _, jpeg = first_page_as(data)
    monkeypatch.setattr(api, "MAX_PREVIEW_BYTES", jpeg // 4)
    page = api._render_pages(data)[0]
    kind, sent, pix = picture(page)
    assert kind == "jpeg" and len(sent) <= jpeg // 4 and page["dpi"] < 80
    assert abs(pix.width - 612 * page["dpi"] / 72) <= 2
    assert abs(pix.height - 792 * page["dpi"] / 72) <= 2  # both sides by the same amount

    def brightness(x0: float, y0: float, x1: float, y1: float) -> float:
        box = pymupdf.IRect(int(x0 * pix.width), int(y0 * pix.height), int(x1 * pix.width), int(y1 * pix.height))
        part = pymupdf.Pixmap(pix, pix.width, pix.height, box)  # same size, so this only cuts the box out
        return sum(part.samples) / len(part.samples)

    assert brightness(0.3, 0.02, 0.98, 0.22) < 25    # the band across the top
    assert brightness(0.02, 0.3, 0.22, 0.98) < 25    # the band down the left
    assert 180 < brightness(0.3, 0.3, 0.98, 0.98) < 235  # the grain: light gray


def test_a_limit_no_picture_can_meet_still_ends(monkeypatch):
    monkeypatch.setattr(api, "MAX_PREVIEW_BYTES", 10)  # one pixel is hundreds of bytes
    page = api._render_pages(build_picture_pages())[0]
    kind, _, pix = picture(page)
    assert kind == "jpeg" and pix.width * pix.height <= 4


@pytest.mark.parametrize("width,height", [(1e6, 1e6), (7.7e18, 7.7e18), (2e10, 1), (1, 2e10), (1e9, 2)])
def test_an_absurd_page_gets_a_preview_inside_the_caps(client, width, height):
    """A page 1,000,000 points square was drawn at 1 DPI: 193 megapixels, 552 MB, from a file
    of a few hundred bytes. The strips were worse for their size, or could not be saved at all."""
    page = upload(client, build_page_of_size(width, height, "Total Due: $5.00"))[0]
    kind, _, pix = picture(page)
    assert kind == "png"  # a blank page compresses to almost nothing
    assert pix.width * pix.height <= MAX_PAGE_PIXELS and max(pix.width, pix.height) <= MAX_SIDE_PIXELS
    assert 0 < page["dpi"] < 1 and page["width"] == pytest.approx(width)
