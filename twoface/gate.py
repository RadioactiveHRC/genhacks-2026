"""The gate in front of the app: how many uploads may be inside at once, how big, how slow.

FastAPI receives an upload completely before it calls a route, so none of these limits can
live in a route. twoface/api.py puts UploadGate around the whole app, hands it the app's
router, and owns the queue that the gate counts in.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections import deque
from typing import Optional, Sequence

from fastapi import HTTPException
from fastapi.responses import JSONResponse
from starlette.datastructures import Headers
from starlette.routing import BaseRoute, Match, Route, Router
from starlette.types import ASGIApp, Message, Receive, Scope, Send

MAX_BYTES = 5 * 1024 * 1024  # the largest PDF an upload may hold
# A multipart body is a little bigger than the file inside it.
_MULTIPART_SLACK = 256 * 1024
MAX_BODY_BYTES = MAX_BYTES + _MULTIPART_SLACK
TOO_LARGE_MESSAGE = "File is larger than 5 MB."
# Uploads are checked one at a time (see _pdf_lock in twoface/api.py), so they queue. Three
# complete uploads (waiting, or being checked) is the most we hold; a longer queue only makes
# people wait for a timeout.
MAX_UPLOADS_IN_FLIGHT = 3
# Uploads still on their way are counted apart, so that a few connections which stop sending
# cannot use up the queue. Each holds at most 1 MB in memory and the rest in a temp file.
MAX_UPLOADS_ARRIVING = 12
RETRY_AFTER_SECONDS = 5
BUSY_MESSAGE = "TwoFace is busy checking other PDFs. Try again in a few seconds."
# How slowly an upload may arrive: in all, without sending anything, and on average. After the
# first GRACE seconds every further second has to be paid for with bytes, so a byte now and then
# does not earn the whole minute. A 5 MB file at 1 Mbit/s needs about 42 seconds.
UPLOAD_SECONDS = 60
UPLOAD_IDLE_SECONDS = 10
UPLOAD_GRACE_SECONDS = 10
UPLOAD_MIN_BYTES_PER_SECOND = 16 * 1024
TOO_SLOW_MESSAGE = "The upload took too long to arrive. Try again."


class UploadQueue:
    """Counts the uploads inside the app, and lets the complete ones through one at a time.

    An upload is `arriving` until its body is complete and `in_flight` from then on. It waits
    for its turn here, in the event loop, and not on the PDF lock in a worker thread: a thread
    cannot be told that the client has gone, so an abandoned upload kept its place and was
    checked for nobody.
    """

    def __init__(self, limit: int, arriving_limit: int = MAX_UPLOADS_ARRIVING) -> None:
        self.limit = limit
        self.arriving_limit = arriving_limit
        self.in_flight = 0
        self.arriving = 0
        self._guard = threading.Lock()
        self._turn_taken = False
        self._waiting: deque[tuple[asyncio.AbstractEventLoop, asyncio.Future]] = deque()

    def enter(self) -> bool:
        """May another upload start to arrive? Every True must be paired with one leave()."""
        with self._guard:
            if self.in_flight >= self.limit or self.arriving >= self.arriving_limit:
                return False
            self.arriving += 1
            return True

    def arrived(self) -> bool:
        """The body is complete: move it into the queue for checking, if that has room."""
        with self._guard:
            if self.in_flight >= self.limit:
                return False
            self.arriving -= 1
            self.in_flight += 1
            return True

    def leave(self, arrived: bool) -> None:
        with self._guard:
            if arrived:
                self.in_flight -= 1
            else:
                self.arriving -= 1

    def try_turn(self) -> bool:
        with self._guard:
            taken, self._turn_taken = self._turn_taken, True
            return not taken

    async def turn(self) -> None:
        """Wait for the turn, first come first served. Pair with give_turn_back()."""
        loop = asyncio.get_running_loop()
        with self._guard:
            if not self._turn_taken:
                self._turn_taken = True
                return
            waiter = (loop, loop.create_future())
            self._waiting.append(waiter)
        try:
            await waiter[1]
        except asyncio.CancelledError:
            with self._guard:
                still_waiting = waiter in self._waiting
                if still_waiting:
                    self._waiting.remove(waiter)
            if not still_waiting:  # the turn was already on its way to us: pass it on
                self.give_turn_back()
            raise

    def give_turn_back(self) -> None:
        with self._guard:
            while self._waiting:
                loop, future = self._waiting.popleft()
                if not loop.is_closed():
                    loop.call_soon_threadsafe(_grant, future)
                    return
            self._turn_taken = False


def _grant(future: asyncio.Future) -> None:
    if not future.done():
        future.set_result(None)


class _Place:
    """What one upload holds of the queue, from its headers until its answer starts."""

    def __init__(self, queue: UploadQueue) -> None:
        self.queue = queue
        self.arrived = self.has_turn = self.left = False

    async def wait_for_turn(self, receive: Receive, size: int) -> bool:
        """Called with the body complete (size bytes). False if the client left while waiting."""
        if not self.queue.arrived():
            raise HTTPException(503, BUSY_MESSAGE, headers={"Retry-After": str(RETRY_AFTER_SECONDS)})
        self.arrived = True
        if size > MAX_BYTES:
            # Longer than a whole allowed file, so most likely refused for its size: the route
            # does that without the PDF lock, and it should not have to wait to be told so.
            return True
        if self.queue.try_turn():
            self.has_turn = True
            return True
        turn = asyncio.ensure_future(self.queue.turn())
        gone = asyncio.ensure_future(_hung_up(receive))
        try:
            await asyncio.wait({turn, gone}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            turn.cancel()  # does nothing to a task that has finished
            gone.cancel()
            await asyncio.wait({turn, gone})
            self.has_turn = not turn.cancelled() and turn.exception() is None
        return gone.cancelled()

    def leave(self) -> None:
        if self.left:
            return
        self.left = True
        if self.has_turn:
            self.queue.give_turn_back()
        self.queue.leave(self.arrived)


async def _hung_up(receive: Receive) -> None:
    """Returns when the client has gone. After a complete body there is no other news."""
    while (await receive())["type"] != "http.disconnect":
        pass


class UploadGate:
    """Decides, before any of the body is read, whether an upload may come in.

    FastAPI receives an upload completely, into a temp file, before it calls our route, so a
    check inside the route came too late: 40 uploads at once were all received in full (up to
    5 MB each) before 37 of them were told that the server was busy. This wraps the whole app.
    Its answer goes out before the body is read, and uvicorn then throws the unread body away
    as it arrives.

    What counts as an upload is decided by the route alone, and the router is asked which
    route that is (_takes_a_body). The headers are not asked whether there is a body: a body
    can be announced in more than one way (two Transfer-Encoding headers, for one), and a
    request we took for empty would be read in full, uncounted.

    A request holds a place from its headers until its answer starts to go out. By then the
    PDF work is over, so someone who reads the answer slowly does not keep others waiting.
    While its body is arriving it takes one of the `arriving` places; once complete, one of the
    queue's, and it reaches its route when its turn comes (see UploadQueue).
    """

    def __init__(self, app: ASGIApp, queue: UploadQueue, router: Router) -> None:
        self.app = app
        self.queue = queue
        self.router = router  # the app's own router: its routes are read anew for every request

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not _takes_a_body(scope, self.router.routes):
            await self.app(scope, receive, send)  # no other route keeps a body: nothing to hold or to count
            return
        # A declared size is only a shortcut to an early answer. _capped counts what really arrives.
        declared = Headers(scope=scope).get("content-length", "").lstrip("0")
        if declared.isdecimal() and (len(declared) > 12 or int(declared) > MAX_BODY_BYTES):
            await JSONResponse({"detail": TOO_LARGE_MESSAGE}, status_code=413)(scope, receive, send)
            return
        if not self.queue.enter():
            busy = JSONResponse({"detail": BUSY_MESSAGE}, status_code=503,
                                headers={"Retry-After": str(RETRY_AFTER_SECONDS)})
            await busy(scope, receive, send)
            return
        place = _Place(self.queue)

        async def send_and_leave(message: Message) -> None:
            if message["type"] == "http.response.start":
                place.leave()
            await send(message)

        try:
            await self.app(scope, _capped(receive, place), send_and_leave)
        finally:
            place.leave()  # also when the app failed before it could answer


def _takes_a_body(scope: Scope, routes: Sequence[BaseRoute]) -> bool:
    """Will the router hand this request to a route that reads a body?

    The gate has to count exactly the requests whose body FastAPI is about to read. A list of
    paths kept here would only be a guess at what the router does, and the guess was wrong
    once: under a path prefix (uvicorn --root-path) the router strips the prefix and the list
    did not. So this runs the router's own matching. The first route that matches in full
    gets the request, and FastAPI reads a body only for a route that declares one (a File,
    Form or Body parameter). A new upload route added to the app is therefore counted
    without being listed anywhere.

    Two things cannot be seen from here. A mounted app or an included router keeps its routes
    to itself, so every request it takes is counted, body or not: too careful, never too
    lax. And a route that reads the raw Request by hand, or through a route class of its
    own, declares no body at all. tests/api fails if either kind is added.
    """
    for route in routes:
        match, _ = route.matches(scope)
        if match is Match.FULL:
            return not isinstance(route, Route) or getattr(route, "body_field", None) is not None
    return False


def _capped(receive: Receive, place: Optional[_Place] = None) -> Receive:
    """`receive`, but it stops a body that grows past the cap, takes too long to arrive, goes
    quiet or trickles in; and it hands a complete body on only when the upload's turn has come.
    Nothing else can count a body: its declared size may be missing or untrue. The limits end
    with the body: later calls (the app asking whether the client has gone) pass straight
    through."""
    seen = 0
    complete = False
    started = time.monotonic()

    async def capped() -> Message:
        nonlocal seen, complete
        if complete:
            return await receive()
        earned = UPLOAD_GRACE_SECONDS + seen / UPLOAD_MIN_BYTES_PER_SECOND
        left = started + min(UPLOAD_SECONDS, earned) - time.monotonic()
        # An HTTPException is the one error FastAPI passes on unchanged while it reads a body.
        try:
            message = await asyncio.wait_for(receive(), min(UPLOAD_IDLE_SECONDS, max(0.0, left)))
        except TimeoutError:
            # "close": the rest of this body is not wanted, and the connection may be dead.
            raise HTTPException(408, TOO_SLOW_MESSAGE, headers={"Connection": "close"}) from None
        if message["type"] != "http.request":
            complete = True  # the client went away
            return message
        seen += len(message.get("body", b""))
        if seen > MAX_BODY_BYTES:
            raise HTTPException(413, TOO_LARGE_MESSAGE)
        complete = not message.get("more_body", False)
        if complete and place is not None and not await place.wait_for_turn(receive, seen):
            return {"type": "http.disconnect"}  # the route is not run for a client that has gone
        return message

    return capped
