"""Which pages the engine could not read completely.

MuPDF is forgiving. A page object it cannot load becomes an empty page, a content stream that
is missing or damaged becomes less text, and after 100 syntax errors it ignores the rest of a
page. It carries on each time, so the engine found nothing wrong with text it had never seen,
while the agent's reader could still read it, and the answer was PASS. What the engine could
not check is never PASS (verdict.py), so a page is "not read" when:

* its page object cannot be loaded;
* an entry of its /Contents, or an XObject it names, does not lead to a stream;
* one of its content streams (Form XObjects included) does not decode cleanly to its end;
* MuPDF says it gave up on the rest of a content stream;
* a font it names, or a part of one, cannot be loaded or does not decode;
* the file holds more pages than it says it has, so MuPDF never loads the others.
"""

from __future__ import annotations

import pymupdf
from pymupdf import mupdf

from .render import is_mupdf_error

# How much all the content streams of one document may decode to. A flate stream can grow a
# thousandfold, and a form that nothing draws is decoded here and nowhere else.
MAX_DECODED_BYTES = 256 * 1024 * 1024
MAX_PAGE_TREE_NODES = 10_000  # a document of 5 pages has a handful

# MuPDF has no other sign of giving up than its own warning.
_GAVE_UP = "ignoring rest of page"
# A wrong /Length is common in honest files and loses nothing: MuPDF reads on to "endstream".
# A stream that really is cut short also fails in its decoder, which warns separately.
_WRONG_LENGTH = "PDF stream Length incorrect"


# What a font is made of: how its codes become characters, and the program that draws them.
_FONT_PARTS = ("Encoding", "ToUnicode", "DescendantFonts", "CIDToGIDMap", "FontDescriptor",
               "FontFile", "FontFile2", "FontFile3")


def _lost(value: "mupdf.PdfObj") -> bool:
    """A reference that should lead to a dictionary and leads to nothing."""
    return bool(mupdf.pdf_is_indirect(value)) and not mupdf.pdf_is_dict(value)


def _first_visit(value: "mupdf.PdfObj", seen: set[int]) -> bool:
    """False for an object already walked. One that is written inline has no number to go by."""
    number = mupdf.pdf_to_num(value)
    if number in seen:
        return False
    if number:
        seen.add(number)
    return True


class PageReading:
    """The checks for one document. A stream that several pages use is decoded once."""

    def __init__(self, doc: "pymupdf.Document") -> None:
        self._pdf = mupdf.pdf_document_from_fz_document(doc.this)
        self._decoded: dict[int, bool] = {}
        self._left = MAX_DECODED_BYTES

    def start(self) -> None:
        """Call before a page's text is read: forget the warnings of everything before it."""
        pymupdf.TOOLS.mupdf_warnings()

    def complete(self, page: "pymupdf.Page") -> bool:
        """Call after the page's text has been read. False: some of the page was not read."""
        if _GAVE_UP in pymupdf.TOOLS.mupdf_warnings():
            return False
        try:
            obj = mupdf.pdf_lookup_page_obj(self._pdf, page.number)
            return bool(mupdf.pdf_is_dict(obj)) and self._contents(obj) and self._resources(obj)
        except Exception as exc:
            if is_mupdf_error(exc):  # MuPDF gives up on a broken object the first time it meets it
                return False
            raise

    def uncounted_pages(self, counted: int) -> int:
        """How many pages the page tree holds beyond the `counted` ones MuPDF goes by. MuPDF
        believes the tree's /Count; other readers walk /Kids and find every page."""
        root = mupdf.pdf_dict_gets(mupdf.pdf_trailer(self._pdf), "Root")
        todo, walked, leaves, met = [mupdf.pdf_dict_gets(root, "Pages")], set(), set(), 1
        while todo:
            node = todo.pop()
            number = mupdf.pdf_to_num(node)
            kids = mupdf.pdf_dict_gets(node, "Kids")
            if mupdf.pdf_is_array(kids):
                if number in walked:  # a tree that loops is walked once
                    continue
                walked.add(number)
                met += mupdf.pdf_array_len(kids)
                if met > MAX_PAGE_TREE_NODES:
                    return max(1, len(leaves) - counted)  # cannot tell, so do not call it all read
                todo += [mupdf.pdf_array_get(kids, i) for i in range(mupdf.pdf_array_len(kids))]
            elif mupdf.pdf_is_dict(node) and mupdf.pdf_to_name(mupdf.pdf_dict_gets(node, "Type")) != "Pages":
                leaves.add(number)
        return max(0, len(leaves) - counted)

    def _contents(self, page_obj: "mupdf.PdfObj") -> bool:
        contents = mupdf.pdf_dict_gets(page_obj, "Contents")
        if mupdf.pdf_is_array(contents):
            entries = (mupdf.pdf_array_get(contents, i) for i in range(mupdf.pdf_array_len(contents)))
        elif not contents.m_internal or (not mupdf.pdf_is_indirect(contents) and mupdf.pdf_is_null(contents)):
            entries = []  # no /Contents: a page that really is blank
        else:
            entries = [contents]
        return all(mupdf.pdf_is_stream(e) and self._decodes(mupdf.pdf_to_num(e)) for e in entries)

    def _resources(self, page_obj: "mupdf.PdfObj") -> bool:
        """The page's fonts and XObjects, and those of its forms: a form is a content stream of
        its own, with text."""
        todo = [mupdf.pdf_dict_get_inheritable(page_obj, pymupdf.PDF_NAME("Resources"))]
        seen: set[int] = set()
        while todo:
            resources = todo.pop()
            if _lost(resources):
                return False
            # A dictionary that many forms share is walked once, not once for each of them.
            if not _first_visit(resources, seen):
                continue
            fonts, xobjects = mupdf.pdf_dict_gets(resources, "Font"), mupdf.pdf_dict_gets(resources, "XObject")
            if _lost(fonts) or _lost(xobjects):
                return False
            if _first_visit(fonts, seen) and not self._fonts(fonts):
                return False
            if not _first_visit(xobjects, seen):
                continue
            for i in range(mupdf.pdf_dict_len(xobjects)):
                xobject = mupdf.pdf_dict_get_val(xobjects, i)
                if not mupdf.pdf_is_stream(xobject):
                    if mupdf.pdf_is_indirect(xobject) or not mupdf.pdf_is_null(xobject):
                        return False  # an XObject is a stream; what this one holds is unknown
                    continue
                if not _first_visit(xobject, seen):
                    continue
                number = mupdf.pdf_to_num(xobject)
                if mupdf.pdf_to_name(mupdf.pdf_dict_gets(xobject, "Subtype")) == "Form":
                    if not self._decodes(number):
                        return False
                    todo.append(mupdf.pdf_dict_gets(xobject, "Resources"))
        return True

    def _fonts(self, fonts: "mupdf.PdfObj") -> bool:
        """MuPDF does not say when it cannot load part of a font. It drops or garbles the text,
        or draws it with a stand-in font, which shows what the text layer says and not what the
        file's own font draws."""
        todo = [mupdf.pdf_dict_get_val(fonts, i) for i in range(mupdf.pdf_dict_len(fonts))]
        seen: set[int] = set()
        while todo:
            font = todo.pop()  # a font, one of its descendants, or a descriptor of either
            if _lost(font):
                return False
            if not _first_visit(font, seen):
                continue
            for key in _FONT_PARTS:
                part = mupdf.pdf_dict_gets(font, key)
                if mupdf.pdf_is_indirect(part) and mupdf.pdf_is_null(part):
                    return False
                if mupdf.pdf_is_stream(part) and not self._decodes(mupdf.pdf_to_num(part)):
                    return False
            descendants = mupdf.pdf_dict_gets(font, "DescendantFonts")
            todo += [mupdf.pdf_array_get(descendants, i) for i in range(mupdf.pdf_array_len(descendants))]
            descriptor = mupdf.pdf_dict_gets(font, "FontDescriptor")
            if mupdf.pdf_is_dict(descriptor):
                todo.append(descriptor)
        return True

    def _decodes(self, number: int) -> bool:
        if number not in self._decoded:
            self._decoded[number] = self._decode(number)
        return self._decoded[number]

    def _decode(self, number: int) -> bool:
        """Run stream `number` through its filters to the end, a buffer at a time, keeping none
        of it. MuPDF does not raise for damaged data: it warns and stops early."""
        pymupdf.TOOLS.mupdf_warnings()
        stream = mupdf.pdf_open_stream_number(self._pdf, number)
        while got := mupdf.fz_skip(stream, 1 << 16):
            self._left -= got
            if self._left < 0:
                return False
        complaints = [line for line in pymupdf.TOOLS.mupdf_warnings().splitlines()
                      if line != _WRONG_LENGTH and not line.startswith("... repeated")]
        if not complaints:
            return True
        # A stream of no bytes at all has nothing to lose, whatever its filter says about it.
        return not mupdf.fz_skip(mupdf.pdf_open_raw_stream_number(self._pdf, number), 1)
