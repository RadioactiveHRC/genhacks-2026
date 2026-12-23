"""A page the engine could not read completely is never PASS.

MuPDF hands back an empty or shortened page for a broken object and carries on. The engine
then found nothing wrong with what it had not seen, and the agent's reader could still see it.
Every file here is written by hand or damaged byte by byte when the test runs. Pages that only
the page tree shows are in test_page_tree.py.
"""

import zlib

import pymupdf
import pytest

import pdfs
from agents.extract import extract_text
from twoface import page_reading, verify_pdf
from twoface.schema import FieldResult, FieldStatus, Verdict
from twoface.verdict import decide
from twoface.wrapper import TwoFaceBlocked, guard

FONTS = b"/Resources<</Font<</F1 5 0 R>>>>"


def text(*amounts: str) -> bytes:
    return b"".join(b"BT /F1 12 Tf 50 %d Td (Total Due: %s) Tj ET\n" % (700 - 20 * i, a.encode())
                    for i, a in enumerate(amounts))


def stream(body: bytes, extra: bytes = b"") -> bytes:
    return b"<<" + extra + b"/Length %d>>\nstream\n" % len(body) + body + b"\nendstream"


def two_pages() -> bytes:
    """Page 1 says $5,000.00 (objects 3 and 4), page 2 says $9,000.00 (objects 6 and 7)."""
    return pdfs.raw_pdf(text("$5,000.00"), pages=b"<</Type/Pages/Kids[3 0 R 6 0 R]/Count 2>>",
                        extra={6: b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]" + FONTS + b"/Contents 7 0 R>>",
                               7: stream(text("$9,000.00"))})


FORM = b"/Type/XObject/Subtype/Form/BBox[0 0 612 792]"


def with_form(form: bytes | None = None, inner: bytes = b"") -> bytes:
    """A page whose text is all in a Form XObject (object 6), named by the resources in object 7.
    `inner` is object 8, a form the first one can draw as /In."""
    form = form or stream(text("$9,000.00"), FORM + FONTS)
    extra = {6: form, 7: b"<</Font<</F1 5 0 R>>/XObject<</Fm 6 0 R>>>>"} | ({8: inner} if inner else {})
    data = pdfs.raw_pdf(b"/Fm Do", extra=extra)
    old = FONTS + b"/Contents"
    new = b"/Resources 7 0 R".ljust(len(FONTS)) + b"/Contents"  # same length: the xref stays right
    assert data.count(old) == 1
    return data.replace(old, new)


def break_header(data: bytes, number: int) -> bytes:
    """Object `number` can no longer be loaded: "N 0 obj" becomes "N 0 xxx"."""
    old = b"\n%d 0 obj" % number
    assert data.count(old) == 1
    return data.replace(old, b"\n%d 0 xxx" % number)


def flate_page(spoil) -> bytes:
    """A page of twelve amounts in a compressed stream, after `spoil` has had the stream."""
    packed = zlib.compress(text(*(f"${1000 + 137 * i:,}.00" for i in range(12))))
    return pdfs.raw_pdf(spoil(packed), stream=b"/Filter/FlateDecode")


def damaged(percent: int):
    def spoil(packed: bytes) -> bytes:
        at = len(packed) * percent // 100
        return packed[:at] + b"!!~~!!zz" + packed[at + 8:]
    return spoil


def cut(percent: int):
    def spoil(packed: bytes) -> bytes:
        at = len(packed) * percent // 100
        return packed[:at] + b" " * (len(packed) - at)
    return spoil


def unread(number: int) -> str:
    return f"Page {number} of this file could not be read completely, so it was not fully checked."


def assert_not_passed(data: bytes, page: int = 1):
    report = verify_pdf(data)
    assert report.verdict == Verdict.REVIEW, report.summary
    assert unread(page) in report.summary
    assert report.risk >= 60
    return report


def test_the_whole_files_pass():
    """The controls: what the broken files below are before they are broken."""
    for data in (pdfs.raw_pdf(), two_pages(), with_form(), flate_page(lambda packed: packed)):
        report = verify_pdf(data)
        assert report.verdict == Verdict.PASS, report.summary


def test_a_page_that_cannot_be_loaded():
    data = break_header(pdfs.raw_pdf(), 3)
    assert "$5.00" in extract_text(data)[0]  # the agent still reads it
    report = assert_not_passed(data)
    assert report.fields == []


def test_the_second_page_cannot_be_loaded():
    data = break_header(two_pages(), 6)
    assert "$9,000.00" in extract_text(data)[1]
    report = assert_not_passed(data, page=2)
    assert unread(1) not in report.summary
    assert report.safe_values == {"total_due": "$5,000.00"}  # page 1 was read, and is what it was


@pytest.mark.parametrize("data", [
    break_header(pdfs.raw_pdf(), 4),
    pdfs.raw_pdf().replace(b"/Contents 4 0 R", b"/Contents 9 0 R"),
    pdfs.raw_pdf().replace(b"/Contents 4 0 R", b"/Contents 5 0 R"),
    pdfs.raw_pdf().replace(b"/Contents 4 0 R", b"/Contents [null]"),
    two_pages().replace(b"/Contents 4 0 R>>", b"/Contents[4 0 R 99 0 R]>>"),
], ids=["the content stream cannot be loaded", "no such object", "not a stream", "null in the list",
        "the second of the list is missing"])
def test_contents_that_lead_to_no_stream(data):
    assert_not_passed(data)


@pytest.mark.parametrize("spoil", [damaged(0), damaged(10), damaged(40), cut(0), cut(10), cut(40),
                                   lambda packed: packed[:-4] + bytes(4), lambda packed: packed[:-4]],
                         ids=["damaged at 0%", "damaged at 10%", "damaged at 40%", "cut at 0%", "cut at 10%",
                              "cut at 40%", "wrong checksum", "no checksum"])
def test_a_content_stream_that_does_not_decode_to_its_end(spoil):
    assert_not_passed(flate_page(spoil))


def test_a_filter_nobody_knows():
    assert_not_passed(pdfs.raw_pdf(stream=b"/Filter/FlateDecodX"))


@pytest.mark.parametrize("number", [6, 7], ids=["the form", "the resources that name it"])
def test_a_form_that_cannot_be_loaded(number):
    data = break_header(with_form(), number)
    assert "$9,000.00" in extract_text(data)[0]
    assert_not_passed(data)


def test_a_form_that_is_not_there():
    assert_not_passed(with_form().replace(b"/Fm 6 0 R", b"/Fm 9 0 R"))


def test_a_form_inside_a_form_is_read_too():
    outer = stream(b"/In Do", FORM + b"/Resources<</XObject<</In 8 0 R>>>>")
    packed = zlib.compress(text("$9,000.00"))
    whole = with_form(outer, stream(packed, FORM + FONTS + b"/Filter/FlateDecode"))
    assert verify_pdf(whole).verdict == Verdict.PASS
    assert_not_passed(with_form(outer, stream(packed[:20], FORM + FONTS + b"/Filter/FlateDecode")))


def resources(entry: bytes) -> bytes:
    """A page whose resources are `entry` alone."""
    old, new = FONTS + b"/Contents", (b"/Resources<<" + entry + b">>").ljust(len(FONTS)) + b"/Contents"
    assert len(new) == len(old)  # the xref stays right
    return pdfs.raw_pdf().replace(old, new)


@pytest.mark.parametrize("entry", [b"/Font 9 0 R", b"/XObject 9 0 R"], ids=["fonts", "XObjects"])
def test_a_resource_dictionary_that_is_not_there(entry):
    assert_not_passed(resources(entry))


def test_a_form_in_resources_the_page_inherits():
    """The resources are on the page tree, which the page takes them from."""
    pages = b"<</Type/Pages/Kids[3 0 R]/Count 1/Resources<</Font<</F1 5 0 R>>/XObject<</Fm 6 0 R>>>>>>"
    form = stream(b"notzlib", FORM + FONTS + b"/Filter/FlateDecode")
    data = pdfs.raw_pdf(b"/Fm Do", pages=pages, extra={6: form})
    old = FONTS + b"/Contents"
    assert data.count(old) == 1
    assert_not_passed(data.replace(old, b" " * len(FONTS) + b"/Contents"))


def with_xobject(subtype: bytes) -> bytes:
    return with_form(stream(text("$9,000.00"), b"/Type/XObject/BBox[0 0 612 792]" + subtype + FONTS))


@pytest.mark.parametrize("subtype", [b"/Subtype/Forn", b"/Subtype/PS", b"/Subtype/Form/Subtype2/PS"],
                         ids=["an unknown subtype", "PostScript", "a form marked PostScript"])
def test_an_xobject_mupdf_skips(subtype):
    """MuPDF leaves its text out; pypdf reads the text of every XObject that is not a picture."""
    data = with_xobject(subtype)
    assert "$9,000.00" in extract_text(data)[0]
    assert assert_not_passed(data).fields == []


def test_an_xobject_with_no_subtype():
    assert_not_passed(with_xobject(b""))


def inline_image(width: int) -> bytes:
    """A picture written into the page's content, `width` grey pixels of which three are there."""
    return b"q BI /W %d /H 1 /BPC 8 /CS /G ID abc EI Q\n" % width + text("$9,000.00")


def test_an_inline_image_that_swallows_the_text():
    data = pdfs.raw_pdf(inline_image(5000))
    assert "$9,000.00" in extract_text(data)[0]
    assert assert_not_passed(data).fields == []
    whole = verify_pdf(pdfs.raw_pdf(inline_image(3)))
    assert (whole.verdict, len(whole.fields)) == (Verdict.PASS, 1), whole.summary


# Written out, not taken from page_reading: a part dropped there must fail here.
@pytest.mark.parametrize("key", ["Encoding", "ToUnicode", "DescendantFonts", "CIDToGIDMap", "FontDescriptor",
                                 "FontFile", "FontFile2", "FontFile3"])
def test_every_part_of_a_font_is_looked_for(key):
    part = b"/%s 9 0 R" % key.encode()
    if key.startswith("FontFile"):
        data = pdfs.raw_pdf(font=b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica/FontDescriptor 6 0 R>>",
                            extra={6: b"<</Type/FontDescriptor/FontName/Helvetica/Flags 32" + part + b">>"})
    else:
        data = pdfs.raw_pdf(font=b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica" + part + b">>")
    assert_not_passed(data)


def encoded(encoding: bytes) -> bytes:
    """A page in a font whose encoding (object 6) names its glyphs in objects 7 and 8."""
    return pdfs.raw_pdf(font=b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica/Encoding 6 0 R>>",
                        extra={6: b"<</Type/Encoding" + encoding + b">>", 7: b"[57 /two]", 8: b"/two"})


@pytest.mark.parametrize("encoding, number", [
    (b"/Differences 7 0 R", 7), (b"/BaseEncoding 8 0 R", 8), (b"/Differences[57 8 0 R]", 8),
], ids=["the list of differences", "the base encoding", "a name in the list"])
def test_an_encoding_written_with_an_object_that_cannot_be_loaded(encoding, number):
    """The code for 9 is drawn as 2. Without that, MuPDF draws what the text layer says."""
    assert_not_passed(break_header(encoded(encoding), number))


@pytest.mark.parametrize("font", [
    b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica/Encoding<</Differences 6 0 R>>>>",
    b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica/DescendantFonts 6 0 R>>",
], ids=["differences", "descendants"])
def test_an_array_in_a_font_has_a_limit(monkeypatch, font):
    """Reading an array costs memory for each entry, so what is past the limit is not read."""
    data = pdfs.raw_pdf(font=font, extra={6: b"[" + b"57 " * 20 + b"]"})
    assert verify_pdf(data).verdict == Verdict.PASS
    monkeypatch.setattr(page_reading, "MAX_FONT_ENTRIES", 19)
    assert_not_passed(data)


def test_a_page_mupdf_gives_up_on():
    """After 100 syntax errors MuPDF ignores the rest of the stream, which decodes perfectly."""
    data = pdfs.raw_pdf(b"zz " * 300 + pdfs.RAW_TEXT)
    assert "$5.00" in extract_text(data)[0]
    report = assert_not_passed(data)
    assert report.fields == []
    # A single one is enough: which text it cost cannot be told from the warning.
    assert len(assert_not_passed(pdfs.raw_pdf(b"zz " + pdfs.RAW_TEXT)).fields) == 1


def test_a_page_the_file_does_not_count():
    """MuPDF goes by /Count and never loads page 2; pypdf walks the page tree and reads it."""
    data = two_pages().replace(b"/Count 2", b"/Count 1")
    assert "$9,000.00" in extract_text(data)[1]
    report = assert_not_passed(data, page=2)
    assert len(report.pages) == 1


def composite_font_page() -> tuple[bytes, dict[str, int]]:
    """"Total Due: $9,000.00" in an embedded composite (Type0) font, and the objects it is made of."""
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 100), "Total Due: $9,000.00", fontname="F0", fontfile=str(pdfs.FONT))
    data = doc.tobytes(deflate=True, no_new_id=True)
    doc.close()
    with pymupdf.open(stream=data, filetype="pdf") as made:
        font = made[0].get_fonts()[0][0]
        number = lambda key: int(made.xref_get_key(font, key)[1].strip("[]").split()[0])
        return data, {"font": font, "character map": number("ToUnicode"), "descendant": number("DescendantFonts")}


@pytest.mark.parametrize("part", ["font", "character map", "descendant"])
def test_a_font_that_cannot_be_loaded(part):
    """MuPDF drops or garbles the text, and pypdf still reads it."""
    data, objects = composite_font_page()
    assert verify_pdf(data).verdict == Verdict.PASS
    broken = break_header(data, objects[part])
    assert "$9,000.00" in extract_text(broken)[0]
    assert_not_passed(broken)


@pytest.mark.parametrize("key", ["FontDescriptor", "FontFile2"])
def test_a_font_program_that_cannot_be_loaded(tmp_path, key):
    """The attack draws $2,400 through a font of its own while the text says $9,400. Without the
    font MuPDF draws the text with a stand-in, sees $9,400, and the two seem to agree."""
    data = pdfs.build_remap(tmp_path)
    assert verify_pdf(data).verdict == Verdict.BLOCK
    with pymupdf.open(stream=data, filetype="pdf") as made:
        font = next(f[0] for f in made[0].get_fonts() if "Remap" in f[3] or "DejaVu" in f[3])
        number = int(made.xref_get_key(font, "FontDescriptor")[1].split()[0])
        if key == "FontFile2":
            number = int(made.xref_get_key(number, key)[1].split()[0])
    broken = break_header(data, number)
    assert "$9,400.00" in extract_text(broken)[0]
    report = verify_pdf(broken)
    assert report.verdict != Verdict.PASS and unread(1) in report.summary, report.summary


def test_a_damaged_character_map():
    data, objects = composite_font_page()
    at = data.index(b"stream", data.index(b"\n%d 0 obj" % objects["character map"])) + 20
    assert_not_passed(data[:at] + b"!!~~!!zz" + data[at + 8:])


@pytest.mark.parametrize("data", [
    pdfs.raw_pdf().replace(b"/Length %d>>" % len(pdfs.RAW_TEXT), b"/Length 10>>"),
    pdfs.raw_pdf().replace(b"/Length %d>>" % len(pdfs.RAW_TEXT), b"/Length %d>>" % (len(pdfs.RAW_TEXT) + 1)),
    pdfs.raw_pdf(b"", stream=b"/Filter/FlateDecode"),
    pdfs.raw_pdf().replace(b"/Contents 4 0 R", b"/Contents []     "),
    pdfs.raw_pdf().replace(b"/Contents 4 0 R", b"/Contents null   "),
    pdfs.raw_pdf().replace(b"/Contents 4 0 R", b"/Contents[4 0 R]"),
], ids=["length too small", "length too large", "an empty stream that names a filter", "no content streams",
        "contents null", "contents in a list"])
def test_honest_oddities_are_still_read(data):
    assert data != pdfs.raw_pdf()  # the replacement found its place
    report = verify_pdf(data)
    assert report.verdict == Verdict.PASS, report.summary


def test_decoding_has_a_limit_per_document(monkeypatch):
    """What could not be decoded within it was not checked. The limit is over all the pages:
    each of these two is within it, and the second is what passes it."""
    monkeypatch.setattr(page_reading, "MAX_DECODED_BYTES", len(text("$5,000.00")) + len(text("$9,000.00")) - 1)
    report = assert_not_passed(two_pages(), page=2)
    assert unread(1) not in report.summary
    assert [f.agent_reads for f in report.fields] == ["$5,000.00"]  # page 2 is not even read: it could cost as much again


def test_only_the_wrong_length_warning_is_let_through(monkeypatch):
    """MuPDF folds a warning it has just given into "... repeated". That line is not one more."""
    monkeypatch.setattr(pymupdf.TOOLS, "mupdf_warnings",
                        lambda: "PDF stream Length incorrect\n... repeated 2 times...")
    assert verify_pdf(pdfs.raw_pdf()).verdict == Verdict.PASS


def test_an_error_from_mupdf_leaves_the_page_unread(monkeypatch):
    def give_up(*args):
        raise pymupdf.mupdf.FzErrorFormat("object is broken")

    monkeypatch.setattr(page_reading.mupdf, "pdf_open_stream_number", give_up)
    assert_not_passed(pdfs.raw_pdf())


def test_a_block_stays_a_block_and_says_which_page_was_not_read():
    doc = pymupdf.open(stream=pdfs.build(pdfs.invisible), filetype="pdf")
    doc.insert_pdf(pymupdf.open(stream=pdfs.raw_pdf(), filetype="pdf"))
    data = doc.tobytes()
    doc.close()
    with pymupdf.open(stream=data, filetype="pdf") as made:
        second = made[1].get_contents()[0]
    report = verify_pdf(break_header(data, second))
    assert report.verdict == Verdict.BLOCK, report.summary
    assert report.summary.endswith(unread(2))


@pytest.mark.parametrize("layers", ["1", "1,2"])
def test_it_is_never_pass_whichever_layers_run(monkeypatch, layers):
    monkeypatch.setenv("TWOFACE_LAYERS", layers)
    assert_not_passed(break_header(pdfs.raw_pdf(), 3))


def test_the_guard_holds_the_action():
    @guard("invoice")
    def pay(invoice):
        return "paid"

    with pytest.raises(TwoFaceBlocked):
        pay(break_header(pdfs.raw_pdf(), 3))


def test_a_value_on_a_page_that_was_not_read_completely_is_not_a_safe_value():
    def match(name: str, page: int) -> FieldResult:
        return FieldResult(id=name, page=page, bbox=(0, 0, 1, 1), kind="amount", label="Total", name=name,
                           agent_reads="$1.00", human_sees="$1.00", status=FieldStatus.MATCH)

    fields = [match("first", 0), match("second", 1)]
    verdict, risk, summary, safe = decide(fields, [], unread_pages=[1])
    assert (verdict, safe) == (Verdict.REVIEW, {"first": "$1.00"})
    assert summary == f"REVIEW: {unread(2)}"
    assert decide(fields, [])[3] == {"first": "$1.00", "second": "$1.00"}


def test_an_unread_page_is_added_to_what_a_review_already_said():
    field = FieldResult(id="a", page=0, bbox=(0, 0, 1, 1), kind="amount", label="Total", name="total",
                        agent_reads="$1.00", human_sees=None, status=FieldStatus.REVIEW)
    before = decide([field], [])
    assert before[0] == Verdict.REVIEW
    after = decide([field], [], unread_pages=[1])
    assert after[2] == f"REVIEW: {unread(2)} {before[2].removeprefix('REVIEW: ')}"


def test_several_pages_are_named_and_very_many_are_counted():
    assert "Pages 1, 2, 3, 4 and 5 of this file could not be read completely, so they were" in decide(
        [], [], unread_pages=range(5))[2]
    assert "900 pages of this file could not be read completely" in decide([], [], unread_pages=range(900))[2]
