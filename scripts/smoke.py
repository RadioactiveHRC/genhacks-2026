#!/usr/bin/env python3
"""Smoke-test a running TwoFace server: the P0 checks for the Docker image and the live URL.

    python scripts/smoke.py http://localhost:8000
    python scripts/smoke.py https://<project>.deployxa.online --burst --json smoke.json

Checks: /api/health (real engine, not mock), the web app, the 3 demo scenarios
(BLOCK, BLOCK, PASS with the expected values), the agent guard on and off, uploads
(a poisoned PDF, the 5-page cap, more than 5 pages -> 422, over 5 MB -> 413 by header
and by byte count, not a PDF -> 422, a PDF with a broken page tree -> 422), paths the
file system refuses, and /api/benchmark.

--burst first sends 7 requests at once, before anything is cached. That's what
happens when several judges open the demo right after a deploy.

--hostile also sends what used to OOM-kill a 512 MB container: a 100 x 100 inch page, a page 1,000,000 points
square, a 600 pt amount, five large pages of noise (their previews came back as 160 MB of JSON), a label
followed by 700 spaces (it once froze the server for most of a minute), 200 amounts in 0.6 pt type (60 of them
once kept Tesseract busy for 47 s; the check must now stop after a fixed amount of work), 300 honest amounts in
24 pt type (too much to check, so the only right answer is REVIEW), an upload in chunks that declares no size
and never ends (the server must answer 413 at its limit; behind a proxy that holds an upload back until it is
complete this cannot pass, so it only counts against a local server), 12 uploads of a 5 MB noisy "scan" one
after another, and two storms of 40 uploads at once (a PDF padded to the 5 MB cap, then the scan). The 12 in a
row must all be checked: the server used to keep up to 256 MB of pages it had already decoded, and was killed. A
storm passes when every upload ends as 200 or as a clean 503 with Retry-After, and /api/health keeps answering.
Only use it on a build with the pixel caps and the store clean-up (twoface/render.py), the preview limit
(twoface/api.py) and the upload gate (twoface/gate.py); an older build goes down. It uploads about 450 MB in
all, so on a shared live site pass a smaller --row-size and --storm-size (0 skips that part).

Last, --hostile checks the upload sandbox (scripts/smoke_sandbox.py), and only on a server
whose /api/health says it is on: without it these files take the server down, so the checks
fail and nothing is sent. The three demo PDFs, uploaded, must be judged as their scenario
routes judge them. Then five files of a few KB (a JPEG 2000 picture and a progressive JPEG
that declare huge sizes, hidden text that one character map turns into 51 million characters,
a string of 3,000,000, and 400 knockout transparency groups) must each get a 422 that says
why, within the time limit and 10 s, while /api/health answers within 1 s, and a normal
upload must pass afterwards. The last one holds the server for the whole time limit. Each
upload's cost is printed from its X-TwoFace-Sandbox header.

Needs only httpx and pymupdf (both in requirements.txt). Exit code 1 = a required check failed.
scripts/smoke_stall.py adds the --hostile check that stalled uploads cannot shut others out.
"""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import select
import socket
import ssl
import sys
import threading
import time
from typing import Any, Callable, Optional
from urllib.parse import urlsplit

import httpx
import pymupdf

import smoke_sandbox
import smoke_stall
from smoke_pdfs import MB, make_amounts_pdf, make_noise_pdf, make_pdf, make_scan_pdf, not_compared, preview_of, preview_problem, raw_pdf

# scenario id -> (verdict, field name, human sees, agent reads)
EXPECTED = {
    "poisoned-invoice": ("BLOCK", "total_due", "$4,200.00", "$42,000.00"),
    "poisoned-paystub": ("BLOCK", "net_pay", "$2,400.00", "$9,400.00"),
    "benign-invoice": ("PASS", None, None, None),
}
# (scenario, guard) -> the agent action we expect
AGENT_EXPECTED = {
    ("poisoned-invoice", False): "PAY",
    ("poisoned-invoice", True): "BLOCKED",
    ("poisoned-paystub", False): "APPROVE",
    ("poisoned-paystub", True): "BLOCKED",
    ("benign-invoice", True): "PAY",
}
PREVIEW_PIXELS = 2_500_000  # twoface.render.MAX_PAGE_PIXELS
PREVIEW_BYTES = MB          # twoface.api.MAX_PREVIEW_BYTES: one page's picture, before base64
PREVIEW_SIDE = 30_000       # twoface.render.MAX_SIDE_PIXELS


class Smoke:
    def __init__(self, base: str, timeout: float) -> None:
        self.base = base.rstrip("/")
        self.timeout = timeout
        self.http = httpx.Client(base_url=self.base, timeout=timeout, follow_redirects=True)
        self.results: list[dict[str, Any]] = []
        self.poisoned_pdf = b""
        # Talking to the server itself, with no proxy in between that might hold an upload back?
        self.local = urlsplit(self.base).hostname in ("localhost", "127.0.0.1", "::1")

    def check(self, name: str, fn: Callable[[], tuple[bool, str]], required: bool = True) -> bool:
        start = time.perf_counter()
        try:
            ok, detail = fn()
        except Exception as exc:  # noqa: BLE001 - a crash is a failed check, not a crashed script
            ok, detail = False, f"{type(exc).__name__}: {exc}"
        secs = round(time.perf_counter() - start, 2)
        self.results.append({"check": name, "ok": ok, "required": required, "seconds": secs, "detail": detail})
        mark = "PASS" if ok else ("FAIL" if required else "WARN")
        print(f"[{mark}] {name} ({secs}s): {detail}", flush=True)
        return ok

    def upload(self, route: str, data: bytes, name: str = "upload.pdf", **params: Any) -> httpx.Response:
        return self.http.post(route, params=params, files={"file": (name, data, "application/pdf")})

    # ------------------------------------------------------------------ checks

    def health(self) -> tuple[bool, str]:
        r = self.http.get("/api/health")
        body = r.json()
        real = body.get("ok") is True and body.get("mock") is False
        ocr = {"layer1", "layer2"} <= set(body.get("layers") or [])  # a site with OCR switched off is not the product
        return r.status_code == 200 and real and ocr, f"{r.status_code} {body}"

    def web(self, path: str) -> tuple[bool, str]:
        r = self.http.get(path)
        ctype = r.headers.get("content-type", "")
        return r.status_code == 200 and "text/html" in ctype, f"{r.status_code} {ctype} {len(r.content)} bytes"

    def scenario_list(self) -> tuple[bool, str]:
        r = self.http.get("/api/scenarios")
        ids = [s["id"] for s in r.json()]
        return r.status_code == 200 and ids == list(EXPECTED), f"{r.status_code} {ids}"

    def scenario_verify(self, sid: str) -> tuple[bool, str]:
        verdict, field, sees, reads = EXPECTED[sid]
        r = self.http.post(f"/api/scenarios/{sid}/verify")
        body = r.json()
        rep = body["report"]
        ok = r.status_code == 200 and rep["verdict"] == verdict and body["pages"][0]["image"].startswith("data:image/png")
        detail = f"verdict {rep['verdict']}, risk {rep['risk']}"
        if field:
            f = next((x for x in rep["fields"] if x["name"] == field), None)
            ok = ok and f is not None and f["human_sees"] == sees and f["agent_reads"] == reads
            if f:
                detail += f"; {field}: human sees {f['human_sees']}, agent reads {f['agent_reads']} ({f['status']})"
        return ok, detail

    def scenario_agent(self, sid: str, guard: bool) -> tuple[bool, str]:
        want = AGENT_EXPECTED[(sid, guard)]
        r = self.http.post(f"/api/scenarios/{sid}/agent", params={"guard": str(guard).lower()})
        body = r.json()
        return r.status_code == 200 and body["action"] == want, f"{r.status_code} {body['action']} {body.get('amount')}"

    def pdf_download(self, sid: str) -> tuple[bool, str]:
        r = self.http.get(f"/api/scenarios/{sid}/pdf")
        self.poisoned_pdf = r.content
        ok = r.status_code == 200 and r.headers.get("content-type", "").startswith("application/pdf") and r.content.startswith(b"%PDF")
        return ok, f"{r.status_code} {len(r.content)} bytes"

    def expect_status(self, route: str, data: bytes, status: int, name: str = "upload.pdf") -> tuple[bool, str]:
        r = self.upload(route, data, name)
        return r.status_code == status, f"{len(data) / MB:.2f} MB -> {r.status_code} {r.text[:100]}"

    def upload_verdict(self, data: bytes, verdict: str) -> tuple[bool, str]:
        r = self.upload("/api/verify", data, "poisoned-invoice.pdf")
        rep = r.json()["report"]
        return r.status_code == 200 and rep["verdict"] == verdict, f"{r.status_code} verdict {rep['verdict']}"

    def upload_agent(self, data: bytes, guard: bool, want: str) -> tuple[bool, str]:
        r = self.upload("/api/agent", data, "poisoned-invoice.pdf", agent="accounts_payable", guard=str(guard).lower())
        body = r.json()
        return r.status_code == 200 and body["action"] == want, f"{r.status_code} {body['action']} {body.get('amount')}"

    def benchmark(self) -> tuple[bool, str]:
        r = self.http.get("/api/benchmark")
        body = r.json()
        return r.status_code == 200 and isinstance(body, dict) and "headline" in body, f"{r.status_code} keys {sorted(body)[:6]}"

    def hostile_page(self, side_pt: float = 7200, height_pt: float = 0) -> tuple[bool, str]:
        """A 100 x 100 inch page: its 110 DPI preview alone would need 363 MB. A page
        1,000,000 points square is worse: at 1 DPI, the lowest whole DPI, it is still 552 MB.
        A strip (very long, a few points high) has few pixels but one enormous side."""
        doc = pymupdf.open()
        at, size = ((2, 8), 6) if height_pt else ((72, 72), 12)
        doc.new_page(width=side_pt, height=height_pt or side_pt).insert_text(at, "Total due: $4,200.00", fontsize=size)
        r = self.upload("/api/verify", doc.tobytes(), "huge-page.pdf")
        doc.close()
        if r.status_code != 200:
            return False, f"{r.status_code} {r.text[:100]}"
        page = r.json()["pages"][0]
        kind, _, width, height = preview_of(page)
        problem = preview_problem(page)
        ok = width * height <= PREVIEW_PIXELS and max(width, height) <= PREVIEW_SIDE and not problem
        return ok, f"200, {kind} preview {width}x{height} px at {page['dpi']} DPI" + (f"; {problem}" if problem else "")

    def hostile_noise(self) -> tuple[bool, str]:
        """Five large pages of noise: each preview must fit the limit, so the answer stays small."""
        data = make_noise_pdf()
        t = time.perf_counter()
        r = self.upload("/api/verify", data, "noise.pdf")
        took = time.perf_counter() - t
        if r.status_code != 200:
            return False, f"{r.status_code} {r.text[:100]}"
        previews = [preview_of(page) for page in r.json()["pages"]]
        problems = [p for p in map(preview_problem, r.json()["pages"]) if p]
        largest = max(size for _, size, _, _ in previews)
        kinds = ", ".join(sorted({kind for kind, _, _, _ in previews}))
        ok = len(previews) == 5 and largest <= PREVIEW_BYTES and len(r.content) <= 8 * MB and not problems
        return ok, (f"200 in {took:.1f}s for a {len(data) / MB:.1f} MB PDF: 5 previews ({kinds}), largest {largest / MB:.2f} MB, "
                    f"answer {len(r.content) / MB:.1f} MB{smoke_sandbox.note(r)}" + "".join(f"; {p}" for p in problems[:2]))

    def hostile_type(self) -> tuple[bool, str]:
        """One 600 pt amount: Layer 2's OCR crop used to be 80-226 megapixels."""
        doc = pymupdf.open()
        doc.new_page(width=3600, height=900).insert_text((40, 700), "$42,000.00", fontsize=600)
        r = self.upload("/api/verify", doc.tobytes(), "giant-amount.pdf")
        doc.close()
        if r.status_code != 200:
            return False, f"{r.status_code} {r.text[:100]}"
        rep = r.json()["report"]
        f = rep["fields"][0] if rep["fields"] else {}
        return True, (f"200, verdict {rep['verdict']}; {f.get('name')}: human sees {f.get('human_sees')}, "
                      f"agent reads {f.get('agent_reads')} ({f.get('status')})")

    def no_declared_size(self, total: int = 6 * MB, wait: float = 10.0) -> tuple[bool, str]:
        """An upload sent in chunks with no Content-Length, a little over the limit, and never
        finished. Nothing announces that it is too big, so the server has to count what
        arrives and answer when the count passes its limit. A server that only measured the
        upload once it had all of it would wait here for an end that never comes. (httpx
        cannot send half a request, so this one goes over a plain socket.)"""
        url = urlsplit(self.base)
        port = url.port or (443 if url.scheme == "https" else 80)
        sock = socket.create_connection((url.hostname, port), timeout=self.timeout)
        if url.scheme == "https":
            sock = ssl.create_default_context().wrap_socket(sock, server_hostname=url.hostname)
        boundary = "twoface-smoke"
        first = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="big.pdf"\r\n'
                 "Content-Type: application/pdf\r\n\r\n").encode() + b"%PDF-1.4\n"
        piece = b"0" * 65536
        sent, answer = 0, b""

        def answered(seconds: float) -> bool:
            nonlocal answer
            if not answer and select.select([sock], [], [], seconds)[0]:
                answer = sock.recv(4096)
            return bool(answer)

        try:
            sock.sendall((f"POST {url.path}/api/verify HTTP/1.1\r\nHost: {url.netloc}\r\n"
                          f"Content-Type: multipart/form-data; boundary={boundary}\r\n"
                          "Transfer-Encoding: chunked\r\n\r\n").encode() + b"%x\r\n" % len(first) + first + b"\r\n")
            try:
                while sent < total and not answered(0):
                    sock.sendall(b"%x\r\n" % len(piece) + piece + b"\r\n")
                    sent += len(piece)
            except OSError:
                pass  # the server has answered and hung up while we were still sending
            started = time.perf_counter()
            try:
                answered(wait)  # the body is not finished, and never will be
            except OSError:
                pass
            waited = time.perf_counter() - started
        finally:
            sock.close()
        status = answer.split(b"\r\n", 1)[0].decode("latin-1") or "no answer"
        return b" 413 " in answer[:16], (f"{status} after {sent / MB:.1f} MB of a body that never ends "
                                         f"(waited {waited:.1f}s of {wait:.0f}s for the answer)")

    def broken_pdf(self) -> tuple[bool, str]:
        """A PDF that opens, and whose page tree then leads nowhere. It used to be a 500."""
        out = raw_pdf([b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[null]/Count 1>>"])
        seen = []
        for route in ("/api/verify", "/api/agent"):
            r = self.upload(route, out)
            seen.append(f"{route} {r.status_code} {r.text[:50]}")
        return all(" 422 " in line and "could not be read" in line for line in seen), "; ".join(seen)

    def hostile_spaces(self, spaces: int = 700, limit: float = 5.0) -> tuple[bool, str]:
        """A label followed by hundreds of spaces and no amount, in a PDF of about 1 KB. The
        demo agent's patterns once took about n^4 steps on that: 700 spaces held the whole
        server, health check included, for most of a minute."""
        text = b"BT /F1 12 Tf 50 700 Td (Total" + b" " * spaces + b") Tj ET"
        data = raw_pdf([
            b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
            b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Resources<</Font<</F1 5 0 R>>>>/Contents 4 0 R>>",
            b"<</Length %d>>\nstream\n" % len(text) + text + b"\nendstream", b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>"])
        seen, slowest = [], 0.0
        for agent in ("accounts_payable", "underwriter"):
            start = time.perf_counter()
            r = self.upload("/api/agent", data, "spaces.pdf", agent=agent, guard="false")
            slowest = max(slowest, time.perf_counter() - start)
            seen.append(f"{agent} {r.status_code} {r.json().get('action') if r.status_code == 200 else r.text[:60]}")
        return slowest < limit and all(" 200 " in line for line in seen), f"{'; '.join(seen)}; slowest {slowest:.2f}s (limit {limit:.0f}s)"

    def too_much_ocr(self, data: bytes, verdicts: tuple[str, ...], limit: float = 90.0) -> tuple[bool, str]:
        """A document that needs more OCR than one document gets. One PDF is checked at a time,
        and 60 amounts in 0.6 pt type once held the server for 47 s. The engine now stops after
        a fixed amount of work and says which numbers it did not compare. Those must not be
        handed on as safe values, and the verdict must be one of `verdicts`. For an honest
        document that is REVIEW alone: PASS would make "too costly to check" a way through,
        and BLOCK would accuse a document nobody finished reading."""
        start = time.perf_counter()
        r = self.upload("/api/verify", data, "amounts.pdf")
        took = time.perf_counter() - start
        if r.status_code != 200:
            return False, f"{r.status_code} {r.text[:100]}"
        report = r.json()["report"]
        skipped = not_compared(report)
        as_safe = sum(f["name"] in report["safe_values"] for f in skipped)
        ok = took < limit and 0 < len(skipped) < len(report["fields"]) and report["verdict"] in verdicts and not as_safe
        return ok, (f"{len(report['fields'])} in {took:.1f}s (limit {limit:.0f}s): verdict {report['verdict']}, "
                    f"{len(skipped)} numbers not compared with the page, {as_safe} of those given as safe values")

    def odd_paths(self) -> tuple[bool, str]:
        """Paths the file system refuses (a null byte, a name of 300 letters) are not ours to
        crash on: any answer but a server error will do."""
        seen = {name: self.http.get(path).status_code for name, path in (("/%00", "/%00"), ("/a%00b", "/a%00b"), ("300 letters", "/" + "a" * 300))}
        return all(status < 500 for status in seen.values()), ", ".join(f"{k} -> {v}" for k, v in seen.items())

    def in_a_row(self, data: bytes, n: int) -> tuple[bool, str]:
        """n uploads of one PDF, one after another; each must be checked. The server must not
        keep anything from one upload to the next: it used to keep every decoded page, up to
        256 MB. CI prints the container's peak memory after the whole smoke run, and fails
        if anything in the container was OOM-killed."""
        times: list[float] = []
        for i in range(n):
            t = time.perf_counter()
            r = self.upload("/api/verify", data, f"row-{i}.pdf")
            times.append(time.perf_counter() - t)
            if r.status_code != 200:
                return False, f"upload {i + 1} of {n}: HTTP {r.status_code} {r.text[:120]}"
        return True, (f"{n} x {len(data) / MB:.1f} MB: all 200; first {times[0]:.1f}s, slowest {max(times):.1f}s"
                      f"{smoke_sandbox.note(r)}")

    def storm(self, data: bytes, n: int) -> tuple[bool, str]:
        """n uploads of one PDF at once. The server checks one PDF at a time and keeps a short
        queue, so most of these should be turned away with 503 + Retry-After. None may fail any
        other way, and /api/health must keep answering while they are in flight."""
        stop = threading.Event()
        health: list[tuple[Any, float]] = []

        def probe() -> None:
            with httpx.Client(base_url=self.base, timeout=30.0) as client:
                while not stop.is_set():
                    t = time.perf_counter()
                    try:
                        status: Any = client.get("/api/health").status_code
                    except Exception as exc:  # noqa: BLE001
                        status = type(exc).__name__
                    health.append((status, time.perf_counter() - t))
                    stop.wait(0.25)

        def one(i: int) -> tuple[Any, Optional[str]]:
            try:
                r = self.http.post("/api/verify", files={"file": (f"storm-{i}.pdf", data, "application/pdf")})
                return r.status_code, r.headers.get("retry-after")
            except Exception as exc:  # noqa: BLE001
                return type(exc).__name__, None

        prober = threading.Thread(target=probe)
        prober.start()
        try:
            with cf.ThreadPoolExecutor(n) as pool:
                out = list(pool.map(one, range(n)))
        finally:
            stop.set()
            prober.join()
        counts: dict[str, int] = {}
        for status, _ in out:
            counts[str(status)] = counts.get(str(status), 0) + 1
        slowest = max((secs for _, secs in health), default=0.0)
        ok = (set(counts) <= {"200", "503"} and counts.get("200", 0) >= 1
              and all(retry for status, retry in out if status == 503)
              and all(status == 200 for status, _ in health) and slowest < 2.0)
        return ok, (f"{n} x {len(data) / MB:.1f} MB: " + ", ".join(f"{k} x {v}" for k, v in sorted(counts.items()))
                    + f"; /api/health slowest {slowest:.2f}s over {len(health)} probes")

    def burst(self) -> tuple[bool, str]:
        """7 requests at once on a cold server: 3 scenario verifies, 2 agent runs, 2 uploads."""
        calls: list[tuple[str, str, Optional[bytes]]] = [(f"verify {s}", f"/api/scenarios/{s}/verify", None) for s in EXPECTED]
        calls += [(f"agent {s}", f"/api/scenarios/{s}/agent?guard=true", None) for s in ("poisoned-invoice", "poisoned-paystub")]
        calls += [("upload 5 pages", "/api/verify", make_pdf(5)), ("upload 1 page", "/api/verify", make_pdf(1))]

        def one(call: tuple[str, str, Optional[bytes]]) -> tuple[str, Any, float]:
            label, path, data = call
            t = time.perf_counter()
            try:
                files = {"file": ("burst.pdf", data, "application/pdf")} if data else None
                status: Any = self.http.post(path, files=files).status_code
            except Exception as exc:  # noqa: BLE001
                status = type(exc).__name__
            return label, status, round(time.perf_counter() - t, 1)

        with cf.ThreadPoolExecutor(len(calls)) as pool:
            out = list(pool.map(one, calls))
        return all(status == 200 for _, status, _ in out), "; ".join(f"{l}: {s} in {t}s" for l, s, t in out)

    def responsive_during_upload(self, data: bytes) -> tuple[bool, str]:
        """Time /api/health while a 5-page upload is being processed."""
        done: dict[str, Any] = {}

        def run_upload() -> None:
            t = time.perf_counter()
            done["status"] = self.upload("/api/verify", data, "five-pages.pdf").status_code
            done["secs"] = time.perf_counter() - t

        worker = threading.Thread(target=run_upload)
        worker.start()
        time.sleep(0.3)  # let the upload reach the engine
        t = time.perf_counter()
        status = self.http.get("/api/health").status_code
        health_secs = time.perf_counter() - t
        worker.join()
        return status == 200 and health_secs < 2.0, f"health took {health_secs:.2f}s during a {done.get('secs', 0):.1f}s upload"

    # ------------------------------------------------------------------ run

    def run(self, burst: bool = False, hostile: bool = False, storm_size: int = 40, row_size: int = 12) -> bool:
        self.check("GET /api/health is ok, not mock, and runs layers 1 and 2", self.health)
        if burst:
            self.check("7 requests at once on a cold server all return 200", self.burst)
        self.check("GET / serves the web app", lambda: self.web("/"))
        self.check("GET /benchmark (deep link) serves the web app", lambda: self.web("/benchmark"))
        self.check("GET /api/scenarios lists the 3 scenarios", self.scenario_list)
        for sid in EXPECTED:
            self.check(f"POST /api/scenarios/{sid}/verify -> {EXPECTED[sid][0]}", lambda s=sid: self.scenario_verify(s))
        for (sid, guard), want in AGENT_EXPECTED.items():
            self.check(f"POST /api/scenarios/{sid}/agent?guard={str(guard).lower()} -> {want}",
                       lambda s=sid, g=guard: self.scenario_agent(s, g))
        self.check("GET /api/scenarios/poisoned-invoice/pdf", lambda: self.pdf_download("poisoned-invoice"))
        pdf = self.poisoned_pdf
        self.check("POST /api/verify (upload the poisoned invoice) -> BLOCK", lambda: self.upload_verdict(pdf, "BLOCK"))
        self.check("POST /api/agent guard=false -> PAY", lambda: self.upload_agent(pdf, False, "PAY"))
        self.check("POST /api/agent guard=true -> BLOCKED", lambda: self.upload_agent(pdf, True, "BLOCKED"))
        five = make_pdf(5)
        self.check("POST /api/verify with 5 pages (the cap) -> 200", lambda: self.expect_status("/api/verify", five, 200))
        self.check("POST /api/verify with 6 pages -> 422", lambda: self.expect_status("/api/verify", make_pdf(6), 422))
        self.check("POST /api/verify over 5 MB (by header) -> 413",
                   lambda: self.expect_status("/api/verify", make_pdf(1, 6 * MB), 413))
        self.check("POST /api/verify just over 5 MB (by byte count) -> 413",
                   lambda: self.expect_status("/api/verify", make_pdf(1, 5 * MB + 64 * 1024), 413))
        self.check("POST /api/verify with a non-PDF -> 422",
                   lambda: self.expect_status("/api/verify", b"hello, not a pdf\n" * 100, 422, "notes.txt"))
        self.check("POST /api/agent with 6 pages -> 422", lambda: self.expect_status("/api/agent", make_pdf(6), 422))
        self.check("a PDF with a broken page tree -> 422 on both upload routes", self.broken_pdf)
        self.check("GET with a path the file system refuses -> no server error", self.odd_paths)
        self.check("GET /api/benchmark returns the summary JSON", self.benchmark)
        self.check("/api/health answers within 2 s during a 5-page upload",
                   lambda: self.responsive_during_upload(five))
        if hostile:
            self.check("POST /api/verify with a 100 x 100 inch page -> 200, smaller preview", self.hostile_page)
            self.check("POST /api/verify with a page 1,000,000 points square -> 200, smaller preview",
                       lambda: self.hostile_page(1_000_000))
            self.check("POST /api/verify with a 600 pt amount -> 200", self.hostile_type)
            self.check("POST /api/verify with a strip 4,000,000 x 10 points -> 200, no side over 30,000 px",
                       lambda: self.hostile_page(4_000_000, 10))
            self.check("POST /api/verify with five large pages of noise -> 200, a small answer", self.hostile_noise)
            self.check("POST /api/agent, a label and 700 spaces -> an answer within 5 s", self.hostile_spaces)
            self.check("POST /api/verify with 200 amounts in 0.6 pt type -> stopped after a fixed amount of OCR",
                       lambda: self.too_much_ocr(make_amounts_pdf(0.6), ("BLOCK", "REVIEW")))
            self.check("POST /api/verify with 300 honest amounts in 24 pt type -> REVIEW: too much to check is not PASS",
                       lambda: self.too_much_ocr(make_amounts_pdf(24, rows=20, cols=3, lead=34), ("REVIEW",)))
            self.check("POST /api/verify in chunks, no declared size, never finished -> 413 at the limit",
                       self.no_declared_size, required=self.local)
        scan = make_scan_pdf() if hostile and (row_size > 0 or storm_size > 0) else b""
        if hostile and row_size > 0:
            self.check(f"{row_size} uploads of a 5 MB noisy scan, one after another: each 200",
                       lambda: self.in_a_row(scan, row_size))
        if hostile and storm_size > 0:
            padded = make_pdf(1, 5 * MB - 256 * 1024)
            self.check(f"{storm_size} uploads at once, padded to the 5 MB cap: each 200 or 503, health stays prompt",
                       lambda: self.storm(padded, storm_size))
            self.check(f"{storm_size} uploads at once, a 5 MB noisy scan: each 200 or 503, health stays prompt",
                       lambda: self.storm(scan, storm_size))
        if hostile:
            smoke_stall.run(self)  # uploads that stop sending (scripts/smoke_stall.py)
            smoke_sandbox.run(self)
        self.check("GET /api/health still ok at the end", self.health)
        return all(r["ok"] for r in self.results if r["required"])


def main(argv: Optional[list[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Smoke-test a running TwoFace server (P0 checks).")
    p.add_argument("base_url", help="e.g. http://localhost:8000")
    p.add_argument("--burst", action="store_true", help="start with 7 simultaneous requests on a cold server")
    p.add_argument("--hostile", action="store_true",
                   help="also upload giant pages, a giant amount, pages of noise, 12 scans in a row and two storms of uploads (see above)")
    p.add_argument("--storm-size", type=int, default=40, help="uploads per storm in --hostile mode (default 40; 0 skips the storms)")
    p.add_argument("--row-size", type=int, default=12, help="uploads one after another in --hostile mode (default 12; 0 skips them)")
    p.add_argument("--json", help="also write the results to this file")
    p.add_argument("--timeout", type=float, default=180.0, help="seconds per request (cold starts are slow)")
    args = p.parse_args(argv)
    smoke = Smoke(args.base_url, args.timeout)
    ok = smoke.run(burst=args.burst, hostile=args.hostile, storm_size=args.storm_size, row_size=args.row_size)
    passed = sum(r["ok"] for r in smoke.results)
    print(f"\n{passed}/{len(smoke.results)} checks passed; required checks {'PASS' if ok else 'FAIL'} for {smoke.base}")
    if args.json:
        with open(args.json, "w") as f:
            json.dump({"base_url": smoke.base, "ok": ok, "results": smoke.results}, f, indent=2)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
