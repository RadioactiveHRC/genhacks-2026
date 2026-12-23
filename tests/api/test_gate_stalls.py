"""Clients that stall, trickle or walk away must not keep honest uploads out (twoface/gate.py).

Each test drives the app over ASGI with several connections open in one event loop, the way
uvicorn would: a connection sends what it is told to, then stays silent until it hangs up."""

import asyncio
import json
import threading
from pathlib import Path

import pytest

from tests.api.test_api import make_pdf
from tests.api.test_gate import _FILE_PART, _FORM
from twoface import api, gate

_WHOLE = _FILE_PART + make_pdf() + b"\r\n--xyz--\r\n"


@pytest.fixture(autouse=True)
def _mock_engine(monkeypatch):
    monkeypatch.setenv("TWOFACE_MOCK", "1")


class _Connection:
    """One client of POST /api/verify, from the server's side of it."""

    def __init__(self) -> None:
        self.inbox: asyncio.Queue = asyncio.Queue()
        self.sent: list[dict] = []
        self.asked = 0  # how often the app asked for more of the request
        scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "scheme": "http",
                 "path": "/api/verify", "raw_path": b"/api/verify", "query_string": b"", "root_path": "",
                 "headers": [(k.encode(), v.encode()) for k, v in _FORM.items()],
                 "client": ("127.0.0.1", 1234), "server": ("testserver", 80)}
        self.task = asyncio.ensure_future(api.app(scope, self._receive, self._send))

    async def _receive(self) -> dict:
        self.asked += 1
        return await self.inbox.get()

    async def _send(self, message: dict) -> None:
        self.sent.append(message)

    def send(self, body: bytes, more: bool = True) -> "_Connection":
        self.inbox.put_nowait({"type": "http.request", "body": body, "more_body": more})
        return self

    def send_all(self) -> "_Connection":
        return self.send(_WHOLE, more=False)

    def hang_up(self) -> None:
        self.inbox.put_nowait({"type": "http.disconnect"})

    async def answer(self, within: float = 5.0) -> tuple[int, dict, dict]:
        await asyncio.wait_for(asyncio.shield(self.task), within)
        start = next(m for m in self.sent if m["type"] == "http.response.start")
        body = b"".join(m.get("body", b"") for m in self.sent if m["type"] == "http.response.body")
        return start["status"], {k.decode(): v.decode() for k, v in start["headers"]}, json.loads(body)


async def _until(condition, seconds: float = 5.0) -> None:
    async def poll() -> None:
        while not condition():
            await asyncio.sleep(0.01)

    await asyncio.wait_for(poll(), seconds)


def _empty() -> None:
    queue = api._uploads
    assert (getattr(queue, "arriving", 0), queue.in_flight) == (0, 0)


class _HeldCheck:
    """The check of the first upload stays busy until .release is set; .calls counts checks."""

    def __init__(self, monkeypatch) -> None:
        self.release, self.calls = threading.Event(), 0
        real = api.extract_text

        def held(*args):
            self.calls += 1
            self.release.wait(10)
            return real(*args)

        monkeypatch.setattr(api, "extract_text", held)


@pytest.mark.parametrize("sends", [b"", _FILE_PART + b"%PDF-1.4"], ids=["headers only", "part of the file"])
def test_stalled_uploads_do_not_shut_out_an_honest_one(sends):
    async def scenario():
        stalled = [_Connection() for _ in range(gate.MAX_UPLOADS_ARRIVING - 1)]
        if sends:
            for c in stalled:
                c.send(sends)
        await _until(lambda: all(c.asked for c in stalled))
        status, _, _ = await _Connection().send_all().answer()
        assert status == 200
        assert not any(c.task.done() for c in stalled)  # it got in while they were all still there
        for c in stalled:
            c.hang_up()
        await asyncio.gather(*(c.task for c in stalled))

    asyncio.run(scenario())
    _empty()


def test_when_stalls_fill_every_arriving_place_they_are_soon_dropped(monkeypatch):
    monkeypatch.setattr(gate, "UPLOAD_IDLE_SECONDS", 0.4)

    async def scenario():
        stalled = [_Connection() for _ in range(gate.MAX_UPLOADS_ARRIVING)]
        await _until(lambda: all(c.asked for c in stalled))
        refused = _Connection().send_all()
        status, headers, body = await refused.answer()
        assert (status, body, refused.asked) == (503, {"detail": gate.BUSY_MESSAGE}, 0)  # not a byte read
        for c in stalled:
            status, headers, body = await c.answer()
            assert (status, body) == (408, {"detail": gate.TOO_SLOW_MESSAGE})
            assert headers["connection"] == "close"  # the server drops the dead connection too
        assert (await _Connection().send_all().answer())[0] == 200

    asyncio.run(scenario())
    _empty()


async def _feed(connection: _Connection, piece: bytes, every: float, times: int) -> None:
    for _ in range(times):
        if connection.task.done():
            return
        connection.send(piece)
        await asyncio.sleep(every)


def test_a_trickle_is_dropped_long_before_the_whole_upload_limit(monkeypatch):
    """A byte now and then is never silent for long. It must not earn the whole minute."""
    monkeypatch.setattr(gate, "UPLOAD_GRACE_SECONDS", 0.3)

    async def scenario():
        slow = _Connection().send(_FILE_PART)
        feeder = asyncio.ensure_future(_feed(slow, b"0", 0.05, 200))  # 10 s of trickle
        status, _, body = await slow.answer(within=3)
        assert (status, body) == (408, {"detail": gate.TOO_SLOW_MESSAGE})
        await feeder

    asyncio.run(scenario())
    _empty()


def test_a_sender_that_keeps_up_earns_more_than_the_grace(monkeypatch):
    monkeypatch.setattr(gate, "UPLOAD_GRACE_SECONDS", 0.3)
    piece = b"0" * (2 * gate.UPLOAD_MIN_BYTES_PER_SECOND)  # pays for 2 s, sent every 0.1 s

    async def scenario():
        honest = _Connection().send(_FILE_PART + make_pdf())
        await _feed(honest, piece, 0.1, 8)  # 0.8 s: well past the grace
        assert not honest.task.done()
        honest.send(b"\r\n--xyz--\r\n", more=False)
        assert (await honest.answer())[0] == 200

    asyncio.run(scenario())
    _empty()


def test_an_upload_abandoned_half_way_gives_its_place_back_at_once():
    async def scenario():
        gone = _Connection().send(_FILE_PART)
        await _until(lambda: gone.asked == 2)
        gone.hang_up()
        await asyncio.wait_for(gone.task, 2)

    asyncio.run(scenario())
    _empty()


def test_an_upload_abandoned_while_it_waits_is_not_checked(monkeypatch):
    """It had sent everything and was waiting for its turn when its sender left. It used to
    keep its place, and the server then checked a file that nobody was waiting for."""
    held = _HeldCheck(monkeypatch)

    async def scenario():
        first = _Connection().send_all()
        await _until(lambda: held.calls == 1)
        leavers = [_Connection().send_all(), _Connection().send_all()]
        await _until(lambda: api._uploads.in_flight == 3)
        try:
            for c in leavers:
                c.hang_up()
            await _until(lambda: api._uploads.in_flight == 1, 2)  # while the first is still being checked
            after = _Connection().send_all()
            await _until(lambda: api._uploads.in_flight == 2)
        finally:
            held.release.set()
        assert (await first.answer())[0] == 200 and (await after.answer())[0] == 200
        await asyncio.gather(*(c.task for c in leavers))

    asyncio.run(scenario())
    assert held.calls == 2  # the first and the one that stayed
    _empty()


def test_an_upload_that_arrives_to_a_full_queue_is_told_to_come_back(monkeypatch):
    """Places for checking are taken when a body is complete, not when it starts. One more
    than there are places can therefore arrive; it gets the same 503 as any other."""
    held = _HeldCheck(monkeypatch)

    async def scenario():
        limit = gate.MAX_UPLOADS_IN_FLIGHT
        connections = [_Connection() for _ in range(limit + 1)]
        await _until(lambda: api._uploads.arriving == limit + 1)
        for c in connections:
            c.send_all()
        try:
            status, headers, body = await connections[-1].answer()
            assert (status, body) == (503, {"detail": gate.BUSY_MESSAGE})
            assert headers["retry-after"] == str(gate.RETRY_AFTER_SECONDS)
            assert api._uploads.in_flight == limit
        finally:
            held.release.set()
        assert [(await c.answer())[0] for c in connections[:limit]] == [200] * limit

    asyncio.run(scenario())
    _empty()


def test_a_waiting_upload_that_the_server_cancels_does_not_keep_the_turn(monkeypatch):
    held = _HeldCheck(monkeypatch)

    async def scenario():
        first = _Connection().send_all()
        await _until(lambda: held.calls == 1)
        cancelled = _Connection().send_all()
        await _until(lambda: api._uploads.in_flight == 2)
        cancelled.task.cancel()
        await asyncio.gather(cancelled.task, return_exceptions=True)
        held.release.set()
        assert (await first.answer())[0] == 200
        assert (await _Connection().send_all().answer())[0] == 200

    asyncio.run(scenario())
    _empty()


def test_turns_are_given_in_the_order_of_arrival():
    async def scenario():
        queue, served = gate.UploadQueue(3), []
        assert queue.try_turn()

        async def wait(name: str) -> None:
            await queue.turn()
            served.append(name)
            queue.give_turn_back()

        waiting = [asyncio.ensure_future(wait(name)) for name in ("first", "second", "third")]
        await _until(lambda: len(queue._waiting) == 3)
        queue.give_turn_back()
        await asyncio.gather(*waiting)
        assert served == ["first", "second", "third"]
        assert queue.try_turn()  # free again

    asyncio.run(scenario())


@pytest.mark.parametrize("granted", [False, True], ids=["grant still on its way", "grant delivered"])
def test_a_turn_given_to_a_waiter_that_is_being_cancelled_is_passed_on(granted):
    """The turn and the hang-up can come in the same instant. A turn lost here would never
    come back, and no upload would be checked again until a restart."""
    async def scenario():
        queue = gate.UploadQueue(3)
        assert queue.try_turn()
        leaver = asyncio.ensure_future(queue.turn())
        await _until(lambda: len(queue._waiting) == 1)
        future = queue._waiting[0][1]
        queue.give_turn_back()  # to the leaver
        if granted:
            gate._grant(future)
        leaver.cancel()
        with pytest.raises(asyncio.CancelledError):
            await leaver
        assert queue.try_turn()

    asyncio.run(scenario())


def test_the_documented_limits_are_the_real_ones():
    api_md = (Path(__file__).resolve().parents[2] / "docs" / "API.md").read_text()
    for words in (f"{gate.MAX_UPLOADS_ARRIVING} uploads may be arriving",
                  f"{gate.UPLOAD_SECONDS} seconds to arrive",
                  f"quiet for more than {gate.UPLOAD_IDLE_SECONDS} seconds",
                  f"first {gate.UPLOAD_GRACE_SECONDS} seconds",
                  f"{gate.UPLOAD_MIN_BYTES_PER_SECOND // 1024} KB for each further second"):
        assert words in api_md, words
