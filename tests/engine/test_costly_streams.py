"""A stream that costs far more to decode than its size or its result shows is not decoded.

Reading a page must not take time or memory that the file chooses. Such a page is not read, and a
page that was not read is never PASS.
"""

import subprocess
import sys
import zlib
from pathlib import Path

import pytest

import pdfs
from test_unread_pages import FONTS, FORM, assert_not_passed, stream, text, unread
from twoface import page_reading, verify_pdf
from twoface.schema import Verdict

ROOT = Path(__file__).resolve().parents[2]
CLEAN = text("$5,000.00")
THREE = b"/Filter[/FlateDecode/FlateDecode/ASCIIHexDecode]"


def spaces(blocks: int) -> bytes:
    """`blocks` times 16 MB of spaces, compressed: a block that needs nothing before it, repeated."""
    packer = zlib.compressobj(9)
    first = packer.compress(b" " * (16 << 20)) + packer.flush(zlib.Z_FULL_FLUSH)
    return first + first[2:] * (blocks - 1) + packer.flush()


def with_form(form: bytes, content: bytes = CLEAN, before: bytes = b"") -> bytes:
    """A page with form 6 in its resources. `before` is one more entry, listed ahead of it."""
    resources = b"/Resources<</Font<</F1 5 0 R>>/XObject<<" + before + b"/Fm 6 0 R>>>>"
    data = pdfs.raw_pdf(content, page=resources, extra={6: form})
    return data.replace(FONTS + b"/Contents", b" " * len(FONTS) + b"/Contents", 1)


@pytest.fixture(scope="module")
def bomb() -> bytes:
    """4 GB of spaces in a few kilobytes, and nothing at all once the last filter is done."""
    packed = zlib.compress(spaces(256), 9)
    assert len(packed) < 50_000
    return packed


MEASURE = """
import sys, time
from twoface import verify_pdf
clean, *files = sys.argv[1:]
base = verify_pdf(clean).peak_rss_mb
for name in files:
    start = time.perf_counter()
    report = verify_pdf(name)
    print(report.verdict.value, time.perf_counter() - start, report.peak_rss_mb - base, report.peak_rss_mb)
"""


def test_stacked_filters_cost_no_time_and_no_memory(tmp_path, bomb):
    """In a process of its own, for its peak memory, and because the long list ended the process."""
    bad = with_form(stream(bomb, FORM + THREE))
    drawn = with_form(stream(bomb, FORM + THREE), CLEAN + b"/Fm Do")
    listed = with_form(stream(b"20>", FORM + b"/Filter[" + b"/AHx" * 1_000_000 + b"]"))
    hidden = with_form(stream(bomb, FORM + THREE), before=b"/A 99 0 R")  # a fault to stop the walk early
    names = []
    for i, data in enumerate((pdfs.raw_pdf(CLEAN), bad, drawn, listed, hidden)):
        (tmp_path / f"{i}.pdf").write_bytes(data)
        names.append(str(tmp_path / f"{i}.pdf"))
    run = subprocess.run([sys.executable, "-c", MEASURE, *names], cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert run.returncode == 0, run.stderr[-500:]
    rows = [line.split() for line in run.stdout.splitlines() if line.startswith(("PASS", "REVIEW", "BLOCK"))]
    assert len(rows) == 4
    for verdict, seconds, grown, _peak in rows:
        assert verdict == "REVIEW" and float(seconds) < 1 and float(grown) < 30, rows


@pytest.mark.parametrize("filters", [
    b"[/FlateDecode/FlateDecode]", b"[/FlateDecode/ASCIIHexDecode]", b"[/LZWDecode/FlateDecode]", b"[/Fl/Fl]",
    b"[/RL/A85]", b"/DCTDecode", b"[/AHx/AHx/AHx/AHx/AHx]", b"/NoSuchFilter",
])
def test_filters_that_are_not_run(filters, monkeypatch):
    """Only the last filter may compress, a picture's filter is not for text, and four are plenty."""
    opened = []
    real = page_reading.mupdf.pdf_open_stream_number
    monkeypatch.setattr(page_reading.mupdf, "pdf_open_stream_number", lambda *a: opened.append(a[1]) or real(*a))
    report = assert_not_passed(with_form(stream(b"20>", FORM + b"/Filter" + filters)))
    assert 6 not in opened and report.fields == []


@pytest.mark.parametrize("key", [b"/Filter", b"/F"])
def test_the_short_key_counts_too(key):
    assert_not_passed(with_form(stream(b"20>", FORM + key + b"[/Fl/Fl]")))


@pytest.mark.parametrize("filters, pack", [
    (b"/FlateDecode", zlib.compress), (b"[/FlateDecode]", zlib.compress), (b"/ASCIIHexDecode", lambda b: b.hex().encode() + b">"),
    (b"[/ASCIIHexDecode/FlateDecode]", lambda b: zlib.compress(b).hex().encode() + b">"),
    (b"[/AHx/AHx]", lambda b: (b.hex().encode() + b">").hex().encode() + b">"),
])
def test_the_filters_of_honest_files_are_run(filters, pack):
    """ReportLab writes [/ASCII85Decode /FlateDecode] unless it is told not to."""
    report = verify_pdf(pdfs.raw_pdf(pack(CLEAN), stream=b"/Filter" + filters))
    assert (report.verdict, len(report.fields)) == (Verdict.PASS, 1), report.summary


@pytest.mark.parametrize("font", [
    b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica/Encoding 99 0 R/ToUnicode 6 0 R>>",
    b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica/FontDescriptor<</FontFile 99 0 R/FontFile3 6 0 R>>>>",
], ids=["a character map", "a font program"])
def test_a_fault_in_a_font_does_not_hide_what_comes_after_it(font, monkeypatch):
    read = []
    monkeypatch.setattr("twoface.engine.build_tokens", lambda page: read.append(page) or [])
    assert_not_passed(pdfs.raw_pdf(CLEAN, font=font, extra={6: stream(b"x", b"/Filter[/Fl/Fl]")}))
    assert read == []


def test_only_the_page_that_costs_too_much_is_left_out():
    costly = stream(text("$9,000.00"), b"/Filter[/Fl/Fl]")
    report = assert_not_passed(pdfs.raw_pdf(CLEAN, pages=b"<</Type/Pages/Kids[3 0 R 6 0 R]/Count 2>>", extra={
        6: b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]" + FONTS + b"/Contents 7 0 R>>", 7: costly}), page=2)
    assert unread(1) not in report.summary and len(report.pages) == 2
    assert report.safe_values == {"total_due": "$5,000.00"}


def test_a_costly_stream_that_two_pages_share_keeps_both_out(monkeypatch):
    read = []
    monkeypatch.setattr("twoface.engine.build_tokens", lambda page: read.append(page.number) or [])
    data = pdfs.raw_pdf(b"x", stream=b"/Filter[/Fl/Fl]", pages=b"<</Type/Pages/Kids[3 0 R 6 0 R]/Count 2>>",
                        extra={6: b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]" + FONTS + b"/Contents 4 0 R>>"})
    assert "Pages 1 and 2 of this file could not be read" in verify_pdf(data).summary
    assert read == []
