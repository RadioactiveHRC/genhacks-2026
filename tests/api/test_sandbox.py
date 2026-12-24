"""The upload sandbox (twoface/sandbox.py), with real child processes.

A child costs about 0.3 s to start on a laptop and more in CI, so each test starts as few as
it can. The hostile files are the smoke test's (scripts/smoke_pdfs.py): a few KB each, built
from bytes. This process never opens one; only a sandbox child does.
"""

import contextlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pymupdf
import pytest
from fastapi.testclient import TestClient

from scripts import smoke_pdfs
from tests.engine import pdfs
from twoface import api, sandbox
from twoface.errors import NotAPDF, PDFTooCostly, SettingError, TooManyPages, TwoFaceError

pytestmark = pytest.mark.skipif(not hasattr(os, "waitid"), reason="the sandbox needs os.waitid")

MIB = 1024 * 1024
SAMPLES = Path(__file__).resolve().parents[2] / "samples"
MODES = ["mock", pytest.param("real", marks=pytest.mark.skipif(not shutil.which("tesseract"), reason="no Tesseract"))]


@pytest.fixture(autouse=True)
def _settings(monkeypatch):
    """No setting from the shell. Mock mode unless a test says otherwise: it is quicker."""
    for name in ("TWOFACE_SANDBOX", "TWOFACE_SANDBOX_MB", "TWOFACE_SANDBOX_SECONDS",
                 "TWOFACE_LAYERS", "TWOFACE_VISION_PROVIDER", "TWOFACE_AGENT_LLM"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TWOFACE_MOCK", "1")


def sample(name: str = "poisoned-invoice") -> bytes:
    return (SAMPLES / f"{name}.pdf").read_bytes()


def check(data: bytes, limits: sandbox.Limits = sandbox.Limits(), **kw) -> dict:
    return sandbox.run("verify", data, limits, filename="a.pdf", **kw)


def open_files() -> int:
    return len(os.listdir("/dev/fd"))


def gone(signal_zero, number: int) -> bool:
    """Does os.kill or os.killpg soon say that nothing is there? A process whose parent was
    killed is cleared away by the system a moment later."""
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        try:
            signal_zero(number, 0)
        except ProcessLookupError:
            return True
        except PermissionError:  # macOS: only an ended process is left
            pass
        time.sleep(0.02)
    return False


@pytest.fixture()
def nothing_left():
    """Pass it as `started`. Afterwards there must be no child or zombie, nothing alive in the
    child's process group, and no file open that was not open before."""
    before, pids = open_files(), []
    yield pids.append
    with pytest.raises(ChildProcessError):
        os.waitpid(-1, os.WNOHANG)
    assert all(gone(os.killpg, pid) for pid in pids)
    assert open_files() == before


@pytest.fixture()
def inside_child(monkeypatch, tmp_path):
    """Run this code in the child before its job, as a sitecustomize.py on its path."""
    def put(code: str) -> None:
        (tmp_path / "sitecustomize.py").write_text(f"MARK = {str(tmp_path / 'mark')!r}\n" + textwrap.dedent(code))
        monkeypatch.setenv("PYTHONPATH", f"{tmp_path}{os.pathsep}{os.environ.get('PYTHONPATH', '')}")

    put.mark = tmp_path / "mark"
    return put


def counted(monkeypatch) -> list[str]:
    """The jobs that sandbox.run is asked for from now on."""
    calls, real = [], sandbox.run

    def run(job, *args, **kw):
        calls.append(job)
        return real(job, *args, **kw)

    monkeypatch.setattr(sandbox, "run", run)
    return calls


# --------------------------------------------------------------------------- settings


def test_off_by_default():
    assert sandbox.from_env() is None


@pytest.mark.parametrize("value", ["1", "true", "YES", " On "])
def test_spellings_that_switch_it_on(monkeypatch, value):
    monkeypatch.setenv("TWOFACE_SANDBOX", value)
    assert sandbox.from_env() == sandbox.Limits(memory_mb=300, seconds=60, answer_bytes=12 * MIB)


@pytest.mark.parametrize("value", ["0", "False", "no", "OFF", ""])
def test_spellings_that_leave_it_off(monkeypatch, value):
    monkeypatch.setenv("TWOFACE_SANDBOX", value)
    assert sandbox.from_env() is None


def test_the_two_limits_can_be_set(monkeypatch):
    monkeypatch.setenv("TWOFACE_SANDBOX", "1")
    monkeypatch.setenv("TWOFACE_SANDBOX_MB", "300")
    monkeypatch.setenv("TWOFACE_SANDBOX_SECONDS", "2.5")
    assert sandbox.from_env() == sandbox.Limits(memory_mb=300, seconds=2.5)


@pytest.mark.parametrize("name, value", [
    ("TWOFACE_SANDBOX", "maybe"), ("TWOFACE_SANDBOX", "2"),
    ("TWOFACE_SANDBOX_MB", "lots"), ("TWOFACE_SANDBOX_MB", "0"), ("TWOFACE_SANDBOX_MB", "-260"),
    ("TWOFACE_SANDBOX_MB", "1e9"), ("TWOFACE_SANDBOX_SECONDS", "nan"), ("TWOFACE_SANDBOX_SECONDS", "inf"),
    ("TWOFACE_SANDBOX_SECONDS", "0"),
])
def test_a_bad_setting_stops_the_start(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(SettingError, match=f"{name}="):
        with TestClient(api.app):  # `with` runs the app's startup, like uvicorn does
            pass


def test_a_system_without_waitid_cannot_switch_it_on(monkeypatch):
    monkeypatch.delattr(os, "waitid")
    assert sandbox.from_env() is None
    monkeypatch.setenv("TWOFACE_SANDBOX", "1")
    with pytest.raises(SettingError, match="needs Linux"):
        sandbox.from_env()


def test_the_start_runs_one_child_and_health_shows_the_limits(monkeypatch):
    calls = counted(monkeypatch)
    monkeypatch.setenv("TWOFACE_SANDBOX", "1")
    with TestClient(api.app) as started:
        assert calls == ["ping"]
        assert started.get("/api/health").json()["sandbox"] == {"memory_mb": 300, "seconds": 60}
    monkeypatch.setenv("TWOFACE_SANDBOX", "0")
    with TestClient(api.app) as started:
        assert started.get("/api/health").json()["sandbox"] is False
    assert calls == ["ping"]


@pytest.mark.parametrize("name, value, message", [
    ("TWOFACE_SANDBOX_MB", "40",  # less than the imports alone take
     r"TWOFACE_SANDBOX_MB=40 is too low: the checker process uses \d+ MB .* needs 64 MB more"),
    ("TWOFACE_SANDBOX_SECONDS", "0.01", r"TWOFACE_SANDBOX_SECONDS=0\.01.* could not even start"),
])
def test_a_limit_that_no_upload_could_pass_stops_the_start(monkeypatch, name, value, message):
    monkeypatch.setenv("TWOFACE_SANDBOX", "1")
    monkeypatch.setenv(name, value)
    with pytest.raises(SettingError, match=message):
        with TestClient(api.app):
            pass


def test_a_child_that_cannot_be_started_stops_the_start(monkeypatch, tmp_path):
    monkeypatch.setenv("TWOFACE_SANDBOX", "1")
    monkeypatch.setattr(sandbox, "ROOT", tmp_path / "gone")
    with pytest.raises(SettingError, match="cannot be started"):
        with TestClient(api.app):
            pass


# --------------------------------------------------------------------------- the same answer


def without_timings(answer: dict) -> dict:
    for measured in ("timings_ms", "peak_rss_mb"):  # the two things no two runs share
        answer["report"].pop(measured, None)
    return answer


@pytest.mark.parametrize("mode", MODES)
def test_a_check_gives_the_same_answer_in_the_child(monkeypatch, mode):
    monkeypatch.setenv("TWOFACE_MOCK", "1" if mode == "mock" else "0")
    documents = {name: sample(name) for name in ("poisoned-invoice", "poisoned-paystub", "benign-invoice")}
    documents |= {"invisible text": pdfs.build(pdfs.invisible), "searchable scan": pdfs.build_searchable_scan(),
                  "picture pages": pdfs.build_picture_pages(pages=2)}
    for name, data in documents.items():
        there = sandbox.run("verify", data, sandbox.Limits(), filename=name)
        assert without_timings(there) == without_timings(api._verify_job(data, name)), name
        assert there.get("mock", False) is (mode == "mock")


@pytest.mark.parametrize("mode", MODES)
def test_the_agent_gives_the_same_answer_in_the_child(monkeypatch, mode):
    monkeypatch.setenv("TWOFACE_MOCK", "1" if mode == "mock" else "0")
    args = {"filename": "a.pdf", "agent": "accounts_payable"}
    for guard in (False, True):
        there = sandbox.run("agent", sample(), sandbox.Limits(), guard=guard, **args)
        assert there == api._agent_job(sample(), guard=guard, **args)


def locked_pdf() -> bytes:
    doc = pymupdf.open()
    doc.new_page()
    data = doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="secret", owner_pw="owner")
    doc.close()
    return data


def six_pages() -> bytes:
    doc = pymupdf.open()
    for _ in range(6):
        doc.new_page()
    data = doc.tobytes()
    doc.close()
    return data


@pytest.mark.parametrize("make, kind", [
    (lambda: b"%PDF-1.4 and then nothing that is one", NotAPDF), (locked_pdf, NotAPDF), (six_pages, TooManyPages),
], ids=["not a PDF", "password", "six pages"])
def test_a_refused_file_raises_the_same_error(make, kind, nothing_left):
    data = make()
    with pytest.raises(TwoFaceError) as here:
        api._verify_job(data, "a.pdf")
    with pytest.raises(TwoFaceError) as there:
        check(data, started=nothing_left)
    assert type(there.value) is type(here.value) is kind
    assert str(there.value) == str(here.value)


# --------------------------------------------------------------------------- the limits


def test_the_childs_own_figure_counts_when_no_look_saw_the_memory(monkeypatch, nothing_left):
    usage: dict = {}
    check(sample(), sandbox.Limits(memory_mb=sandbox.MAX_MB), usage=usage)
    monkeypatch.setattr(sandbox, "_meter", lambda pid: lambda: 0)  # the server's own looks see nothing
    with pytest.raises(PDFTooCostly) as refused:
        check(sample(), sandbox.Limits(memory_mb=usage["peak"] / MIB - 10), started=nothing_left)
    assert str(refused.value) == sandbox.TOO_MUCH_MEMORY


def test_a_picture_that_declares_a_huge_size_is_refused(nothing_left, caplog):
    usage: dict = {}
    with pytest.raises(PDFTooCostly) as refused:
        check(smoke_pdfs.make_jpx_bomb(9_000), usage=usage, started=nothing_left)
    assert str(refused.value) == sandbox.TOO_MUCH_MEMORY and usage["peak"] > 300 * MIB
    assert "an upload was stopped" in caplog.text


def test_the_memory_of_what_the_child_starts_is_added_to_its_own(inside_child, nothing_left):
    """The child holds about 100 MB and its helper 250: neither passes 300 alone."""
    inside_child("""
        import subprocess, sys, time, pymupdf
        def stuck(*args, **kwargs):
            helper = subprocess.Popen([sys.executable, "-S", "-c", "import time; x = bytes([1]) * (250 << 20); time.sleep(60)"])
            open(MARK, "w").write(str(helper.pid))
            time.sleep(60)
        pymupdf.open = stuck
    """)
    with pytest.raises(PDFTooCostly) as refused:
        check(sample(), sandbox.Limits(memory_mb=300, seconds=30), started=nothing_left)
    assert str(refused.value) == sandbox.TOO_MUCH_MEMORY
    assert gone(os.kill, int(inside_child.mark.read_text()))  # the helper was killed with the child


def test_the_time_limit(nothing_left):
    usage: dict = {}
    with pytest.raises(PDFTooCostly) as refused:
        check(pdfs.build_noise_pages(pages=5), sandbox.Limits(seconds=0.2), usage=usage, started=nothing_left)
    assert str(refused.value) == sandbox.TOO_SLOW.format(0.2) and "0.2 seconds" in str(refused.value)
    assert usage["seconds"] < 1.5


def test_a_call_that_python_cannot_interrupt_ends_at_the_time_limit(nothing_left):
    usage: dict = {}
    with pytest.raises(PDFTooCostly) as refused:
        check(smoke_pdfs.make_stalling_pdf(), sandbox.Limits(seconds=3), usage=usage, started=nothing_left)
    assert str(refused.value) == sandbox.TOO_SLOW.format(3)
    assert 3 <= usage["seconds"] < 6  # it takes over a minute when left alone


def test_the_size_limit(nothing_left):
    with pytest.raises(PDFTooCostly) as refused:
        check(sample(), sandbox.Limits(answer_bytes=1000), started=nothing_left)
    assert str(refused.value) == sandbox.TOO_BIG


# --------------------------------------------------------------------------- the child dying


def test_a_child_killed_by_someone_else(nothing_left):
    def kill(pid: int) -> None:
        nothing_left(pid)
        os.kill(pid, signal.SIGKILL)

    with pytest.raises(PDFTooCostly) as refused:
        check(sample(), started=kill)
    assert str(refused.value) == sandbox.DIED


GOOD = json.dumps({"ok": True, "result": {"a": 1}, "peak": 5}).encode()


@pytest.mark.parametrize("returncode, answer", [
    (-11, b""), (-9, GOOD), (1, GOOD), (0, b""), (0, b"Segmentation fault"), (0, b"[1]"), (0, GOOD + GOOD),
    (0, GOOD[:-1]), (0, b"[" * 100_000), (0, b'{"ok": true, "result": {}}'),
    (0, b'{"ok": true, "result": 3, "peak": 1}'), (0, b'{"ok": true, "result": {}, "peak": "1"}'),
    (0, b'{"ok": false, "peak": 1}'), (0, b'{"ok": false, "error": "NotAPDF", "peak": 1}'),
    (0, b'{"ok": false, "error": null, "peak": 1}'), (0, b'{"ok": false, "error": 7, "detail": "x", "peak": 1}'),
])
def test_only_a_clean_end_with_a_whole_answer_counts(returncode, answer):
    with pytest.raises(PDFTooCostly) as refused:
        sandbox._judge(returncode, answer, sandbox.Limits(), {"peak": 0})
    assert str(refused.value) == sandbox.DIED


def test_what_a_good_answer_becomes():
    assert sandbox._judge(0, GOOD, sandbox.Limits(), {"peak": 0}) == {"a": 1}
    with pytest.raises(PDFTooCostly):  # the same answer, after a look that saw too much
        sandbox._judge(0, GOOD, sandbox.Limits(), {"peak": 301 * MIB})
    for name in ("SettingError", "NoSuchError", "__class__"):  # not ours to raise by name
        with pytest.raises(TwoFaceError) as refused:
            answer = json.dumps({"ok": False, "error": name, "detail": "x", "peak": 1}).encode()
            sandbox._judge(0, answer, sandbox.Limits(), {"peak": 0})
        assert type(refused.value) is TwoFaceError


def test_a_bug_in_the_child_is_ours_and_its_message_stays_there(nothing_left, caplog):
    with pytest.raises(sandbox.SandboxError, match=r"KeyError at sandbox\.py:\d+"):
        sandbox.run("no-such-job", sample(), sandbox.Limits(), started=nothing_left)
    assert "KeyError at sandbox.py:" in caplog.text and "no-such-job" not in caplog.text


def test_a_bug_in_the_child_is_a_500(monkeypatch):
    real = sandbox.run  # below: the upload's job gets a name the child does not know, the startup's does not
    monkeypatch.setattr(sandbox, "run", lambda job, *a, **kw: real(job if job == "ping" else "no-such-job", *a, **kw))
    monkeypatch.setenv("TWOFACE_SANDBOX", "1")
    with TestClient(api.app, raise_server_exceptions=False) as client:
        assert upload(client, "/api/verify", sample()).status_code == 500
    assert api._uploads.in_flight == 0


@pytest.mark.parametrize("kind", [RuntimeError, KeyboardInterrupt])
def test_an_error_on_our_side_leaves_nothing_behind(monkeypatch, nothing_left, kind):
    def broken(pid):
        def look():
            raise kind("our own")
        nothing_left(pid)
        return look

    monkeypatch.setattr(sandbox, "_meter", broken)
    with pytest.raises(kind):
        check(sample())


# --------------------------------------------------------------------------- inside the child


def test_a_stray_print_does_not_damage_the_answer_and_the_child_gives_way(inside_child):
    inside_child("""
        import json, os, resource, signal, sys, pymupdf
        real = pymupdf.open
        def noisy(*args, **kwargs):
            print("a stray print", flush=True)
            os.write(1, b"a stray write")
            score = open("/proc/self/oom_score_adj").read().strip() if sys.platform == "linux" else None
            seen = [os.nice(0), resource.getrlimit(resource.RLIMIT_CORE)[0], signal.getitimer(signal.ITIMER_REAL)[0], score]
            open(MARK, "w").write(json.dumps(seen))
            return real(*args, **kwargs)
        pymupdf.open = noisy
    """)
    assert check(sample()) == api._verify_job(sample(), "a.pdf")
    nice, core, alarm, score = json.loads(inside_child.mark.read_text())
    assert nice == min(os.nice(0) + 5, 19 if sys.platform == "linux" else 20) and core == 0
    assert 61 < alarm <= 70  # the backstop: the time limit and 10 s, less what the imports took
    assert score in (None, "1000")


# --------------------------------------------------------------------------- measuring


def test_the_proc_reader_adds_up_a_child_and_all_it_started(tmp_path):
    def process(pid: int, statm: str, **threads: str) -> None:
        for thread, children in threads.items():
            folder = tmp_path / str(pid) / "task" / thread.lstrip("t")
            folder.mkdir(parents=True)
            (folder / "children").write_text(children)
        (tmp_path / str(pid) / "statm").write_text(statm)

    process(10, "900 100 5 1 0 50 0\n", t10="11 12 ", t15="13 16 17 ")  # two threads, each with children
    process(11, "400 20 5 1 0 9 0\n", t11="14")                          # a grandchild
    process(12, "garbage\n", t12="")
    process(14, "50 3 0 0 0 0 0\n", t14="10 not-a-pid")                  # a children file we cannot read
    process(16, "", t16="")
    process(17, "7", t17="11")                                           # one field; a pid seen twice
    process(99, "900 900 0 0 0 0 0\n", t99="")                           # not ours
    # 13 is listed and already gone.
    assert sandbox.tree_rss(str(tmp_path), 10, 4096) == (100 + 20 + 3) * 4096
    assert sandbox.tree_rss(str(tmp_path), 13, 4096) == 0


@contextlib.contextmanager
def waiting(**options):
    """A small process that does nothing until the block ends."""
    process = subprocess.Popen([sys.executable, "-S", "-c", "print(flush=True); input()"],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, **options)
    try:
        process.stdout.readline()
        yield process
    finally:
        process.communicate(b"\n")


def two_of_us(measure, **options) -> None:
    """`measure` sees something, and more once another process has started."""
    alone = measure()
    with waiting(**options):
        assert measure() > alone + MIB > 2 * MIB


@pytest.mark.skipif(sys.platform != "linux", reason="reads the real /proc")
def test_the_proc_reader_on_this_system():
    two_of_us(lambda: sandbox.tree_rss("/proc", os.getpid(), os.sysconf("SC_PAGE_SIZE")))


@pytest.mark.skipif(sys.platform == "linux", reason="Linux reads /proc instead")
def test_ps_on_this_system():
    # A group of its own: in a full test run this process holds 700 MB, and a busy Mac moves some of them
    # out of memory between the two measurements.
    with waiting(process_group=0) as first:
        two_of_us(lambda: sandbox.group_rss(first.pid), process_group=first.pid)


# --------------------------------------------------------------------------- through the API


def upload(client, route: str, data: bytes):
    return client.post(route, files={"file": ("a.pdf", data, "application/pdf")})


def test_the_routes_answer_the_same_with_the_sandbox_on_plus_the_header(monkeypatch):
    calls = counted(monkeypatch)
    routes = ["/api/verify", "/api/agent?agent=underwriter&guard=true"]
    client = TestClient(api.app)
    off = [upload(client, route, sample()) for route in routes]
    assert calls == [] and not any(sandbox.HEADER in r.headers for r in off)
    monkeypatch.setenv("TWOFACE_SANDBOX", "1")
    on = [upload(client, route, sample()) for route in routes]
    assert calls == ["verify", "agent"]
    for before, after in zip(off, on):
        assert before.status_code == after.status_code == 200 and before.content == after.content
        assert re.fullmatch(r"peak=\d+MiB; seconds=\d+\.\d", after.headers[sandbox.HEADER])


def test_the_server_does_not_parse_a_sandboxed_upload(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("the server opened the upload itself")

    data = sample()
    for name in ("_check_pdf", "extract_text", "verify_pdf", "_render_pages", "_unanalyzed_report"):
        monkeypatch.setattr(api, name, forbidden)
    monkeypatch.setattr(api.guarded, "run", forbidden)
    monkeypatch.setattr(pymupdf, "open", forbidden)
    monkeypatch.setenv("TWOFACE_SANDBOX", "1")
    client = TestClient(api.app)
    assert [upload(client, route, data).status_code for route in ("/api/verify", "/api/agent")] == [200, 200]


@pytest.mark.parametrize("route", ["/api/verify", "/api/agent"])
def test_a_non_pdf_costs_no_child(monkeypatch, route):
    calls = counted(monkeypatch)
    monkeypatch.setenv("TWOFACE_SANDBOX", "1")
    r = upload(TestClient(api.app), route, b"hello, not a pdf")
    assert (r.status_code, r.json()) == (422, {"detail": "That file is not a PDF."}) and calls == []


def test_a_stopped_upload_is_a_422_and_the_server_stays_up(monkeypatch):
    monkeypatch.setenv("TWOFACE_SANDBOX", "1")
    monkeypatch.setenv("TWOFACE_SANDBOX_SECONDS", "0.05")
    client = TestClient(api.app)
    r = upload(client, "/api/verify", sample())
    assert (r.status_code, r.json()) == (422, {"detail": sandbox.TOO_SLOW.format(0.05)})
    assert api._uploads.in_flight == 0 and client.get("/api/health").status_code == 200
