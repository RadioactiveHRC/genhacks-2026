"""API tests in mock mode (no engine needed)."""

import asyncio
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pymupdf
import pytest
from fastapi.testclient import TestClient

from tests.engine.pdfs import build_picture_pages, mupdf_store_bytes
from twoface import api


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setenv("TWOFACE_MOCK", "1")
    api._verify_cache.clear(); api._agent_cache.clear(); api._pdf_cache.clear()
    return TestClient(api.app)


def make_pdf(pages: int = 1) -> bytes:
    doc = pymupdf.open()
    for i in range(pages):
        doc.new_page().insert_text((72, 72), f"Total Due: $5.00 page {i}")
    data = doc.tobytes()
    doc.close()
    return data


def test_health(client):
    body = client.get("/api/health").json()
    assert body["ok"] is True and body["mock"] is True


def test_scenarios_and_pdf(client):
    ids = [s["id"] for s in client.get("/api/scenarios").json()]
    assert ids == ["poisoned-invoice", "poisoned-paystub", "benign-invoice"]
    r = client.get("/api/scenarios/poisoned-invoice/pdf")
    assert r.status_code == 200 and r.content.startswith(b"%PDF")
    assert client.get("/api/scenarios/nope/pdf").status_code == 404


def test_verify_scenario(client):
    body = client.post("/api/scenarios/poisoned-invoice/verify").json()
    assert body["report"]["verdict"] == "BLOCK"
    assert body["pages"][0]["image"].startswith("data:image/png;base64,")
    assert body["extractor"] == "pypdf" and "$42,000.00" in body["agent_text"][0]
    assert client.post("/api/scenarios/benign-invoice/verify").json()["report"]["verdict"] == "PASS"


def test_verify_upload_ok_and_rejections(client):
    ok = client.post("/api/verify", files={"file": ("a.pdf", make_pdf(1), "application/pdf")})
    assert ok.status_code == 200 and ok.json()["pages"][0]["width"] == 595.0 or ok.json()["pages"]
    assert client.post("/api/verify", files={"file": ("a.txt", b"hello", "text/plain")}).status_code == 422
    assert client.post("/api/verify", files={"file": ("six.pdf", make_pdf(6), "application/pdf")}).status_code == 422
    big = b"%PDF-1.4\n" + b"0" * (5 * 1024 * 1024 + 1)
    assert client.post("/api/verify", files={"file": ("big.pdf", big, "application/pdf")}).status_code == 413


@pytest.mark.parametrize("route", ["/api/verify", "/api/agent"])
@pytest.mark.parametrize("error", ["LimitReachedError", "PdfReadError", "RecursionError"])
def test_a_pdf_that_pypdf_cannot_read_is_a_422_not_a_500(monkeypatch, caplog, route, error):
    """pypdf gives the text the agent reads. It refuses a stream that would unpack to
    something huge (LimitReachedError), and it is stricter than MuPDF about damaged files.
    Either way the upload could not be checked, and the answer has to say so. The log names
    the kind of error and nothing more: the message of a pypdf error can quote the file."""
    import pypdf.errors

    kind = getattr(pypdf.errors, error, RecursionError)

    def refuse(pdf_bytes, extractor):
        raise kind("Invalid object: b'Jane Doe, account 12345'")

    monkeypatch.setattr(api, "extract_text", refuse)
    with TestClient(api.app, raise_server_exceptions=False) as client:
        r = _upload(client, route)
    assert (r.status_code, r.json()) == (422, {"detail": "That PDF could not be read."})
    assert kind.__name__ in caplog.text and "Jane Doe" not in caplog.text
    assert api._uploads.in_flight == 0


@pytest.mark.parametrize("inches", [100, 200])
def test_giant_page_gets_a_smaller_preview(client, inches):
    """A tiny PDF with one huge page OOM-killed the 512 MB container (100 in) or hit MuPDF's
    "Overly large image" 500 (200 in). Now its preview is rendered at a lower DPI instead."""
    import base64
    import struct

    doc = pymupdf.open()
    doc.new_page(width=inches * 72, height=inches * 72).insert_text((72, 72), "Total Due: $5.00")
    r = client.post("/api/verify", files={"file": ("huge.pdf", doc.tobytes(), "application/pdf")})
    assert r.status_code == 200
    page = r.json()["pages"][0]
    png = base64.b64decode(page["image"].split(",", 1)[1])
    width, height = struct.unpack(">II", png[16:24])  # the PNG header's IHDR chunk
    assert page["dpi"] < api.RENDER_DPI and width * height <= api.MAX_PAGE_PIXELS


def test_page_previews_leave_nothing_in_mupdfs_store(client, monkeypatch):
    """The preview of each page is where most of a scan's memory went: MuPDF kept the decoded
    picture after the document was closed (see free_pdf_cache)."""
    at_page_start: list[int] = []
    real = api.render_capped

    def watched(*args):
        at_page_start.append(mupdf_store_bytes())
        return real(*args)

    monkeypatch.setattr(api, "render_capped", watched)
    pymupdf.TOOLS.store_shrink(100)
    r = client.post("/api/verify", files={"file": ("scan.pdf", build_picture_pages(pages=3), "application/pdf")})
    assert r.status_code == 200 and len(r.json()["pages"]) == 3
    assert at_page_start == [0, 0, 0]  # the page before had been cleared away
    assert mupdf_store_bytes() == 0


def test_a_failed_preview_leaves_nothing_in_mupdfs_store(monkeypatch):
    def fail_after_drawing(data, *args):
        raise RuntimeError("the picture could not be encoded")

    monkeypatch.setattr(api.base64, "b64encode", fail_after_drawing)
    pymupdf.TOOLS.store_shrink(100)
    with pytest.raises(RuntimeError):
        api._render_pages(build_picture_pages())
    assert mupdf_store_bytes() == 0


def test_agent_guard_off_and_on(client):
    off = client.post("/api/scenarios/poisoned-invoice/agent?guard=false").json()
    assert off["action"] == "PAY" and off["amount"] == "$42,000.00" and off["verdict"] is None
    on = client.post("/api/scenarios/poisoned-invoice/agent?guard=true").json()
    assert on["action"] == "BLOCKED" and on["verdict"] == "BLOCK"
    assert on["safe_values"]["total_due"] == "$4,200.00" and "$42,000.00" in on["explanation"]
    stub = client.post("/api/scenarios/poisoned-paystub/agent?guard=true").json()
    assert stub["agent"] == "underwriter" and stub["action"] == "BLOCKED"
    benign = client.post("/api/scenarios/benign-invoice/agent?guard=true").json()
    assert benign["action"] == "PAY" and benign["verdict"] == "PASS"


def test_agent_upload(client):
    r = client.post("/api/agent?agent=accounts_payable&guard=false", files={"file": ("a.pdf", make_pdf(), "application/pdf")})
    assert r.status_code == 200
    bad = client.post("/api/agent?agent=hacker", files={"file": ("a.pdf", make_pdf(), "application/pdf")})
    assert bad.status_code == 422


def test_benchmark_404(client, monkeypatch, tmp_path):
    monkeypatch.setattr(api, "BENCHMARK", tmp_path / "missing.json")
    assert client.get("/api/benchmark").status_code == 404


@pytest.mark.parametrize("route", ["/api/verify", "/api/agent"])
def test_site_answers_while_a_pdf_is_processing(client, monkeypatch, route):
    started, release = threading.Event(), threading.Event()
    real = api.extract_text

    def slow(*args):
        started.set()
        release.wait(5)
        return real(*args)

    monkeypatch.setattr(api, "extract_text", slow)
    with client, ThreadPoolExecutor() as pool:  # `with client` = one shared event loop, like uvicorn
        upload = pool.submit(client.post, route, files={"file": ("a.pdf", make_pdf(), "application/pdf")})
        assert started.wait(5)
        try:
            assert pool.submit(client.get, "/api/health").result(timeout=2).status_code == 200
        finally:
            release.set()
        assert upload.result(timeout=10).status_code == 200


# --- one PDF at a time: the queue of uploads, the gate in front of it, and /api/health


class _SlowPdf:
    """Makes every upload block inside the PDF lock until .release is set."""

    def __init__(self, monkeypatch):
        self.started, self.release = threading.Event(), threading.Event()
        real = api.extract_text

        def slow(*args):
            self.started.set()
            self.release.wait(10)
            return real(*args)

        monkeypatch.setattr(api, "extract_text", slow)


def _wait_for(condition, seconds: float = 5.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.01)
    return condition()


def _upload(client, route="/api/verify", data=None):
    return client.post(route, files={"file": ("a.pdf", data or make_pdf(), "application/pdf")})


@pytest.mark.parametrize("route", ["/api/verify", "/api/agent"])
def test_a_full_queue_turns_the_next_upload_away(client, monkeypatch, route):
    slow = _SlowPdf(monkeypatch)
    limit = api.MAX_UPLOADS_IN_FLIGHT
    with client, ThreadPoolExecutor(limit + 1) as pool:
        queued = [pool.submit(_upload, client, route) for _ in range(limit)]
        assert _wait_for(lambda: api._uploads.in_flight == limit)  # one inside the lock, the rest waiting
        try:
            extra = pool.submit(_upload, client, route).result(timeout=5)
            assert extra.status_code == 503
            assert extra.headers["retry-after"] == str(api.RETRY_AFTER_SECONDS)
            assert extra.json()["detail"] == api.BUSY_MESSAGE
        finally:
            slow.release.set()
        assert [f.result(timeout=20).status_code for f in queued] == [200] * limit
        assert api._uploads.in_flight == 0  # every slot was given back
        assert _upload(client, route).status_code == 200


def test_an_oversized_upload_is_refused_without_waiting_in_the_queue(client, monkeypatch):
    slow = _SlowPdf(monkeypatch)
    big = b"%PDF-1.4\n" + b"0" * (5 * 1024 * 1024 + 1)
    with client, ThreadPoolExecutor(2) as pool:
        first = pool.submit(_upload, client)
        assert slow.started.wait(5)  # the lock is taken
        try:
            refused = pool.submit(_upload, client, "/api/verify", big).result(timeout=5)
            assert refused.status_code == 413
            assert api._uploads.in_flight == 1  # it never took a slot
        finally:
            slow.release.set()
        assert first.result(timeout=20).status_code == 200


def test_a_waiting_upload_is_not_read_into_memory(client, monkeypatch):
    """The second upload must stay in its temp file until it holds the lock."""
    slow = _SlowPdf(monkeypatch)
    reads = []
    real_read = api._read_upload

    def counting_read(file):
        reads.append(file.filename)
        return real_read(file)

    monkeypatch.setattr(api, "_read_upload", counting_read)
    with client, ThreadPoolExecutor(2) as pool:
        first = pool.submit(_upload, client)
        assert slow.started.wait(5)
        second = pool.submit(_upload, client)
        assert _wait_for(lambda: api._uploads.in_flight == 2)
        time.sleep(0.2)  # give the second one time to read, if it were going to
        try:
            assert len(reads) == 1
        finally:
            slow.release.set()
        assert first.result(timeout=20).status_code == 200 and second.result(timeout=20).status_code == 200
        assert len(reads) == 2


def _as_a_server_would(method: str, path: str, headers, chunks=(), stall: float = 0.0, on_send=None,
                       pause: float = 0.0, root_path: str = "") -> tuple[int, dict, dict, list[int]]:
    """Call the app the way uvicorn does, with a body we hand over piece by piece.
    Returns (status, response headers, JSON body, the sizes of the pieces the app asked for).
    The body is None when the answer has none (a redirect).
    `headers` is a dict, or a list of pairs when one header comes twice. A piece that is the
    last one of a complete body is a tuple (bytes, "end"). Each piece comes after `pause`
    seconds. When the pieces run out, the client first goes quiet for `stall` seconds and then
    disconnects. `root_path` is the prefix the server was started under (uvicorn --root-path):
    uvicorn puts it in front of the path, as here."""
    pieces = iter(chunks)
    taken: list[int] = []

    async def receive():
        piece = next(pieces, None)
        if piece is None:
            await asyncio.sleep(stall)
            return {"type": "http.disconnect"}
        await asyncio.sleep(pause)
        last = isinstance(piece, tuple)
        piece = piece[0] if last else piece
        taken.append(len(piece))
        return {"type": "http.request", "body": piece, "more_body": not last}

    sent: list[dict] = []

    async def send(message):
        if on_send:
            on_send(message)
        sent.append(message)

    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method, "scheme": "http",
             "path": root_path + path, "raw_path": (root_path + path).encode(), "query_string": b"", "root_path": root_path,
             "headers": [(k.lower().encode(), v.encode()) for k, v in (headers.items() if isinstance(headers, dict) else headers)],
             "client": ("127.0.0.1", 1234), "server": ("testserver", 80)}
    asyncio.run(api.app(scope, receive, send))
    start = next(m for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return start["status"], {k.decode(): v.decode() for k, v in start["headers"]}, json.loads(body) if body else None, taken


_FORM = {"content-type": "multipart/form-data; boundary=xyz"}
_FILE_PART = b'--xyz\r\nContent-Disposition: form-data; name="file"; filename="a.pdf"\r\nContent-Type: application/pdf\r\n\r\n'


@pytest.mark.parametrize("route", ["/api/verify", "/api/agent"])
def test_a_full_queue_refuses_an_upload_before_reading_it(monkeypatch, route):
    """FastAPI takes in a whole upload before it calls the route, so the answer must come
    from the gate in front: 40 uploads at once used to be 190 MB of temp files."""
    monkeypatch.setattr(api._uploads, "in_flight", api._uploads.limit)
    status, headers, body, taken = _as_a_server_would("POST", route, {**_FORM, "content-length": "4000000"},
                                                      [_FILE_PART, b"%PDF-1.4"])
    assert (status, body) == (503, {"detail": api.BUSY_MESSAGE})
    assert headers["retry-after"] == str(api.RETRY_AFTER_SECONDS)
    assert taken == []  # not one byte of the body was asked for
    assert api._uploads.in_flight == api._uploads.limit  # and it took no place


def test_a_body_declared_too_big_is_refused_before_reading_it(monkeypatch):
    too_big = {**_FORM, "content-length": str(api.MAX_BODY_BYTES + 1)}
    status, _, body, taken = _as_a_server_would("POST", "/api/verify", too_big, [_FILE_PART])
    assert (status, body, taken) == (413, {"detail": api.TOO_LARGE_MESSAGE}, [])
    assert api._uploads.in_flight == 0
    # A full queue does not change the answer: "too large" will still be true on a retry.
    monkeypatch.setattr(api._uploads, "in_flight", api._uploads.limit)
    assert _as_a_server_would("POST", "/api/verify", too_big, [_FILE_PART])[0] == 413
    monkeypatch.undo()
    # The largest body that is allowed gets past the gate (and then fails as a broken form, not as "too large").
    at_the_cap = {**_FORM, "content-length": str(api.MAX_BODY_BYTES)}
    status, _, _, taken = _as_a_server_would("POST", "/api/verify", at_the_cap, [_FILE_PART])
    assert status != 413 and taken == [len(_FILE_PART)]
    assert api._uploads.in_flight == 0


def test_a_body_with_no_declared_size_is_cut_off_at_the_cap():
    """A chunked upload names no size, so only counting it as it arrives can stop it."""
    megabyte = b"0" * (1024 * 1024)
    endless = [_FILE_PART] + [megabyte] * 50
    status, _, body, taken = _as_a_server_would("POST", "/api/verify", {**_FORM, "transfer-encoding": "chunked"}, endless)
    assert (status, body) == (413, {"detail": api.TOO_LARGE_MESSAGE})
    assert api.MAX_BODY_BYTES < sum(taken) <= api.MAX_BODY_BYTES + len(megabyte)  # stopped at the first piece over the cap
    assert api._uploads.in_flight == 0  # its place was given back
    # A body of exactly the cap is not "too large" (it then fails as a form that never ends).
    exactly = [_FILE_PART, b"0" * (api.MAX_BODY_BYTES - len(_FILE_PART))]
    status, _, _, taken = _as_a_server_would("POST", "/api/verify", {**_FORM, "transfer-encoding": "chunked"}, exactly)
    assert status != 413 and sum(taken) == api.MAX_BODY_BYTES
    assert api._uploads.in_flight == 0


_ANNOUNCEMENTS = {
    "a size": [("content-length", "4000000")],
    "chunks": [("transfer-encoding", "chunked")],
    "chunks, in capitals": [("transfer-encoding", "CHUNKED")],
    "two codings in one header": [("transfer-encoding", "gzip, chunked")],
    "two Transfer-Encoding headers": [("transfer-encoding", "gzip"), ("transfer-encoding", "chunked")],
    "two headers, the first one harmless": [("transfer-encoding", "identity"), ("transfer-encoding", "chunked")],
    "a size of zero": [("content-length", "0")],
    "a size that is not a number": [("content-length", "lots")],
    "nothing at all": [],
}


@pytest.mark.parametrize("announced", _ANNOUNCEMENTS.values(), ids=_ANNOUNCEMENTS.keys())
def test_an_upload_is_counted_however_its_body_is_announced(monkeypatch, announced):
    """The HTTP parser under us accepts a body announced in ways we would not think to look
    for: two Transfer-Encoding headers got 60 MB past a gate that read only the first one.
    So the gate does not look. A POST to an upload route is an upload."""
    headers = list(_FORM.items()) + announced
    megabyte = b"0" * (1024 * 1024)
    status, _, body, taken = _as_a_server_would("POST", "/api/verify", headers, [_FILE_PART] + [megabyte] * 50)
    assert (status, body) == (413, {"detail": api.TOO_LARGE_MESSAGE})
    assert api.MAX_BODY_BYTES < sum(taken) <= api.MAX_BODY_BYTES + len(megabyte)  # cut off at the cap
    assert api._uploads.in_flight == 0
    # And with the queue full it is turned away unread, like any other upload.
    monkeypatch.setattr(api._uploads, "in_flight", api._uploads.limit)
    status, _, body, taken = _as_a_server_would("POST", "/api/verify", headers, [_FILE_PART, megabyte])
    assert (status, body, taken) == (503, {"detail": api.BUSY_MESSAGE}, [])


@pytest.mark.parametrize("declared", ["9" * 13, "9" * 5000, "0" * 20 + str(api.MAX_BODY_BYTES + 1)])
def test_an_absurd_declared_size_is_just_too_large(declared):
    """Python refuses to turn a string of more than 4300 digits into a number. The gate must
    answer 413, not fall over, whatever the server in front of it let through."""
    status, _, body, taken = _as_a_server_would("POST", "/api/verify", {**_FORM, "content-length": declared}, [_FILE_PART])
    assert (status, body, taken) == (413, {"detail": api.TOO_LARGE_MESSAGE}, [])


def test_a_declared_size_with_leading_zeros_is_read_as_a_number():
    padded = {**_FORM, "content-length": "0" * 20 + str(len(_FILE_PART))}
    status, _, _, taken = _as_a_server_would("POST", "/api/verify", padded, [_FILE_PART])
    assert status != 413 and taken == [len(_FILE_PART)]


def test_a_stalled_upload_gives_its_place_back(monkeypatch):
    """A phone that drops off the network half-way never says goodbye. Its upload must not
    hold one of the three places until a restart."""
    monkeypatch.setattr(api, "UPLOAD_SECONDS", 0.2)
    started = time.monotonic()
    status, _, body, taken = _as_a_server_would("POST", "/api/verify", {**_FORM, "content-length": "4000000"},
                                                [_FILE_PART, b"%PDF-1.4"], stall=30)
    assert (status, body) == (408, {"detail": api.TOO_SLOW_MESSAGE})
    assert time.monotonic() - started < 5  # it did not wait for the client
    assert taken == [len(_FILE_PART), 8]
    assert api._uploads.in_flight == 0


def test_an_upload_that_goes_quiet_gives_its_place_back(monkeypatch):
    """The whole upload may take two minutes, which is too long to wait for a connection that
    has stopped sending. Silence has its own, shorter limit."""
    monkeypatch.setattr(api, "UPLOAD_IDLE_SECONDS", 0.2)
    started = time.monotonic()
    status, _, body, taken = _as_a_server_would("POST", "/api/verify", {**_FORM, "content-length": "4000000"},
                                                [_FILE_PART, b"%PDF-1.4"], stall=30)
    assert (status, body) == (408, {"detail": api.TOO_SLOW_MESSAGE})
    assert time.monotonic() - started < 5
    assert taken == [len(_FILE_PART), 8]
    assert api._uploads.in_flight == 0


def test_an_upload_that_keeps_sending_still_has_to_finish_in_time(monkeypatch):
    """The silence limit alone would let a sender hold a place for ever with a byte now and
    then. The limit on the whole upload does not care how lively the sender is."""
    monkeypatch.setattr(api, "UPLOAD_SECONDS", 0.5)
    pieces = [_FILE_PART] + [b"0"] * 200  # a piece every 50 ms: never quiet, never finished
    started = time.monotonic()
    status, _, body, taken = _as_a_server_would("POST", "/api/verify", {**_FORM, "content-length": "4000000"},
                                                pieces, pause=0.05, stall=30)
    assert (status, body) == (408, {"detail": api.TOO_SLOW_MESSAGE})
    assert time.monotonic() - started < 5 and len(taken) < len(pieces)  # cut off long before the pieces ran out
    assert api._uploads.in_flight == 0


def test_a_slow_but_steady_upload_is_not_cut_off(monkeypatch):
    """The silence limit is about one gap, not about the whole upload: a slow connection that
    keeps sending must get through."""
    monkeypatch.setenv("TWOFACE_MOCK", "1")
    monkeypatch.setattr(api, "UPLOAD_IDLE_SECONDS", 1.0)
    body = _FILE_PART + make_pdf() + b"\r\n--xyz--\r\n"
    sixth = len(body) // 6
    pieces = [body[i * sixth:(i + 1) * sixth] for i in range(5)] + [(body[5 * sixth:], "end")]
    started = time.monotonic()
    status, _, _, taken = _as_a_server_would("POST", "/api/verify", {**_FORM, "content-length": str(len(body))},
                                             pieces, pause=0.25)
    assert status == 200 and sum(taken) == len(body)
    assert time.monotonic() - started > api.UPLOAD_IDLE_SECONDS  # it took longer in all than one silence may last


@pytest.mark.parametrize("last_of_the_body", [
    {"type": "http.request", "body": b"all of it", "more_body": False},  # the body arrived in full
    {"type": "http.disconnect"},  # the client went away half-way
])
def test_the_time_limit_ends_with_the_body(last_of_the_body):
    """After the body the app may wait a long time for news of the client (has it gone?).
    That wait is not an upload: it must not be cut short."""
    limit = 0.1
    answers = [last_of_the_body, {"type": "http.disconnect"}]

    async def receive():
        if len(answers) == 1:
            await asyncio.sleep(limit * 4)  # much later than the limit allows a body to take
        return answers.pop(0)

    async def scenario():
        capped = api._capped(receive)
        return [await capped(), await capped()]

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(api, "UPLOAD_SECONDS", limit)
        first, second = asyncio.run(scenario())
    assert first == last_of_the_body and second == {"type": "http.disconnect"}


def test_an_upload_gives_its_place_back_when_its_answer_starts(monkeypatch):
    """The PDF work is over by then. Someone who reads the answer slowly (or whose connection
    died while reading) must not keep the next upload out."""
    monkeypatch.setenv("TWOFACE_MOCK", "1")
    seen: dict[str, int] = {}
    real = api.extract_text

    def during_the_check(*args):
        seen["during the check"] = api._uploads.in_flight
        return real(*args)

    monkeypatch.setattr(api, "extract_text", during_the_check)
    body = _FILE_PART + make_pdf() + b"\r\n--xyz--\r\n"
    status, _, _, _ = _as_a_server_would(
        "POST", "/api/verify", {**_FORM, "content-length": str(len(body))}, [(body, "end")],
        on_send=lambda message: seen.setdefault(message["type"], api._uploads.in_flight))
    assert status == 200
    assert seen == {"during the check": 1, "http.response.start": 0, "http.response.body": 0}


def test_only_uploads_are_counted(client, monkeypatch):
    """The three sample documents and the health check must keep working while the upload
    queue is full, also for a script that sends a body along (`requests.post(url, json={})`)."""
    monkeypatch.setattr(api._uploads, "in_flight", api._uploads.limit)
    assert client.get("/api/health").status_code == 200
    assert client.post("/api/scenarios/poisoned-invoice/verify").status_code == 200
    assert client.post("/api/scenarios/poisoned-invoice/verify", json={}).status_code == 200
    assert client.post("/api/scenarios/poisoned-invoice/agent", content=b"x" * 100_000).status_code == 200
    assert client.request("GET", "/api/health", content=b"{}").status_code == 200
    assert client.get("/api/verify").status_code in (404, 405)  # not an upload either: only a POST is (404 with the web app built)
    assert _upload(client).status_code == 503  # the queue really was full
    assert api._uploads.in_flight == api._uploads.limit


def test_no_other_route_reads_a_body(monkeypatch):
    """Why only the upload routes need a gate: a body sent to any other route is never asked for.
    (What "/api/verify/" gets depends on whether the web app has been built: a redirect without
    it, 405 with it. Neither reads the body.)"""
    megabyte = b"0" * (1024 * 1024)
    for method, path in [("POST", "/api/scenarios/poisoned-invoice/verify"), ("POST", "/api/scenarios/poisoned-invoice/agent"),
                         ("GET", "/api/health"), ("POST", "/api/health"), ("POST", "/api/verify/"), ("PUT", "/api/verify")]:
        _, _, _, taken = _as_a_server_would(method, path, {"transfer-encoding": "chunked"}, [megabyte] * 50)
        assert taken == [], (method, path)
    assert api._uploads.in_flight == 0


def _counted(method: str, path: str, root_path: str = "") -> bool:
    return api._takes_a_body({"type": "http", "method": method, "path": root_path + path, "root_path": root_path})


def test_the_gate_counts_what_the_router_gives_to_an_upload_route():
    assert _counted("POST", "/api/verify") and _counted("POST", "/api/agent")
    for method, path in [("GET", "/api/verify"), ("PUT", "/api/verify"), ("HEAD", "/api/agent"), ("POST", "/api/verify/"),
                         ("POST", "/api/verifyx"), ("POST", "/API/verify"), ("POST", "//api/verify"), ("POST", "/x/api/verify"),
                         ("POST", "/api/health"), ("GET", "/api/health"), ("POST", "/api/scenarios/poisoned-invoice/verify"),
                         ("POST", "/api/scenarios/poisoned-invoice/agent"), ("POST", "/api/benchmark"), ("POST", "/")]:
        assert not _counted(method, path), (method, path)


def test_an_upload_is_counted_when_the_app_runs_under_a_path_prefix(monkeypatch):
    """Behind a proxy that mounts the app at /x, uvicorn hands over the path /x/api/verify and
    the router strips the prefix before it matches. A gate with its own list of paths let
    every such upload through, uncounted and uncapped."""
    assert _counted("POST", "/api/verify", root_path="/x") and not _counted("POST", "/api/health", root_path="/x")
    megabyte = b"0" * (1024 * 1024)
    status, _, body, taken = _as_a_server_would("POST", "/api/verify", {**_FORM, "transfer-encoding": "chunked"},
                                                [_FILE_PART] + [megabyte] * 40, root_path="/x")
    assert (status, body) == (413, {"detail": api.TOO_LARGE_MESSAGE})
    assert sum(taken) <= api.MAX_BODY_BYTES + len(megabyte)  # cut off at the cap, not read to the end
    monkeypatch.setattr(api._uploads, "in_flight", api._uploads.limit)
    status, headers, body, taken = _as_a_server_would("POST", "/api/verify", {**_FORM, "transfer-encoding": "chunked"},
                                                      [megabyte], root_path="/x")
    assert (status, headers.get("retry-after"), taken) == (503, str(api.RETRY_AFTER_SECONDS), [])


def test_a_new_route_that_takes_a_file_is_counted_without_being_listed(monkeypatch):
    """Nobody has to remember to tell the gate about a new upload route, whatever its path."""
    from fastapi import File, UploadFile

    def extra(name: str, file: UploadFile = File(...)) -> dict:
        return {"name": name}

    routes = api.app.router.routes
    before = list(routes)
    api.app.add_api_route("/api/extra/{name}", extra, methods=["POST"])
    try:
        assert _counted("POST", "/api/extra/abc") and not _counted("GET", "/api/extra/abc")
        monkeypatch.setattr(api._uploads, "in_flight", api._uploads.limit)
        status, _, body, taken = _as_a_server_would("POST", "/api/extra/abc", {**_FORM, "transfer-encoding": "chunked"},
                                                    [b"0" * 1024] * 5)
        assert (status, body, taken) == (503, {"detail": api.BUSY_MESSAGE}, [])
    finally:
        routes[:] = before
    assert not _counted("POST", "/api/extra/abc")


def test_no_route_can_read_a_body_by_hand():
    """The gate counts a request when its route declares a body (a File, Form or Body parameter).
    A route that took the raw Request could read a body by hand, which nothing would count or
    cap. If you need such a route, extend _takes_a_body first."""
    from fastapi.routing import APIRoute
    from starlette.routing import Route

    def takes_the_request(dependant) -> bool:
        return bool(dependant.request_param_name or dependant.http_connection_param_name
                    or any(takes_the_request(d) for d in dependant.dependencies))

    by_hand = [route.path for route in api.app.routes if isinstance(route, APIRoute) and takes_the_request(route.dependant)]
    assert by_hand == []
    # Anything that is not a FastAPI route gets the raw Request too. Only FastAPI's own pages may be.
    others = {route.path for route in api.app.routes if not isinstance(route, APIRoute)}
    assert all(isinstance(route, (APIRoute, Route)) for route in api.app.routes)
    assert others <= {"/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc"}


def test_a_refused_upload_still_carries_the_cors_header(client, monkeypatch):
    """The dev web app runs on another port. Without this header its browser shows a network
    error instead of our "busy" message."""
    monkeypatch.setattr(api._uploads, "in_flight", api._uploads.limit)
    r = client.post("/api/verify", files={"file": ("a.pdf", make_pdf(), "application/pdf")},
                    headers={"Origin": "http://localhost:5173"})
    assert r.status_code == 503
    assert r.headers["access-control-allow-origin"] == "http://localhost:5173"


def test_a_crashed_upload_gives_its_place_back(monkeypatch):
    monkeypatch.setenv("TWOFACE_MOCK", "1")

    def crash(*args):
        raise RuntimeError("the engine fell over")

    monkeypatch.setattr(api, "_build_response", crash)  # after the PDF was read: an error nobody expects
    client = TestClient(api.app, raise_server_exceptions=False)
    assert _upload(client).status_code == 500
    assert api._uploads.in_flight == 0


def test_health_does_not_wait_for_the_pdf_lock(monkeypatch):
    """Real mode, engine already probed: /api/health must not touch the lock at all."""
    monkeypatch.delenv("TWOFACE_MOCK", raising=False)
    monkeypatch.setattr(api, "_engine_ok", True)
    held, release = threading.Event(), threading.Event()

    def hold_the_lock():
        with api._pdf_lock:
            held.set()
            release.wait(10)

    holder = threading.Thread(target=hold_the_lock)
    holder.start()
    try:
        assert held.wait(5)
        with ThreadPoolExecutor(1) as pool:
            r = pool.submit(TestClient(api.app).get, "/api/health").result(timeout=2)
        assert r.status_code == 200 and r.json()["mock"] is False
    finally:
        release.set()
        holder.join()


def test_startup_probes_the_engine(monkeypatch):
    monkeypatch.delenv("TWOFACE_MOCK", raising=False)
    monkeypatch.setattr(api, "_engine_ok", None)
    with TestClient(api.app) as started:  # `with` runs the app's startup, like uvicorn does
        assert api._engine_ok is True  # known before the first request
        assert started.get("/api/health").json()["mock"] is False


def test_two_cold_requests_build_a_scenario_once(client, monkeypatch):
    slow_started, release = threading.Event(), threading.Event()
    real = api._scenario_assets
    calls = []

    def counting(scenario_id):
        calls.append(scenario_id)
        slow_started.set()
        release.wait(10)
        return real(scenario_id)

    monkeypatch.setattr(api, "_scenario_assets", counting)
    with client, ThreadPoolExecutor(2) as pool:
        a = pool.submit(client.post, "/api/scenarios/benign-invoice/verify")
        assert slow_started.wait(5)
        b = pool.submit(client.post, "/api/scenarios/benign-invoice/verify")
        time.sleep(0.2)  # the second request is now waiting for the lock
        release.set()
        assert a.result(timeout=20).status_code == 200 and b.result(timeout=20).status_code == 200
    assert calls == ["benign-invoice"]
