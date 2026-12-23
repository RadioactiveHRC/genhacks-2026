"""The gate in front of the app: how many uploads may be inside at once, how big, how slow.

FastAPI receives an upload completely before it calls a route, so none of these limits can
live in a route. twoface/api.py puts UploadGate around the whole app, hands it the app's
router, and owns the queue that the gate counts in.
"""

from __future__ import annotations

import asyncio
import threading
import time
from typing import Sequence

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
# inside the server (being received, waiting, or being checked) is the most we hold; the next
# one gets a 503 straight away. A longer queue only makes people wait for a timeout, and every
# upload we hold is a temp file.
MAX_UPLOADS_IN_FLIGHT = 3
RETRY_AFTER_SECONDS = 5
BUSY_MESSAGE = "TwoFace is busy checking other PDFs. Try again in a few seconds."
# How long an upload may take to arrive, and how long it may send nothing at all. A phone that
# drops off the network half-way never says goodbye; without a limit its upload would hold one
# of the three places until a restart.
UPLOAD_SECONDS = 120
UPLOAD_IDLE_SECONDS = 20
TOO_SLOW_MESSAGE = "The upload took too long to arrive. Try again."


class UploadQueue:
    """Counts the uploads that the app is working on: being received, waiting for the PDF lock,
    or being checked."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.in_flight = 0
        self._guard = threading.Lock()

    def enter(self) -> bool:
        """Take a place if one is free. Every True must be paired with one leave()."""
        with self._guard:
            if self.in_flight >= self.limit:
                return False
            self.in_flight += 1
            return True

    def leave(self) -> None:
        with self._guard:
            self.in_flight -= 1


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

    A request holds its place from its headers until its answer starts to go out. By then the
    PDF work is over, so someone who reads the answer slowly does not keep others waiting.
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
        left = False

        def leave() -> None:
            nonlocal left
            if not left:
                left = True
                self.queue.leave()

        async def send_and_leave(message: Message) -> None:
            if message["type"] == "http.response.start":
                leave()
            await send(message)

        try:
            await self.app(scope, _capped(receive), send_and_leave)
        finally:
            leave()  # also when the app failed before it could answer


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


def _capped(receive: Receive) -> Receive:
    """`receive`, but it stops a body that grows past the cap, takes too long to arrive, or
    goes quiet. Nothing else can count a body: its declared size may be missing or untrue.
    The limits end with the body: later calls (the app asking whether the client has gone)
    pass straight through."""
    seen = 0
    complete = False
    deadline = time.monotonic() + UPLOAD_SECONDS

    async def capped() -> Message:
        nonlocal seen, complete
        if complete:
            return await receive()
        patience = min(UPLOAD_IDLE_SECONDS, max(0.0, deadline - time.monotonic()))
        # An HTTPException is the one error FastAPI passes on unchanged while it reads a body.
        try:
            message = await asyncio.wait_for(receive(), patience)
        except TimeoutError:
            raise HTTPException(408, TOO_SLOW_MESSAGE) from None
        if message["type"] != "http.request":
            complete = True  # the client went away
            return message
        seen += len(message.get("body", b""))
        if seen > MAX_BODY_BYTES:
            raise HTTPException(413, TOO_LARGE_MESSAGE)
        complete = not message.get("more_body", False)
        return message

    return capped
