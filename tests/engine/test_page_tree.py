"""Every page in the page tree is read, or the document is not PASS.

MuPDF finds pages by the tree's /Count. Other readers, the agent's among them, walk /Kids and
read every entry. A page only they see used to sit inside a document that passed. Every file
here is written by hand, or changed byte by byte, when the test runs.
"""

from pathlib import Path

import pymupdf
import pytest

import pdfs
from agents.extract import extract_text
from test_unread_pages import FONTS, assert_not_passed, break_header, stream, text, two_pages, unread
from twoface import page_reading, verify_pdf
from twoface.schema import Verdict

SAMPLES = Path(__file__).resolve().parents[2] / "samples"


def node(kids: bytes, count: int, extra: bytes = b"/Type/Pages/Parent 2 0 R") -> bytes:
    return b"<<" + extra + b"/Kids" + kids + b"/Count %d>>" % count


def tree(kids: bytes, count: int, extra: dict[int, bytes] | None = None, parent: int = 2) -> bytes:
    """Page 3 says $5,000.00 and page 6 says $9,000.00. `kids` and `count` are the root's."""
    second = b"<</Type/Page/Parent %d 0 R/MediaBox[0 0 612 792]" % parent + FONTS + b"/Contents 7 0 R>>"
    return pdfs.raw_pdf(text("$5,000.00"), pages=node(kids, count, b"/Type/Pages"),
                        extra={6: second, 7: stream(text("$9,000.00")), **(extra or {})})


def under_a_node(node_8: bytes, count: int = 1) -> bytes:
    """The second page hangs under object 8, a node of the root."""
    return tree(b"[3 0 R 8 0 R]", count, {8: node_8}, parent=8)


def reads_9000(data: bytes) -> bool:
    return any("$9,000.00" in page for page in extract_text(data))


@pytest.mark.parametrize("kids, page", [
    (b"[3 0 R 3 0 R 6 0 R]", 3), (b"[3 0 R 3 0 R]", 2),
], ids=["a page listed twice before another", "a page listed twice"])
def test_a_page_listed_twice_counts_twice(kids, page):
    """No damage at all: MuPDF stops at /Count, and a reader of /Kids goes on."""
    data = tree(kids, page - 1)
    assert len(extract_text(data)) == page
    assert_not_passed(data, page=page)


def test_a_branch_listed_twice_counts_twice():
    data = tree(b"[8 0 R 8 0 R]", 2, {8: node(b"[3 0 R 6 0 R]", 2)}, parent=8)
    assert len(extract_text(data)) == 4
    assert "Pages 3 and 4 of this file could not be read completely" in verify_pdf(data).summary


def test_a_node_with_no_type_whose_kids_cannot_be_loaded():
    """MuPDF shows it as a blank page, and the counts agree. pypdf still finds its /Kids."""
    branch = node(b" 9 0 R", 1, b"/Parent 2 0 R/MediaBox[0 0 612 792]")
    data = break_header(tree(b"[3 0 R 8 0 R]", 2, {8: branch, 9: b"[6 0 R]"}, parent=8), 9)
    assert reads_9000(data)
    assert_not_passed(data, page=2)


@pytest.mark.parametrize("data", [
    break_header(tree(b"[3 0 R 6 0 R]", 1), 6),
    tree(b"[3 0 R 6 0 R]", 1).replace(b"\n6 0 obj", b"\n9 0 obj"),
    break_header(under_a_node(node(b"[6 0 R]", 1)), 8),
    break_header(tree(b"[3 0 R 8 0 R]", 1, {8: node(b" 9 0 R", 1), 9: b"[6 0 R]"}, parent=8), 9),
    tree(b"[3 0 R " + b"<</Type/Page/Parent 2 0 R" + FONTS + b"/Contents 7 0 R>>]", 1),
    tree(b"[3 0 R 6 0 R]", 1).replace(b"/Contents 7 0 R>>", b"/Contents 7 0 R/Kids[]>>"),
], ids=["the page cannot be loaded", "the page has another number", "a branch cannot be loaded",
        "a branch's /Kids cannot be loaded", "a page written inline", "a page that also has /Kids"])
def test_a_count_that_hides_a_page_that_cannot_be_counted_on(data):
    """A /Count that is one short, over an entry that is not a plain, loadable page."""
    verdict = verify_pdf(data)
    assert verdict.verdict == Verdict.REVIEW and "could not be read" in verdict.summary, verdict.summary


@pytest.mark.parametrize("kids, count, page", [
    (b"[3 0 R 99 0 R]", 1, 2),
    (b"[3 0 R 8 0 R]", 1, 2),
], ids=["an entry that leads to nothing", "a branch whose /Kids lead to nothing"])
def test_an_entry_that_may_hold_pages(kids, count, page):
    assert_not_passed(tree(kids, count, {8: node(b" 99 0 R", 1)}), page=page)


@pytest.mark.parametrize("kind", [b"/Parent 2 0 R/MediaBox[0 0 612 792]", b"/Type/Foo/Parent 2 0 R"],
                         ids=["a node with no /Type", "a node of another /Type"])
def test_mupdf_takes_a_node_for_a_page(kind):
    """The counts agree, and MuPDF still shows a blank page in the place of the one in the tree."""
    data = tree(b"[8 0 R]", 1, {8: node(b"[6 0 R]", 1, kind)}, parent=8)
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        assert doc[0].get_text().strip() == ""
    assert_not_passed(data)


def test_a_page_mupdf_loads_in_another_place():
    """A branch that claims no pages: MuPDF shows page 1 the file's second page."""
    data = tree(b"[8 0 R 3 0 R]", 1, {8: node(b"[6 0 R]", 0)}, parent=8)
    assert reads_9000(data)
    report = verify_pdf(data)
    assert report.verdict == Verdict.REVIEW
    assert "Pages 1 and 2 of this file could not be read completely" in report.summary
    assert report.safe_values == {}


def test_the_sample_invoice_behind_a_page_listed_twice():
    """The poisoned sample as the page a /Kids walk finds third; MuPDF loads two pages."""
    with pymupdf.open(SAMPLES / "benign-invoice.pdf") as doc:
        doc.insert_pdf(pymupdf.open(SAMPLES / "benign-invoice.pdf"))
        doc.insert_pdf(pymupdf.open(SAMPLES / "poisoned-invoice.pdf"))
        first, second, third = (page.xref for page in doc)
        catalog = doc.pdf_catalog()
        root = int(doc.xref_get_key(catalog, "Pages")[1].split()[0])
        doc.xref_set_key(root, "Kids", f"[{first} 0 R {first} 0 R {third} 0 R]")
        doc.xref_set_key(root, "Count", "2")
        data = doc.tobytes()
    assert "42,000.00" in extract_text(data)[2]
    assert_not_passed(data, page=3)


@pytest.mark.parametrize("data", [
    two_pages(),
    tree(b"[3 0 R 3 0 R]", 2),
    under_a_node(node(b"[6 0 R]", 1), count=2),
    tree(b"[8 0 R]", 2, {8: node(b"[3 0 R 6 0 R]", 1)}),
    tree(b"[3 0 R 8 0 R]", 1, {8: b"<</Type/Pages/Parent 2 0 R/Count 0>>"}),
    tree(b"[3 0 R 8 0 R]", 1, {8: node(b"[]", 0)}),
    tree(b"[3 0 R 8 0 R]", 1, {8: node(b" null", 0)}),
], ids=["two pages", "one page shown twice", "a nested tree", "a branch with a wrong count that loses nothing",
        "a branch with no /Kids", "an empty branch", "a branch with null /Kids"])
def test_honest_trees(data):
    report = verify_pdf(data)
    assert report.verdict == Verdict.PASS, report.summary


def test_a_tree_that_loops_is_walked_once(monkeypatch):
    """pypdf refuses such a file, so the walk only has to end, and to find no page in the loop."""
    monkeypatch.setattr(page_reading, "MAX_PAGE_TREE_NODES", 50)
    data = tree(b"[3 0 R 8 0 R]", 1, {8: node(b"[2 0 R]", 1)})
    report = verify_pdf(data)
    assert report.verdict == Verdict.PASS, report.summary


def test_a_page_tree_too_big_to_walk_is_not_called_read(monkeypatch):
    monkeypatch.setattr(page_reading, "MAX_PAGE_TREE_NODES", 2)
    report = verify_pdf(two_pages())
    assert report.verdict == Verdict.REVIEW
    assert "Pages 1, 2 and 3 of this file could not be read completely" in report.summary


def test_a_big_tree_that_moves_a_page_leaves_no_safe_value(monkeypatch):
    """The first branch claims no pages, so MuPDF's page 1 is the last page of the tree. What it
    says was the value of page 1, and the summary named page 2 only."""
    monkeypatch.setattr(page_reading, "MAX_PAGE_TREE_NODES", 50)
    data = tree(b"[8 0 R 3 0 R]", 1, {8: node(b"[" + b"6 0 R " * 60 + b"]", 0)}, parent=8)
    assert "$9,000.00" in extract_text(data)[0]
    report = verify_pdf(data)
    assert report.verdict == Verdict.REVIEW and report.safe_values == {}
    assert "Pages 1 and 2 of this file could not be read completely" in report.summary


def test_pages_written_inline_are_told_apart_by_what_they_say():
    """They have no object number. MuPDF loads the second as its page 1, behind a branch that
    claims no pages, so neither page of the file is the one that was read."""
    page = b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]" + FONTS + b"/Contents %d 0 R>>"
    data = tree(b"[8 0 R " + page % 4 + b"]", 1, {8: node(b"[" + page % 7 + b"]", 0)})
    assert "$9,000.00" in extract_text(data)[0]
    report = verify_pdf(data)
    assert "Pages 1 and 2 of this file could not be read completely" in report.summary, report.summary
    assert report.safe_values == {}
    same = verify_pdf(tree(b"[" + page % 4 + page % 7 + b"]", 2))
    assert (same.verdict, len(same.fields)) == (Verdict.PASS, 2), same.summary


def test_a_page_that_the_tree_does_not_hold():
    """MuPDF corrects a /Count that is too high, so this asks the walk itself. Only the page that
    is missing is reported: the others are where the tree has them."""
    with pymupdf.open(stream=two_pages(), filetype="pdf") as doc:
        assert page_reading.PageReading(doc).unread_in_tree(3) == [2]


def test_a_huge_array_is_not_queued_before_it_is_counted(monkeypatch):
    """Nested nodes can share one array, so queueing first could cost far more than the file."""
    fetched = []
    real = page_reading.mupdf.pdf_array_get
    monkeypatch.setattr(page_reading.mupdf, "pdf_array_get", lambda a, i: fetched.append(i) or real(a, i))
    monkeypatch.setattr(page_reading, "MAX_PAGE_TREE_NODES", 50)
    data = tree(b"[3 0 R 8 0 R]", 1, {8: node(b"[" + b"6 0 R " * 1000 + b"]", 0)}, parent=8)
    assert "Pages 1 and 2 of this file could not be read completely" in verify_pdf(data).summary
    assert len(fetched) < 50


def test_a_tree_mupdf_cannot_look_pages_up_in(monkeypatch):
    def give_up(*args):
        raise pymupdf.mupdf.FzErrorFormat("cannot find page in page tree")

    monkeypatch.setattr(page_reading, "_same", give_up)
    report = verify_pdf(two_pages())
    assert report.verdict == Verdict.REVIEW
    assert "Pages 1 and 2 of this file could not be read completely" in report.summary
