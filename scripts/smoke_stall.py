"""The --hostile check of scripts/smoke.py for uploads that stop sending (twoface/gate.py).

Eight connections open an upload and then say nothing: four after the headers, four part-way
into the file. An honest upload must still be checked while they are there, and each of them
must get a 408. Three such connections used to get every other upload a 503 for 20 s. Behind a
proxy that holds an upload back until it is complete the stalls never reach the server, so
this only counts against a local server.
"""

from __future__ import annotations

import socket
import ssl
import time
from typing import Any
from urllib.parse import urlsplit

from smoke_pdfs import make_pdf

STALLS = 8
PATIENCE = 30.0  # well over the server's limit on silence (10 s)


def _stall(base: str, sends: bytes, timeout: float) -> socket.socket:
    url = urlsplit(base)
    sock = socket.create_connection((url.hostname, url.port or (443 if url.scheme == "https" else 80)), timeout=timeout)
    if url.scheme == "https":
        sock = ssl.create_default_context().wrap_socket(sock, server_hostname=url.hostname)
    sock.sendall((f"POST {url.path}/api/verify HTTP/1.1\r\nHost: {url.netloc}\r\n"
                  "Content-Type: multipart/form-data; boundary=twoface-smoke\r\n"
                  "Content-Length: 4000000\r\n\r\n").encode() + sends)
    return sock


def stalled_uploads(smoke: Any) -> tuple[bool, str]:
    part = b'--twoface-smoke\r\nContent-Disposition: form-data; name="file"; filename="a.pdf"\r\n\r\n%PDF-1.4\n'
    socks: list[socket.socket] = []
    try:
        for i in range(STALLS):
            socks.append(_stall(smoke.base, part if i % 2 else b"", PATIENCE))
        started = time.monotonic()
        time.sleep(0.5)  # let their headers arrive first
        honest = smoke.upload("/api/verify", make_pdf(1), "honest.pdf").status_code
        dropped = 0
        for sock in socks:
            try:
                dropped += b" 408 " in sock.recv(64)[:16]
            except OSError:
                pass
        took = time.monotonic() - started
    finally:
        for sock in socks:
            sock.close()
    ok = honest == 200 and dropped == STALLS and took < PATIENCE
    return ok, f"honest upload {honest}; {dropped} of {STALLS} stalled uploads got 408, all within {took:.0f}s"


def run(smoke: Any) -> None:
    smoke.check(f"{STALLS} uploads that stop sending: an honest one still gets in, and each is dropped with 408",
                lambda: stalled_uploads(smoke), required=smoke.local)
