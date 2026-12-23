"""The queue of uploads and the gate in front of the app (twoface/gate.py): one PDF is checked
at a time, three uploads may be inside the server, and the rest are refused before they are read."""

import asyncio
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from tests.api.test_api import _upload, client, make_pdf  # noqa: F401  (client is a fixture)
from twoface import api, gate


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


@pytest.mark.parametrize("route", ["/api/verify", "/api/agent"])
def test_a_full_queue_turns_the_next_upload_away(client, monkeypatch, route):
    slow = _SlowPdf(monkeypatch)
    limit = gate.MAX_UPLOADS_IN_FLIGHT
    with client, ThreadPoolExecutor(limit + 1) as pool:
        queued = [pool.submit(_upload, client, route) for _ in range(limit)]
        assert _wait_for(lambda: api._uploads.in_flight == limit)  # one inside the lock, the rest waiting
        try:
            extra = pool.submit(_upload, client, route).result(timeout=5)
            assert extra.status_code == 503
            assert extra.headers["retry-after"] == str(gate.RETRY_AFTER_SECONDS)
            assert extra.json()["detail"] == gate.BUSY_MESSAGE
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
    assert (status, body) == (503, {"detail": gate.BUSY_MESSAGE})
    assert headers["retry-after"] == str(gate.RETRY_AFTER_SECONDS)
    assert taken == []  # not one byte of the body was asked for
    assert api._uploads.in_flight == api._uploads.limit  # and it took no place


def test_a_body_declared_too_big_is_refused_before_reading_it(monkeypatch):
    too_big = {**_FORM, "content-length": str(gate.MAX_BODY_BYTES + 1)}
    status, _, body, taken = _as_a_server_would("POST", "/api/verify", too_big, [_FILE_PART])
    assert (status, body, taken) == (413, {"detail": gate.TOO_LARGE_MESSAGE}, [])
    assert api._uploads.in_flight == 0
    # A full queue does not change the answer: "too large" will still be true on a retry.
    monkeypatch.setattr(api._uploads, "in_flight", api._uploads.limit)
    assert _as_a_server_would("POST", "/api/verify", too_big, [_FILE_PART])[0] == 413
    monkeypatch.undo()
    # The largest body that is allowed gets past the gate (and then fails as a broken form, not as "too large").
    at_the_cap = {**_FORM, "content-length": str(gate.MAX_BODY_BYTES)}
    status, _, _, taken = _as_a_server_would("POST", "/api/verify", at_the_cap, [_FILE_PART])
    assert status != 413 and taken == [len(_FILE_PART)]
    assert api._uploads.in_flight == 0


def test_a_body_with_no_declared_size_is_cut_off_at_the_cap():
    """A chunked upload names no size, so only counting it as it arrives can stop it."""
    megabyte = b"0" * (1024 * 1024)
    endless = [_FILE_PART] + [megabyte] * 50
    status, _, body, taken = _as_a_server_would("POST", "/api/verify", {**_FORM, "transfer-encoding": "chunked"}, endless)
    assert (status, body) == (413, {"detail": gate.TOO_LARGE_MESSAGE})
    assert gate.MAX_BODY_BYTES < sum(taken) <= gate.MAX_BODY_BYTES + len(megabyte)  # stopped at the first piece over the cap
    assert api._uploads.in_flight == 0  # its place was given back
    # A body of exactly the cap is not "too large" (it then fails as a form that never ends).
    exactly = [_FILE_PART, b"0" * (gate.MAX_BODY_BYTES - len(_FILE_PART))]
    status, _, _, taken = _as_a_server_would("POST", "/api/verify", {**_FORM, "transfer-encoding": "chunked"}, exactly)
    assert status != 413 and sum(taken) == gate.MAX_BODY_BYTES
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
    assert (status, body) == (413, {"detail": gate.TOO_LARGE_MESSAGE})
    assert gate.MAX_BODY_BYTES < sum(taken) <= gate.MAX_BODY_BYTES + len(megabyte)  # cut off at the cap
    assert api._uploads.in_flight == 0
    # And with the queue full it is turned away unread, like any other upload.
    monkeypatch.setattr(api._uploads, "in_flight", api._uploads.limit)
    status, _, body, taken = _as_a_server_would("POST", "/api/verify", headers, [_FILE_PART, megabyte])
    assert (status, body, taken) == (503, {"detail": gate.BUSY_MESSAGE}, [])


@pytest.mark.parametrize("declared", ["9" * 13, "9" * 5000, "0" * 20 + str(gate.MAX_BODY_BYTES + 1)])
def test_an_absurd_declared_size_is_just_too_large(declared):
    """Python refuses to turn a string of more than 4300 digits into a number. The gate must
    answer 413, not fall over, whatever the server in front of it let through."""
    status, _, body, taken = _as_a_server_would("POST", "/api/verify", {**_FORM, "content-length": declared}, [_FILE_PART])
    assert (status, body, taken) == (413, {"detail": gate.TOO_LARGE_MESSAGE}, [])


def test_a_declared_size_with_leading_zeros_is_read_as_a_number():
    padded = {**_FORM, "content-length": "0" * 20 + str(len(_FILE_PART))}
    status, _, _, taken = _as_a_server_would("POST", "/api/verify", padded, [_FILE_PART])
    assert status != 413 and taken == [len(_FILE_PART)]


def test_a_stalled_upload_gives_its_place_back(monkeypatch):
    """A phone that drops off the network half-way never says goodbye. Its upload must not
    hold one of the three places until a restart."""
    monkeypatch.setattr(gate, "UPLOAD_SECONDS", 0.2)
    started = time.monotonic()
    status, _, body, taken = _as_a_server_would("POST", "/api/verify", {**_FORM, "content-length": "4000000"},
                                                [_FILE_PART, b"%PDF-1.4"], stall=30)
    assert (status, body) == (408, {"detail": gate.TOO_SLOW_MESSAGE})
    assert time.monotonic() - started < 5  # it did not wait for the client
    assert taken == [len(_FILE_PART), 8]
    assert api._uploads.in_flight == 0


def test_an_upload_that_goes_quiet_gives_its_place_back(monkeypatch):
    """The whole upload may take two minutes, which is too long to wait for a connection that
    has stopped sending. Silence has its own, shorter limit."""
    monkeypatch.setattr(gate, "UPLOAD_IDLE_SECONDS", 0.2)
    started = time.monotonic()
    status, _, body, taken = _as_a_server_would("POST", "/api/verify", {**_FORM, "content-length": "4000000"},
                                                [_FILE_PART, b"%PDF-1.4"], stall=30)
    assert (status, body) == (408, {"detail": gate.TOO_SLOW_MESSAGE})
    assert time.monotonic() - started < 5
    assert taken == [len(_FILE_PART), 8]
    assert api._uploads.in_flight == 0


def test_an_upload_that_keeps_sending_still_has_to_finish_in_time(monkeypatch):
    """The silence limit alone would let a sender hold a place for ever with a byte now and
    then. The limit on the whole upload does not care how lively the sender is."""
    monkeypatch.setattr(gate, "UPLOAD_SECONDS", 0.5)
    pieces = [_FILE_PART] + [b"0"] * 200  # a piece every 50 ms: never quiet, never finished
    started = time.monotonic()
    status, _, body, taken = _as_a_server_would("POST", "/api/verify", {**_FORM, "content-length": "4000000"},
                                                pieces, pause=0.05, stall=30)
    assert (status, body) == (408, {"detail": gate.TOO_SLOW_MESSAGE})
    assert time.monotonic() - started < 5 and len(taken) < len(pieces)  # cut off long before the pieces ran out
    assert api._uploads.in_flight == 0


def test_a_slow_but_steady_upload_is_not_cut_off(monkeypatch):
    """The silence limit is about one gap, not about the whole upload: a slow connection that
    keeps sending must get through."""
    monkeypatch.setenv("TWOFACE_MOCK", "1")
    monkeypatch.setattr(gate, "UPLOAD_IDLE_SECONDS", 1.0)
    body = _FILE_PART + make_pdf() + b"\r\n--xyz--\r\n"
    sixth = len(body) // 6
    pieces = [body[i * sixth:(i + 1) * sixth] for i in range(5)] + [(body[5 * sixth:], "end")]
    started = time.monotonic()
    status, _, _, taken = _as_a_server_would("POST", "/api/verify", {**_FORM, "content-length": str(len(body))},
                                             pieces, pause=0.25)
    assert status == 200 and sum(taken) == len(body)
    assert time.monotonic() - started > gate.UPLOAD_IDLE_SECONDS  # it took longer in all than one silence may last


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
        capped = gate._capped(receive)
        return [await capped(), await capped()]

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(gate, "UPLOAD_SECONDS", limit)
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
