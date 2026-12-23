"""How page_reading.py walks a file: once over what is shared, and never past an error of our own."""

import pymupdf
import pytest

import pdfs
from test_unread_pages import FONTS, FORM, assert_not_passed, stream, text
from twoface import page_reading, verify_pdf
from twoface.schema import Verdict

CLEAN = text("$5,000.00")


# ---- What is shared is looked at once. The answer would be the same, and the time would not be.

def count(monkeypatch, name: str, matches) -> list:
    """The calls of MuPDF's `name` whose arguments `matches`."""
    calls, real = [], getattr(page_reading.mupdf, name)

    def noted(*args):
        if matches(*args):
            calls.append(args)
        return real(*args)

    monkeypatch.setattr(page_reading.mupdf, name, noted)
    return calls


def walk(data: bytes) -> bool:
    """The walk alone, on page 1 of a file: PyMuPDF calls some of the same functions itself."""
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        reading, page = page_reading.PageReading(doc), doc[0]
        return reading.may_be_read(page) and reading.complete()


def number_is(number: int):
    return lambda obj, *rest: page_reading.mupdf.pdf_to_num(obj) == number


def forms(n: int, resources: bytes, extra: dict[int, bytes]) -> bytes:
    """A page with `n` forms (from object 20 on) that all have `resources`."""
    names = b"".join(b"/X%d %d 0 R" % (i, 20 + i) for i in range(n))
    gap = {i: b"null" for i in range(max(extra) + 1, 20)}
    data = pdfs.raw_pdf(CLEAN, page=b"/Resources<</Font<</F1 5 0 R>>/XObject<<" + names + b">>>>", extra={
        **extra, **gap, **{20 + i: stream(b" ", FORM + b"/Resources" + resources) for i in range(n)}})
    return data.replace(FONTS + b"/Contents", b" " * len(FONTS) + b"/Contents", 1)


def test_resources_that_forms_share_are_walked_once(monkeypatch):
    calls = count(monkeypatch, "pdf_dict_gets", lambda obj, key: key == "XObject" and number_is(6)(obj))
    assert walk(forms(10, b" 6 0 R", {6: b"<<>>"}))
    assert len(calls) == 1


@pytest.mark.parametrize("resources, shared", [
    (b"<</Font 6 0 R>>", b"<</F1 5 0 R>>"), (b"<</XObject 6 0 R>>", b"<</A 7 0 R>>"),
], ids=["fonts", "XObjects"])
def test_a_dictionary_that_forms_share_is_walked_once(monkeypatch, resources, shared):
    calls = count(monkeypatch, "pdf_dict_get_val", number_is(6))
    assert walk(forms(10, resources, {6: shared, 7: stream(b" ", FORM)}))
    assert len(calls) == 1


def test_an_xobject_with_many_names_is_walked_once(monkeypatch):
    calls = count(monkeypatch, "pdf_dict_gets", lambda obj, key: key == "Subtype2" and number_is(7)(obj))
    names = b"".join(b"/A%d 7 0 R" % i for i in range(10))
    data = forms(1, b"<</XObject<<" + names + b">>>>", {7: stream(b" ", FORM), 6: b"null"})
    assert walk(data)
    assert len(calls) == 1


def test_a_font_with_many_names_is_walked_once(monkeypatch):
    calls = count(monkeypatch, "pdf_dict_gets", lambda obj, key: key == "ToUnicode" and number_is(5)(obj))
    names = b"".join(b"/F%d 5 0 R" % i for i in range(2, 12))
    data = pdfs.raw_pdf(CLEAN, page=b"/Resources<</Font<</F1 5 0 R" + names + b">>>>")
    assert walk(data.replace(FONTS + b"/Contents", b" " * len(FONTS) + b"/Contents", 1))
    assert len(calls) == 1


def test_a_font_that_is_its_own_descendant():
    """The walk ends. (MuPDF refuses the font.)"""
    font = b"<</Type/Font/Subtype/Type0/BaseFont/X/Encoding/Identity-H/DescendantFonts[5 0 R]>>"
    assert_not_passed(pdfs.raw_pdf(CLEAN, font=font))


def test_a_stream_that_pages_share_is_decoded_once(monkeypatch):
    calls = count(monkeypatch, "pdf_open_stream_number", lambda pdf, number: number == 4)
    data = pdfs.raw_pdf(CLEAN, pages=b"<</Type/Pages/Kids[3 0 R 6 0 R]/Count 2>>", extra={
        6: b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]" + FONTS + b"/Contents 4 0 R>>"})
    assert verify_pdf(data).verdict == Verdict.PASS
    assert len(calls) == 1


# ---- Errors that are not MuPDF's are ours, and must not look like a fault in the file.

@pytest.mark.parametrize("name", ["pdf_open_stream_number", "pdf_dict_get_inheritable", "pdf_lookup_page_obj"])
def test_an_error_of_our_own_is_raised(monkeypatch, name):
    def broken(*args):
        raise ZeroDivisionError("a bug")

    with pymupdf.open(stream=pdfs.raw_pdf(CLEAN), filetype="pdf") as doc:
        reading, page = page_reading.PageReading(doc), doc[0]
        monkeypatch.setattr(page_reading.mupdf, name, broken)
        with pytest.raises(ZeroDivisionError):
            reading.may_be_read(page)
        if name == "pdf_lookup_page_obj":  # the two other places that ask for a page
            with pytest.raises(ZeroDivisionError):
                reading.unread_in_tree(1)
            with pytest.raises(ZeroDivisionError):
                page_reading.PageReading(doc)


def test_a_page_whose_walk_mupdf_ends_is_not_read(monkeypatch):
    """What else the page is made of is then not known, a costly stream included."""
    def give_up(*args):
        raise pymupdf.mupdf.FzErrorFormat("object is broken")

    monkeypatch.setattr(page_reading.PageReading, "_resources", give_up)
    assert assert_not_passed(pdfs.raw_pdf(CLEAN)).fields == []


def test_a_warning_from_the_walk_is_the_page_s_and_not_the_next_stream_s():
    """Blamed on the stream, it would make every other page that uses the stream unread too."""
    with pymupdf.open(stream=pdfs.raw_pdf(CLEAN), filetype="pdf") as doc:
        reading = page_reading.PageReading(doc)
        reading.start()
        pymupdf.mupdf.fz_warn("an object the walk came across")
        assert reading._decodes(pymupdf.mupdf.pdf_new_indirect(reading._pdf, 4, 0))
        assert "an object the walk came across" in reading._heard and not reading.complete()
