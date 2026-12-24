"""Uploads that cannot be read: each gets a 422 that says so, and a bug of ours stays a 500."""

import logging

import pytest
from fastapi.testclient import TestClient

from tests.api.test_api import _upload, make_pdf
from tests.engine import pdfs
from twoface import api

ROUTES = ["/api/verify", "/api/agent", "/api/agent?guard=true"]
UNREADABLE = (422, {"detail": "That PDF could not be read."})


@pytest.fixture(params=["real", "mock"])
def mode(request, monkeypatch):
    """Both modes: a bad file must never be a 500, with or without the engine."""
    if request.param == "mock":
        monkeypatch.setenv("TWOFACE_MOCK", "1")
    else:
        monkeypatch.delenv("TWOFACE_MOCK", raising=False)
    return request.param


@pytest.fixture()
def client(mode):
    api._verify_cache.clear(); api._agent_cache.clear(); api._assets_cache.clear()
    with TestClient(api.app, raise_server_exceptions=False) as started:
        yield started


def test_the_hand_written_pdf_is_fine_when_nothing_is_wrong_with_it(client):
    for route in ROUTES:
        assert _upload(client, route, pdfs.raw_pdf()).status_code == 200, route


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("what", pdfs.MUPDF_GIVES_UP)
def test_a_pdf_that_mupdf_gives_up_on_is_a_422_not_a_500(client, mode, route, what):
    """These files open, pass the page count, and give pypdf no trouble. MuPDF then fails
    part-way through. That is the file's fault, and the answer has to say so."""
    r = _upload(client, route, pdfs.MUPDF_GIVES_UP[what])
    # Without the engine, /api/agent never reads what is on a page, so nesting there goes unseen.
    unseen = mode == "mock" and route.startswith("/api/agent") and "nested" in what
    assert (r.status_code, r.json()) == UNREADABLE or (unseen and r.status_code == 200)
    assert api._uploads.in_flight == 0 and pdfs.mupdf_store_bytes() == 0


def test_a_page_that_cannot_be_drawn_is_a_422_not_a_500(client):
    """A page of no size can be read, and its picture cannot be made. Only /api/verify draws it."""
    r = _upload(client, "/api/verify", pdfs.PAGE_OF_NO_SIZE)
    assert (r.status_code, r.json()) == UNREADABLE
    assert _upload(client, "/api/agent", pdfs.PAGE_OF_NO_SIZE).status_code == 200


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("font", [
    b"<</Type/Font/Subtype/TrueType/BaseFont/X/FirstChar 32/LastChar 34/Widths[(a) null /x]>>",  # pypdf: ValueError
    b"<</Type/Font/Subtype/TrueType/BaseFont/X/FirstChar 32/LastChar 34/Widths[/a /b /c]>>",
])
def test_a_real_pdf_that_only_pypdf_cannot_read_is_a_422(client, route, font):
    """Not a stand-in for pypdf: a file MuPDF opens and pypdf rejects with a plain ValueError,
    which is not one of pypdf's own error classes."""
    from pypdf.errors import PyPdfError

    data = pdfs.raw_pdf(font=font)
    with pytest.raises(Exception) as raised:
        api.extract_text(data, "pypdf")
    assert not isinstance(raised.value, PyPdfError)
    r = _upload(client, route, data)
    assert (r.status_code, r.json()) == UNREADABLE


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("bug", [KeyError("total_due"), RuntimeError("the engine fell over"), ZeroDivisionError()])
def test_a_bug_in_the_engine_is_still_a_500(monkeypatch, route, bug):
    """Only MuPDF's own failures are the file's fault. If the engine itself breaks, saying
    "that PDF could not be read" would hide our bug from us."""
    monkeypatch.delenv("TWOFACE_MOCK", raising=False)

    def broken(*args, **kwargs):
        raise bug

    monkeypatch.setattr(api, "verify_pdf", broken)
    with TestClient(api.app, raise_server_exceptions=False) as client:
        assert _upload(client, route).status_code == 500
    assert api._uploads.in_flight == 0


@pytest.mark.parametrize("bug", [KeyError("width"), RuntimeError("no code in this one")])
def test_a_bug_while_drawing_the_pages_is_still_a_500(monkeypatch, bug):
    monkeypatch.setenv("TWOFACE_MOCK", "1")

    def broken(*args, **kwargs):
        raise bug

    monkeypatch.setattr(api, "render_capped", broken)
    with TestClient(api.app, raise_server_exceptions=False) as client:
        assert _upload(client).status_code == 500
    assert api._uploads.in_flight == 0 and pdfs.mupdf_store_bytes() == 0


@pytest.mark.parametrize("route", ROUTES)
def test_a_broken_install_is_not_blamed_on_the_file(monkeypatch, caplog, route):
    """If pypdf itself cannot be imported, every upload would fail. That must show as an error
    of ours, not as 422s telling each visitor that their PDF is bad."""
    def no_pypdf(pdf_bytes, extractor):
        raise ModuleNotFoundError("No module named 'pypdf'")

    monkeypatch.setattr(api, "extract_text", no_pypdf)
    with TestClient(api.app, raise_server_exceptions=False) as client:
        assert _upload(client, route).status_code == 500
    assert api._uploads.in_flight == 0


def test_pypdf_does_not_write_names_from_the_file_into_the_log(client, caplog):
    """pypdf warns about oddities in a file and quotes them. An upload is someone else's
    document: nothing from inside it belongs in the server's log."""
    data = make_pdf().replace(b"/Type/Catalog", b"/Type/Catalog/JaneDoeAccount12345 1/JaneDoeAccount12345 2", 1)
    assert b"JaneDoeAccount12345" in data
    with caplog.at_level(logging.DEBUG):
        assert _upload(client, "/api/verify", data).status_code in (200, 422)
    assert "JaneDoe" not in caplog.text
    assert not [r for r in caplog.records if r.name.startswith("pypdf")]
