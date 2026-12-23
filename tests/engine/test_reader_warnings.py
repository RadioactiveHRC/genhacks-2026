"""What MuPDF says while it reads a page, and the one place where it says nothing.

In every file here pypdf reads an amount that MuPDF never shows. MuPDF skipped it, or stopped
before it, and warned about that; the engine used to look for two of those warnings only.
"""

import io
import zlib

import pymupdf
import pytest
from PIL import Image

import pdfs
from agents.extract import extract_text
from test_unread_pages import FONTS, FORM, assert_not_passed, stream, text, two_pages, unread
from twoface import page_reading, verify_pdf
from twoface.schema import Verdict

CLEAN = text("$5,000.00")
BAD = text("$9,000.00").replace(b"50 700", b"50 600")  # below it, so that both can be read
HELVETICA = b"/Type/Font/Subtype/Type1/BaseFont/Helvetica"


def page_of(*streams: bytes, resources: bytes = FONTS, extra: dict[int, bytes] | None = None) -> bytes:
    """A page whose /Contents are `streams`: whole objects, numbered from 6."""
    objects = {6 + i: body for i, body in enumerate(streams)}
    data = pdfs.raw_pdf(b"", extra=objects | (extra or {}), page=b"/Contents[" + b" ".join(
        b"%d 0 R" % n for n in objects) + b"]" + resources)
    own = FONTS + b"/Contents 4 0 R"  # raw_pdf's: blanked out, so the xref stays right
    return data.replace(own, b" " * len(own), 1)


def with_length(body: bytes, length: int, extra: bytes = b"") -> bytes:
    return b"<<" + extra + b"/Length %d>>\nstream\n" % length + body + b"\nendstream"


def jpeg_with(comment: bytes) -> bytes:
    """A real picture whose comment segment holds `comment`."""
    out = io.BytesIO()
    Image.new("L", (16, 16), 32).save(out, "JPEG", quality=95)
    data = out.getvalue()
    return data[:2] + b"\xff\xfe" + (len(comment) + 2).to_bytes(2, "big") + comment + data[2:]


def assert_only_the_agent_reads_9000(data: bytes, page: int = 1) -> None:
    assert "$9,000.00" in extract_text(data)[page - 1]
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        assert "$9,000.00" not in doc[page - 1].get_text()
    assert_not_passed(data, page=page)


@pytest.mark.parametrize("spoil", [lambda font: b"XXXX" + font[4:], lambda font: b""],
                         ids=["not a font", "an empty one"])
def test_a_font_program_that_decodes_and_is_not_a_font(tmp_path, spoil):
    """The attack draws $2,400 where the text says $9,400. MuPDF draws a stand-in, which agrees."""
    data = pdfs.build_remap(tmp_path)
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        font = next(f[0] for f in doc[0].get_fonts() if "Remap" in f[3] or "DejaVu" in f[3])
        descriptor = int(doc.xref_get_key(font, "FontDescriptor")[1].split()[0])
        program = int(doc.xref_get_key(descriptor, "FontFile2")[1].split()[0])
        doc.update_stream(program, spoil(doc.xref_stream(program)))
        data = doc.tobytes()
    report = verify_pdf(data)
    assert report.verdict == Verdict.REVIEW and unread(1) in report.summary, report.summary
    assert report.safe_values == {}


def test_text_before_any_font_is_chosen():
    assert_only_the_agent_reads_9000(pdfs.raw_pdf(BAD.replace(b"/F1 12 Tf ", b"") + CLEAN))


def test_a_content_stream_that_is_a_picture():
    """pypdf takes the picture's bytes as they are; the streams around it make them a string."""
    picture = stream(jpeg_with(b")\n" + BAD + b"("), b"/Filter/DCTDecode")
    assert_only_the_agent_reads_9000(page_of(stream(CLEAN + b"("), picture, stream(b") ")))


def test_a_form_whose_name_is_too_long_for_mupdf():
    name = b"N" * 300
    data = page_of(stream(CLEAN + b"/" + name + b" Do"), extra={7: stream(BAD, FORM + FONTS)},
                   resources=b"/Resources<</Font<</F1 5 0 R>>/XObject<</" + name + b" 7 0 R>>>>")
    assert_only_the_agent_reads_9000(data)


@pytest.mark.parametrize("data", [
    pdfs.raw_pdf(CLEAN + b"endstream\n" + BAD),
    pdfs.raw_pdf(zlib.compress(CLEAN + b"endstream\n" + BAD), stream=b"/Filter/FlateDecode"),
    page_of(with_length(CLEAN, len(CLEAN) + 14), stream(BAD)),
], ids=["the word itself", "compressed", "a /Length that runs over it"])
def test_mupdf_stops_at_the_word_endstream(data):
    """It does not warn, and never gets to what comes after. pypdf skips the word."""
    assert_only_the_agent_reads_9000(data)


def test_the_word_is_found_across_two_pieces():
    assert page_reading._holds_end([b"..en", b"dst", b"ream.."])
    assert not page_reading._holds_end([b"endstr", b" eam", b""])


def character_map(code: bytes) -> bytes:
    return (b"begincmap 1 begincodespacerange <00> <ff> endcodespacerange "
            b"1 beginbfchar <35> <00%s> endbfchar\n" % code)


def test_a_length_that_is_too_long_is_not_harmless():
    """MuPDF is given the start of the next object as well. Here that is a second character map,
    which undoes the first for MuPDF alone."""
    first = character_map(b"39")
    data = pdfs.raw_pdf(CLEAN, font=b"<<" + HELVETICA + b"/ToUnicode 6 0 R>>",
                        extra={6: with_length(first, len(first) + 14), 7: stream(character_map(b"35"))})
    assert_only_the_agent_reads_9000(data)


def test_a_compressed_stream_whose_length_is_too_long():
    """The decoder stops where the data ends, so nothing is lost here. It cannot be shown without
    decoding the stream a second time as pypdf would cut it, so it counts as not read."""
    packed = zlib.compress(CLEAN)
    assert_not_passed(page_of(with_length(packed, len(packed) + 14, b"/Filter/FlateDecode")))


@pytest.mark.parametrize("packed", [False, True], ids=["plain", "compressed"])
def test_a_length_that_is_too_short_is_harmless_and_cannot_hide_a_cut(packed):
    """Both readers go on to the first "endstream". A stream cut there is short for both of them,
    and when it is compressed its decoder says so."""
    body = zlib.compress(CLEAN + BAD) if packed else CLEAN + BAD
    kind = b"/Filter/FlateDecode" if packed else b""
    whole = page_of(with_length(body, 10, kind))
    report = verify_pdf(whole)
    assert (report.verdict, len(report.fields)) == (Verdict.PASS, 2), report.summary
    cut = page_of(with_length(body[:len(CLEAN)] + b"\nendstream\n" + body[len(CLEAN):], 10, kind))
    if packed:
        assert_not_passed(cut)
    else:
        assert "$9,000.00" not in extract_text(cut)[0]


def test_a_warning_belongs_to_the_page_it_was_given_on():
    """Page 2 has the fault. Page 1's values stay safe; with the fault on both, neither page's do:
    MuPDF folds a warning it repeats, and that must not make page 2 look clean."""
    fault = b"BT 50 500 Td (x) Tj ET "  # text with no font chosen

    def pages(first: bytes, second: bytes):
        return verify_pdf(pdfs.raw_pdf(first, pages=b"<</Type/Pages/Kids[3 0 R 6 0 R]/Count 2>>", extra={
            6: b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]" + FONTS + b"/Contents 7 0 R>>",
            7: stream(second)}))

    report = pages(CLEAN, fault + BAD)
    assert unread(2) in report.summary and report.safe_values == {"total_due": "$5,000.00"}
    report = pages(fault + CLEAN, fault + BAD)
    assert "Pages 1 and 2 of this file could not be read" in report.summary and report.safe_values == {}


def test_a_warning_while_the_page_is_loaded_counts(monkeypatch):
    """The page is loaded before its text is read, and MuPDF can warn then too."""
    real = pymupdf.Document.__getitem__

    def load(doc, index):
        page = real(doc, index)
        if index == 1:
            pymupdf.mupdf.fz_warn("something is wrong with this page")
        return page

    monkeypatch.setattr(pymupdf.Document, "__getitem__", load)
    assert unread(1) not in assert_not_passed(two_pages(), page=2).summary


def test_a_warning_about_a_font_does_not_depend_on_what_was_read_before():
    """A font written inline is the same font to MuPDF in every document. Left in its store by one,
    it was not loaded again for the next, so there was no warning and the verdict was PASS."""
    data = page_of(stream(CLEAN), resources=b"/Resources<</Font<</F1<</Type/Font>>>>>>")
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        doc[0].get_text()
        for _ in range(2):
            assert_not_passed(data)


def test_a_warning_about_one_page_is_not_blamed_on_a_stream_that_another_shares(monkeypatch):
    real = pymupdf.Document.__getitem__

    def load(doc, index):
        page = real(doc, index)
        if index == 0:
            pymupdf.mupdf.fz_warn("something is wrong with this page")
        return page

    monkeypatch.setattr(pymupdf.Document, "__getitem__", load)
    data = pdfs.raw_pdf(CLEAN, pages=b"<</Type/Pages/Kids[3 0 R 6 0 R]/Count 2>>", extra={
        6: b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]" + FONTS + b"/Contents 4 0 R>>"})
    assert list(assert_not_passed(data).safe_values.values()) == ["$5,000.00"]  # page 2's


def test_a_warning_from_before_the_page_does_not_count(monkeypatch):
    real = page_reading.PageReading.start

    def noisy(reading):
        pymupdf.mupdf.fz_warn("about something else")
        real(reading)

    monkeypatch.setattr(page_reading.PageReading, "start", noisy)
    assert verify_pdf(pdfs.raw_pdf()).verdict == Verdict.PASS
