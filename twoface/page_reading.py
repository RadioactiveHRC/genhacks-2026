"""Which pages the engine could not read completely.

MuPDF is forgiving. A page object it cannot load becomes an empty page, a content stream that
is missing or damaged becomes less text, and after 100 syntax errors it ignores the rest of a
page. It carries on each time, so the engine found nothing wrong with text it had never seen,
while the agent's reader could still read it, and the answer was PASS. What the engine could
not check is never PASS (verdict.py), so a page is "not read" when:

* its page object cannot be loaded;
* an entry of its /Contents, or an XObject it names, does not lead to a stream;
* an XObject it names is one MuPDF skips: neither a picture nor a form it draws;
* one of its content streams (Form XObjects included) does not decode cleanly to its end;
* a font it names, or a part of one, cannot be loaded or does not decode;
* one of those streams, as stored or decoded, holds the word "endstream": MuPDF stops there and
  other readers go on, or its /Length is too long and MuPDF was given more than the stream;
* MuPDF gives any warning while the page is loaded, checked and its text is read: it names what
  it skips, cuts short or replaces with a stand-in. Two are let through: a /Length that is too
  short, and what a filter says about a stream of no bytes;
* the page tree holds a page that MuPDF does not load in its place: MuPDF goes by the tree's
  /Count, and other readers walk its /Kids. A tree too big to walk leaves every page unread;
* one of its streams would cost too much to decode (_plain_filters, and the limits below), or
  MuPDF gives up while the page is checked. Such a page is not read or drawn at all, so none of
  its numbers are in the report.

What this cannot see: a fault MuPDF does not warn about, or a file that two readers understand
differently without any fault.
"""

from __future__ import annotations

from typing import Iterable, Iterator

import pymupdf
from pymupdf import mupdf

from .render import free_pdf_cache, is_mupdf_error

# How much all the content streams of one document may decode to. A flate stream can grow a
# thousandfold, and a form that nothing draws is decoded here and nowhere else.
MAX_DECODED_BYTES = 256 * 1024 * 1024
# The filters of a content stream, a character map or a font program. Any other is for pictures.
_TEXT_CODINGS = {"ASCIIHexDecode", "AHx", "ASCII85Decode", "A85", "Crypt"}
_COMPRESSION = {"FlateDecode", "Fl", "LZWDecode", "LZW", "RunLengthDecode", "RL", "BrotliDecode"}
MAX_FILTERS = 4  # for one stream: a real one has one or two
MAX_PAGE_TREE_NODES = 10_000  # entries; a document of 5 pages has a handful
# Entries of the arrays inside fonts, over one document: a real encoding has a few hundred. Each
# one read costs time and memory, and many fonts can share one huge array.
MAX_FONT_ENTRIES = 100_000

# The one warning that can be harmless. When /Length is too short, MuPDF and pypdf both read on to
# the first "endstream", so they hold the same bytes. When it is too long, MuPDF reads over that
# word into the next objects, not always with a warning, and pypdf stops at it: see _decode.
_WRONG_LENGTH = "PDF stream Length incorrect"
_END = b"endstream"

# What a font is made of: how its codes become characters, and the program that draws them.
_FONT_PARTS = ("Encoding", "ToUnicode", "DescendantFonts", "CIDToGIDMap", "FontDescriptor",
               "FontFile", "FontFile2", "FontFile3")


def _gone(value: "mupdf.PdfObj") -> bool:
    """A reference that leads to nothing."""
    return bool(mupdf.pdf_is_indirect(value) and mupdf.pdf_is_null(value))


def _same(one: "mupdf.PdfObj", other: "mupdf.PdfObj") -> bool:
    number = mupdf.pdf_to_num(one)  # 0 for an object written inline, which has only its contents
    return number == mupdf.pdf_to_num(other) and (number != 0 or not mupdf.pdf_objcmp(one, other))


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


def _complaints() -> set[str]:
    """MuPDF's warnings since the last call. It folds one it has just given into "... repeated"."""
    return {line for line in pymupdf.TOOLS.mupdf_warnings().splitlines() if not line.startswith("... repeated")}


def _plain_filters(stream: "mupdf.PdfObj") -> bool:
    """Do the stream's filters cost no more than what comes out of them? What a middle filter
    makes is not seen in what the last one gives, and a few kilobytes can be gigabytes there. So
    one filter may compress, and only as the last: the text codings before it only make the data
    shorter. Each filter is a call inside the one before it, so a very long list of them ends the
    program."""
    filters = mupdf.pdf_dict_geta(stream, pymupdf.PDF_NAME("Filter"), pymupdf.PDF_NAME("F"))
    count = mupdf.pdf_array_len(filters)  # 0 for a single name
    if count > MAX_FILTERS:
        return False
    names = [mupdf.pdf_to_name(mupdf.pdf_array_get(filters, i)) for i in range(count)]
    if not count and not mupdf.pdf_is_null(filters):
        names = [mupdf.pdf_to_name(filters)]
    return set(names[:-1]) <= _TEXT_CODINGS and set(names[-1:]) <= _TEXT_CODINGS | _COMPRESSION


def _chunks(stream: "mupdf.FzStream") -> Iterator[bytes]:
    """What is in a MuPDF stream, a piece at a time: one buffer, however long the stream is."""
    size = 1 << 16
    buffer = mupdf.fz_new_buffer(size)
    _, start = mupdf.ll_fz_buffer_storage(buffer.m_internal)
    view = mupdf.python_memoryview_from_memory(start, size, 0)
    while got := mupdf.ll_fz_read(stream.m_internal, start, size):
        yield bytes(view[:got])


def _holds_end(chunks: Iterable[bytes]) -> bool:
    """Is the word "endstream" anywhere in these pieces, or across two of them?"""
    tail = b""
    for chunk in chunks:
        if _END in tail + chunk:
            return True
        tail = (tail + chunk)[1 - len(_END):]
    return False


class PageReading:
    """The checks for one document. A stream that several pages use is decoded once."""

    def __init__(self, doc: "pymupdf.Document") -> None:
        self._pdf = mupdf.pdf_document_from_fz_document(doc.this)
        self._decoded: dict[int, bool] = {}
        self._costly: set[int] = set()  # streams MuPDF must not be asked to decode
        # About the page being read: what MuPDF warned, and what may_be_read found.
        self._heard: set[str] = set()
        self._whole, self._too_costly = False, False
        self._left = MAX_DECODED_BYTES
        self._entries_left = MAX_FONT_ENTRIES
        self._harmless: set[str] = {_WRONG_LENGTH}  # _decode judges the streams these are about
        try:  # MuPDF reads the page tree with the first page: what it says then is not about that page
            mupdf.pdf_lookup_page_obj(self._pdf, 0)
        except Exception as exc:
            if not is_mupdf_error(exc):
                raise

    def start(self) -> None:
        """Call before a page is loaded: forget the warnings of everything before it, and what
        MuPDF has loaded. It warns about a font when it loads it, and not when it finds the same
        font in its store, where another document can have left it."""
        free_pdf_cache()
        pymupdf.TOOLS.mupdf_warnings()

    def may_be_read(self, page: "pymupdf.Page") -> bool:
        """Call when the page is loaded and before anything reads or draws it: checks everything
        the page is made of. False: one of its streams costs more to decode than a check may
        spend, so MuPDF must not be asked for this page at all. It was not read, then."""
        self._heard, self._too_costly = _complaints(), False
        try:
            obj = mupdf.pdf_lookup_page_obj(self._pdf, page.number)
            self._whole = bool(mupdf.pdf_is_dict(obj)) and self._contents(obj) & self._resources(obj)
        except Exception as exc:
            if not is_mupdf_error(exc):
                raise
            self._whole, self._too_costly = False, True  # what else it holds was not looked at
        self._heard |= _complaints()
        return not self._too_costly

    def complete(self) -> bool:
        """Call after the page's text has been read, and before anything else is done with it.
        False: some of the page was not read. Any warning since start() counts. MuPDF has
        hundreds, a list of the bad ones is never finished, and honest files give none here."""
        self._heard |= _complaints()
        return self._whole and not self._heard - self._harmless

    def unread_in_tree(self, counted: int) -> list[int]:
        """The pages MuPDF did not load, numbered by their place in the page tree (from 0).
        `counted` is how many pages MuPDF says there are. It goes by /Count; other readers walk
        /Kids and read every entry. So the file's page n is the n-th entry, and it was not read
        when MuPDF counts fewer pages, or loads something else as its page n."""
        try:
            entries = self._page_entries()
            if entries is None:
                # Too many to walk. No page can be shown to be the one in the tree, and there may be more.
                return list(range(counted + 1))
            return [n for n in range(max(counted, len(entries)))
                    if n >= counted or n >= len(entries) or entries[n] is None
                    or not _same(mupdf.pdf_lookup_page_obj(self._pdf, n), entries[n])]
        except Exception as exc:
            if is_mupdf_error(exc):
                return list(range(counted))  # no page can be shown to be the one in the tree
            raise

    def _page_entries(self) -> "list[mupdf.PdfObj | None] | None":
        """What the page tree holds as pages, in reading order: each /Kids entry that is not a
        /Pages node, as often as it is listed. An entry that cannot be loaded is one too, since it
        may have been a page or many. None in the list: a node whose /Kids are lost. None instead
        of the list: the tree is too big to walk."""
        root = mupdf.pdf_dict_gets(mupdf.pdf_trailer(self._pdf), "Root")
        todo = [(mupdf.pdf_dict_gets(root, "Pages"), False)]
        inside: set[int] = set()  # the nodes above the current one: a tree that loops stops there
        entries: list["mupdf.PdfObj | None"] = []
        listed = 1  # /Kids entries met so far, counted before they are queued
        while todo:
            node, leaving = todo.pop()
            number = mupdf.pdf_to_num(node)
            if leaving:
                inside.discard(number)
                continue
            kind = mupdf.pdf_to_name(mupdf.pdf_dict_gets(node, "Type"))
            kids = mupdf.pdf_dict_gets(node, "Kids")
            if kind != "Page" and mupdf.pdf_is_array(kids):  # a /Page is a page, whatever it lists
                if number in inside:
                    continue
                length = mupdf.pdf_array_len(kids)
                listed += length
                if listed > MAX_PAGE_TREE_NODES:  # many nodes can share one huge array
                    return None
                if number:
                    inside.add(number)
                    todo.append((node, True))
                todo += [(mupdf.pdf_array_get(kids, i), False) for i in reversed(range(length))]
            elif kind != "Pages":
                entries.append(None if kind != "Page" and _gone(kids) else node)
            elif kids.m_internal and (mupdf.pdf_is_indirect(kids) or not mupdf.pdf_is_null(kids)):
                entries.append(None)  # a branch with /Kids that are no list; with none, it is empty
        return entries

    def _contents(self, page_obj: "mupdf.PdfObj") -> bool:
        contents = mupdf.pdf_dict_gets(page_obj, "Contents")
        if mupdf.pdf_is_array(contents):
            entries = (mupdf.pdf_array_get(contents, i) for i in range(mupdf.pdf_array_len(contents)))
        elif not contents.m_internal or (not mupdf.pdf_is_indirect(contents) and mupdf.pdf_is_null(contents)):
            entries = []  # no /Contents: a page that really is blank
        else:
            entries = [contents]
        return all([self._decodes(e) for e in entries])  # a list, so that none is skipped: see _resources

    def _resources(self, page_obj: "mupdf.PdfObj") -> bool:
        """The page's fonts and XObjects, and those of its forms: a form is a content stream of
        its own, with text. A fault does not end the walk, here or in _fonts: a stream that costs
        too much could sit behind it."""
        whole = True
        todo = [mupdf.pdf_dict_get_inheritable(page_obj, pymupdf.PDF_NAME("Resources"))]
        seen: set[int] = set()
        while todo:
            resources = todo.pop()
            # A dictionary that many forms share is walked once, not once for each of them.
            if not _first_visit(resources, seen):
                continue
            fonts, xobjects = mupdf.pdf_dict_gets(resources, "Font"), mupdf.pdf_dict_gets(resources, "XObject")
            whole &= not (_lost(resources) or _lost(fonts) or _lost(xobjects))
            if _first_visit(fonts, seen):
                whole &= self._fonts(fonts)
            if not _first_visit(xobjects, seen):
                continue
            for i in range(mupdf.pdf_dict_len(xobjects)):
                xobject = mupdf.pdf_dict_get_val(xobjects, i)
                if not mupdf.pdf_is_stream(xobject):
                    # An XObject is a stream; what this one holds is unknown.
                    whole &= not mupdf.pdf_is_indirect(xobject) and bool(mupdf.pdf_is_null(xobject))
                    continue
                if not _first_visit(xobject, seen):
                    continue
                kind = mupdf.pdf_to_name(mupdf.pdf_dict_gets(xobject, "Subtype"))
                if kind == "Image":
                    continue
                # MuPDF draws pictures and forms, and skips anything else without its text; a form
                # with a /Subtype2 is what that says. pypdf reads all of them but the pictures.
                second = mupdf.pdf_to_name(mupdf.pdf_dict_gets(xobject, "Subtype2"))
                whole &= kind == "Form" and second in ("", "Form")
                whole &= self._decodes(xobject)
                todo.append(mupdf.pdf_dict_gets(xobject, "Resources"))
        return whole

    def _entries(self, array: "mupdf.PdfObj") -> "list[mupdf.PdfObj]":
        """The entries of an array inside a font. When the document has more than is read, there
        are none here, and the page counts as too costly."""
        length = mupdf.pdf_array_len(array)  # 0 for what is not an array
        self._entries_left -= length
        if self._entries_left < 0:
            self._too_costly = True
            return []
        return [mupdf.pdf_array_get(array, i) for i in range(length)]

    def _fonts(self, fonts: "mupdf.PdfObj") -> bool:
        """MuPDF does not say when it cannot load part of a font. It drops or garbles the text,
        or draws it with a stand-in font, which shows what the text layer says and not what the
        file's own font draws."""
        whole = True
        todo = [mupdf.pdf_dict_get_val(fonts, i) for i in range(mupdf.pdf_dict_len(fonts))]
        seen: set[int] = set()
        while todo:
            font = todo.pop()  # a font, one of its descendants, or a descriptor of either
            whole &= not _lost(font)
            if not _first_visit(font, seen):
                continue
            encoding = mupdf.pdf_dict_gets(font, "Encoding")
            differences = mupdf.pdf_dict_gets(encoding, "Differences")
            # What an encoding is written with: without it, codes are drawn as other characters.
            whole &= not any(map(_gone, [mupdf.pdf_dict_gets(encoding, "BaseEncoding"), differences,
                                         *self._entries(differences)]))
            for key in _FONT_PARTS:
                part = mupdf.pdf_dict_gets(font, key)
                whole &= not _gone(part)
                if mupdf.pdf_is_stream(part):
                    whole &= self._decodes(part)
            todo += self._entries(mupdf.pdf_dict_gets(font, "DescendantFonts"))
            descriptor = mupdf.pdf_dict_gets(font, "FontDescriptor")
            if mupdf.pdf_is_dict(descriptor):
                todo.append(descriptor)
        return whole

    def _decodes(self, stream: "mupdf.PdfObj") -> bool:
        number = mupdf.pdf_to_num(stream)
        if number not in self._decoded:
            self._heard |= _complaints()  # what came before is not about this stream
            self._decoded[number] = _plain_filters(stream) and self._decode(number)
            if self._left < 0 or not _plain_filters(stream):
                self._costly.add(number)
        if number in self._costly:
            self._too_costly = True
        return self._decoded[number]

    def _decode(self, number: int) -> bool:
        """Run stream `number` through its filters to the end, a buffer at a time, keeping none
        of it. MuPDF does not raise for damaged data: it warns and stops early."""
        try:  # this raises for what is not a stream
            ended = _holds_end(self._within_limit(mupdf.pdf_open_stream_number(self._pdf, number)))
        except Exception as exc:
            if is_mupdf_error(exc):
                return False
            raise
        complaints = _complaints() - {_WRONG_LENGTH}
        # "endstream" in what a stream decodes to is a word MuPDF stops at, without a warning, and
        # other readers pass over. In the raw bytes it means that /Length is too long.
        if self._left < 0 or ended or _holds_end(self._raw(number)):
            return False
        if complaints and any(self._raw(number)):
            return False
        # A stream of no bytes at all has nothing to lose, whatever its filter says about it, and
        # says again when the page is read.
        self._harmless |= complaints
        return True

    def _raw(self, number: int) -> Iterator[bytes]:
        return _chunks(mupdf.pdf_open_raw_stream_number(self._pdf, number))

    def _within_limit(self, stream: "mupdf.FzStream") -> Iterator[bytes]:
        for chunk in _chunks(stream):
            self._left -= len(chunk)
            if self._left < 0:
                return
            yield chunk
