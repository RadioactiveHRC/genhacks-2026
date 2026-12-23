"""What scripts/smoke.py --hostile checks of the upload sandbox (twoface/sandbox.py).

Kept apart from smoke.py so that file stays readable; run smoke.py, not this.
"""

from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from typing import Any, Callable, Iterator

import httpx

from smoke_pdfs import (make_hidden_text_bomb, make_jpeg_bomb, make_jpx_bomb, make_long_string_pdf, make_pdf,
                        make_stalling_pdf)

MEMORY = "needs more memory than this server gives one file"
TOO_LONG = "took longer than"
TOO_BIG = "grew larger than this server sends"
# what is uploaded, how to build it, and the reasons that are right for refusing it
BOMBS: list[tuple[str, Callable[[], bytes], tuple[str, ...]]] = [
    ("a JPEG 2000 picture declared 16,000 x 16,000", make_jpx_bomb, (MEMORY,)),
    ("a progressive JPEG declared 60,000 x 60,000", make_jpeg_bomb, (MEMORY,)),
    ("hidden text that a character map turns into 51 million characters", make_hidden_text_bomb, (MEMORY, TOO_BIG)),
    ("a string of 3,000,000 characters", make_long_string_pdf, (MEMORY,)),
    ("400 knockout transparency groups on each of 5 pages", make_stalling_pdf, (TOO_LONG,)),
]
SCENARIOS = ("poisoned-invoice", "poisoned-paystub", "benign-invoice")
NOT_SENT = "not sent: /api/health does not say the sandbox is on, and a server without it does not survive these files"


def note(r: httpx.Response) -> str:
    """What an upload cost the server, from the header of its answer, for a check's detail."""
    cost = r.headers.get("x-twoface-sandbox")
    return f" [sandbox {cost}]" if cost else ""


@contextmanager
def watched_health(base: str) -> Iterator[list[tuple[Any, float]]]:
    """Ask /api/health every quarter second while the block runs, and once more after it."""
    seen: list[tuple[Any, float]] = []
    stop = threading.Event()

    def probe() -> None:
        with httpx.Client(base_url=base, timeout=30.0) as client:
            last = False
            while not last:
                last = stop.is_set()
                t = time.perf_counter()
                try:
                    status: Any = client.get("/api/health").status_code
                except Exception as exc:  # noqa: BLE001
                    status = type(exc).__name__
                seen.append((status, time.perf_counter() - t))
                stop.wait(0.25)

    prober = threading.Thread(target=probe)
    prober.start()
    try:
        yield seen
    finally:
        stop.set()
        prober.join()


def refused(smoke: Any, make: Callable[[], bytes], reasons: tuple[str, ...], limit: float) -> tuple[bool, str]:
    """A file that costs too much: a 422 that says so, soon, from a server that stays up."""
    data = make()
    with watched_health(smoke.base) as health:
        t = time.perf_counter()
        r = smoke.upload("/api/verify", data, "hostile.pdf")
        took = time.perf_counter() - t
    said = str(r.json().get("detail"))
    after = smoke.upload("/api/verify", make_pdf(1), "after.pdf")
    slowest = max(secs for _, secs in health)
    well = all(status == 200 for status, _ in health)
    ok = (r.status_code == 422 and any(reason in said for reason in reasons) and took < limit + 10
          and well and slowest < 1.0 and after.status_code == 200)
    return ok, (f"{len(data)} bytes -> {r.status_code} in {took:.1f}s: {said[:110]}; /api/health "
                f"{'ok' if well else 'FAILED'}, slowest {slowest:.2f}s over {len(health)} probes; "
                f"a normal upload afterwards: {after.status_code}{note(after)}")


def _disputed(report: dict) -> dict:
    return {f["name"]: (f["human_sees"], f["agent_reads"]) for f in report["fields"] if f["status"] != "MATCH"}


def same_as_scenario(smoke: Any, sid: str) -> tuple[bool, str]:
    """A demo PDF sent as an upload is checked in the sandbox; its scenario route checks it in
    the server. Both must say the same."""
    pdf = smoke.http.get(f"/api/scenarios/{sid}/pdf").content
    want = smoke.http.post(f"/api/scenarios/{sid}/verify").json()["report"]
    r = smoke.upload("/api/verify", pdf, f"{sid}.pdf")
    if r.status_code != 200:
        return False, f"{r.status_code} {r.text[:120]}"
    got = r.json()["report"]
    ok = got["verdict"] == want["verdict"] and _disputed(got) == _disputed(want)
    return ok, f"verdict {got['verdict']} (scenario {want['verdict']}), disputed {_disputed(got)}{note(r)}"


def run(smoke: Any) -> None:
    """Add the sandbox checks to `smoke` (a Smoke from smoke.py)."""
    box = smoke.http.get("/api/health").json().get("sandbox") or {}

    def when_on(check: Callable[[], tuple[bool, str]]) -> Callable[[], tuple[bool, str]]:
        return check if box else lambda: (False, NOT_SENT)

    for sid in SCENARIOS:
        smoke.check(f"sandbox: {sid}.pdf, uploaded, is judged as its scenario is",
                    when_on(lambda s=sid: same_as_scenario(smoke, s)))
    for name, make, reasons in BOMBS:
        smoke.check(f"sandbox: {name} -> 422, and the server stays up",
                    when_on(lambda m=make, w=reasons: refused(smoke, m, w, box["seconds"])))
