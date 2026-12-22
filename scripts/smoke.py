#!/usr/bin/env python3
"""Smoke-test a running TwoFace server: the P0 checks for the Docker image and the live URL.

    python scripts/smoke.py http://localhost:8000
    python scripts/smoke.py https://<project>.deployxa.online --burst --json smoke.json

Checks: /api/health (real engine, not mock), the web app, the 3 demo scenarios
(BLOCK, BLOCK, PASS with the expected values), the agent guard on and off, uploads
(a poisoned PDF, the 5-page cap, more than 5 pages -> 422, over 5 MB -> 413 by header
and by byte count, not a PDF -> 422), and /api/benchmark.

--burst first sends 7 requests at once, before anything is cached. That's what
happens when several judges open the demo right after a deploy.

--hostile also sends what used to OOM-kill a 512 MB container: a 100 x 100 inch page,
a page 1,000,000 points square, a 600 pt amount, five large pages of noise (their previews
came back as 160 MB of JSON), an 8 MB upload that declares no size (sent in chunks), 12
uploads of a 5 MB noisy "scan" one after another, and two storms of 40 uploads at once (a
PDF padded to the 5 MB cap, then the scan). The 12 in a row must all be checked: the server
used to keep up to 256 MB of pages it had already decoded, and was killed.
A storm passes when every upload ends as 200 or as a clean 503 with Retry-After, and
/api/health keeps answering. Only use it on a build with the pixel caps and the store
clean-up (twoface/render.py), the preview limit and the upload gate (twoface/api.py); an
older build goes down. It uploads about 450 MB in all, so on a shared live site pass a smaller --row-size
and --storm-size (0 skips that part).

Needs only httpx and pymupdf (both in requirements.txt). Exit code 1 = a required check failed.
"""

from __future__ import annotations

import argparse
import base64
import concurrent.futures as cf
import json
import os
import random
import sys
import threading
import time
from typing import Any, Callable, Optional

import httpx
import pymupdf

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
MB = 1024 * 1024
PREVIEW_PIXELS = 2_500_000  # twoface.render.MAX_PAGE_PIXELS
PREVIEW_BYTES = MB          # twoface.api.MAX_PREVIEW_BYTES: one page's picture, before base64


def make_pdf(pages: int, filler_bytes: int = 0) -> bytes:
    """A small valid PDF. `filler_bytes` of random data (which won't compress) makes it big."""
    doc = pymupdf.open()
    for i in range(pages):
        page = doc.new_page()
        page.insert_text((72, 72), f"Smoke test page {i + 1}. Amount due: $1,234.56", fontsize=12)
    if filler_bytes:
        doc.embfile_add("filler.bin", os.urandom(filler_bytes))
    data = doc.tobytes()
    doc.close()
    return data


def make_scan_pdf(target: int = 5 * MB - 64 * 1024) -> bytes:
    """One Letter page that is a full-page grainy picture, like a rough scan, just under the
    5 MB cap. Grain doesn't compress, so the server's preview and its response are big too.
    Synthetic (seed 1337): no real document."""
    w, h = 2550, 3300  # Letter at 300 DPI
    noise = random.Random(1337).randbytes(w * h * 3)
    grain = noise.translate(bytes(int(245 * 0.65 + v * 0.35) for v in range(256)))  # light grain on white paper
    pix = pymupdf.Pixmap(pymupdf.csRGB, w, h, grain, False)

    def build(quality: int) -> bytes:
        doc = pymupdf.open()
        page = doc.new_page(width=612, height=792)
        page.insert_image(page.rect, stream=pix.tobytes("jpeg", jpg_quality=quality))
        page.insert_text((72, 102), "Total Due: $1,250.00", fontsize=12)
        data = doc.tobytes()
        doc.close()
        return data

    best, lo, hi = build(5), 6, 95  # the highest JPEG quality that still fits under the cap
    while lo <= hi:
        mid = (lo + hi) // 2
        data = build(mid)
        if len(data) <= target:
            best, lo = data, mid + 1
        else:
            hi = mid - 1
    return best


def make_noise_pdf(pages: int = 5, side_px: int = 2826) -> bytes:
    """Large square pages that all draw one picture of noise. Noise cannot be compressed, so
    the PNG preview of each page was as big as its raw pixels: 24 MB a page under the old cap
    on pixels, 160 MB of JSON for five. Synthetic (seed 1337)."""
    noise = pymupdf.Pixmap(pymupdf.csRGB, side_px, side_px, random.Random(1337).randbytes(side_px * side_px * 3), False)
    picture = noise.tobytes("jpeg", jpg_quality=20)
    doc = pymupdf.open()
    xref = 0
    for _ in range(pages):
        page = doc.new_page(width=side_px * 72 / 110, height=side_px * 72 / 110)  # the picture, pixel for pixel, at 110 DPI
        xref = page.insert_image(page.rect, stream=None if xref else picture, xref=xref)
        page.insert_text((72, 102), "Total Due: $1,250.00", fontsize=12)
    data = doc.tobytes(garbage=3)
    doc.close()
    assert len(data) < 5 * MB, len(data)
    return data


def preview_of(page: dict[str, Any]) -> tuple[str, int, int, int]:
    """A page's preview from an answer: (png or jpeg, its bytes, width, height)."""
    head, b64 = page["image"].split(",", 1)
    data = base64.b64decode(b64)
    pix = pymupdf.Pixmap(data)
    return head.removeprefix("data:image/").removesuffix(";base64"), len(data), pix.width, pix.height


class Smoke:
    def __init__(self, base: str, timeout: float) -> None:
        self.base = base.rstrip("/")
        self.timeout = timeout
        self.http = httpx.Client(base_url=self.base, timeout=timeout, follow_redirects=True)
        self.results: list[dict[str, Any]] = []
        self.poisoned_pdf = b""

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
        return r.status_code == 200 and body.get("ok") is True and body.get("mock") is False, f"{r.status_code} {body}"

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
        ok = (r.status_code == 200 and r.headers.get("content-type", "").startswith("application/pdf")
              and r.content.startswith(b"%PDF"))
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

    def hostile_page(self, side_pt: float = 7200) -> tuple[bool, str]:
        """A 100 x 100 inch page: its 110 DPI preview alone would need 363 MB. A page
        1,000,000 points square is worse: at 1 DPI, the lowest whole DPI, it is still 552 MB."""
        doc = pymupdf.open()
        doc.new_page(width=side_pt, height=side_pt).insert_text((72, 72), "Total due: $4,200.00", fontsize=12)
        r = self.upload("/api/verify", doc.tobytes(), "huge-page.pdf")
        doc.close()
        if r.status_code != 200:
            return False, f"{r.status_code} {r.text[:100]}"
        page = r.json()["pages"][0]
        kind, _, width, height = preview_of(page)
        return width * height <= PREVIEW_PIXELS, f"200, {kind} preview {width}x{height} px at {page['dpi']} DPI"

    def hostile_noise(self) -> tuple[bool, str]:
        """Five large pages of noise: each preview must fit the limit, so the answer stays small."""
        data = make_noise_pdf()
        t = time.perf_counter()
        r = self.upload("/api/verify", data, "noise.pdf")
        took = time.perf_counter() - t
        if r.status_code != 200:
            return False, f"{r.status_code} {r.text[:100]}"
        previews = [preview_of(page) for page in r.json()["pages"]]
        largest = max(size for _, size, _, _ in previews)
        kinds = ", ".join(sorted({kind for kind, _, _, _ in previews}))
        ok = len(previews) == 5 and largest <= PREVIEW_BYTES and len(r.content) <= 8 * MB
        return ok, (f"200 in {took:.1f}s for a {len(data) / MB:.1f} MB PDF: 5 previews ({kinds}), largest {largest / MB:.2f} MB, "
                    f"answer {len(r.content) / MB:.1f} MB")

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

    def no_declared_size(self, total: int = 8 * MB) -> tuple[bool, str]:
        """An upload sent in chunks, with no Content-Length. Nothing announces that it is too
        big, so the server has to count what arrives and stop reading at its limit."""
        boundary = "twoface-smoke"
        sent = 0

        def body():
            nonlocal sent
            yield (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="big.pdf"\r\n'
                   "Content-Type: application/pdf\r\n\r\n").encode() + b"%PDF-1.4\n"
            piece = b"0" * 65536
            while sent < total:
                sent += len(piece)
                yield piece
            yield f"\r\n--{boundary}--\r\n".encode()

        r = self.http.post("/api/verify", content=body(), headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        return r.status_code == 413, f"{r.status_code} {r.text[:80]} ({sent / MB:.1f} MB sent, no size declared)"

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
        return True, f"{n} x {len(data) / MB:.1f} MB: all 200; first {times[0]:.1f}s, slowest {max(times):.1f}s"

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
        self.check("GET /api/health is ok and not mock", self.health)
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
        self.check("GET /api/benchmark returns the summary JSON", self.benchmark)
        self.check("/api/health answers within 2 s during a 5-page upload",
                   lambda: self.responsive_during_upload(five))
        if hostile:
            self.check("POST /api/verify with a 100 x 100 inch page -> 200, smaller preview", self.hostile_page)
            self.check("POST /api/verify with a page 1,000,000 points square -> 200, smaller preview",
                       lambda: self.hostile_page(1_000_000))
            self.check("POST /api/verify with a 600 pt amount -> 200", self.hostile_type)
            self.check("POST /api/verify with five large pages of noise -> 200, a small answer", self.hostile_noise)
            self.check("POST /api/verify, 8 MB in chunks with no declared size -> 413", self.no_declared_size)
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
        self.check("GET /api/health still ok at the end", self.health)
        return all(r["ok"] for r in self.results if r["required"])


def main(argv: Optional[list[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Smoke-test a running TwoFace server (P0 checks).")
    p.add_argument("base_url", help="e.g. http://localhost:8000")
    p.add_argument("--burst", action="store_true", help="start with 7 simultaneous requests on a cold server")
    p.add_argument("--hostile", action="store_true",
                   help="also upload giant pages, a giant amount, pages of noise, 12 scans in a row and two storms of uploads (see above)")
    p.add_argument("--storm-size", type=int, default=40,
                   help="uploads per storm in --hostile mode (default 40; 0 skips the storms)")
    p.add_argument("--row-size", type=int, default=12,
                   help="uploads one after another in --hostile mode (default 12; 0 skips them)")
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
