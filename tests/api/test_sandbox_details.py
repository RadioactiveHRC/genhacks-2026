"""More about the upload sandbox (twoface/sandbox.py): the details that could change without
test_sandbox.py noticing. Kept apart so that both files stay readable."""

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import pymupdf
import pypdf
import pytest
from fastapi.testclient import TestClient

from scripts import smoke_pdfs
from tests.api.test_sandbox import MIB, _settings, check, inside_child, nothing_left, sample, upload  # noqa: F401
from twoface import api, sandbox
from twoface.errors import PDFTooCostly, SettingError

pytestmark = pytest.mark.skipif(not hasattr(os, "waitid"), reason="the sandbox needs os.waitid")


# --------------------------------------------------------------------------- the child's own peak


def test_on_linux_the_childs_peak_is_not_the_one_that_exec_keeps(monkeypatch, tmp_path):
    """getrusage's figure holds the server's peak too, so the child reads VmHWM."""
    import resource

    kept = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024
    status = tmp_path / "status"
    status.write_text("Name:\tpython\nVmPeak:\t  900000 kB\nVmHWM:\t    1234 kB\nVmRSS:\t    1000 kB\n")
    monkeypatch.setattr(sys, "platform", "linux")
    assert sandbox._own_peak(str(status)) == 1234 * 1024
    status.write_text("Name:\tpython\n")  # a system that does not say: too high is safe, 0 is not
    assert sandbox._own_peak(str(status)) >= kept > 0
    assert sandbox._own_peak(str(tmp_path / "gone")) >= kept


def test_the_childs_peak_does_not_carry_what_its_caller_has_held():
    """Only Linux keeps the figure across exec, so only there can this fail."""
    len(bytes([1]) * (400 * MIB))  # held and let go: this process's own peak is now over 400 MB
    usage: dict = {}
    sandbox.run("ping", b"", sandbox.Limits(memory_mb=sandbox.MAX_MB), usage=usage)
    assert usage["peak"] < 300 * MIB


# --------------------------------------------------------------------------- the /proc reader


def fake_proc(root, processes) -> None:
    """A /proc folder from (pid, its statm, {thread: the pids it started})."""
    for pid, statm, threads in processes:
        (root / str(pid) / "task").mkdir(parents=True)
        (root / str(pid) / "statm").write_text(statm)
        for thread, children in threads.items():
            (root / str(pid) / "task" / thread).mkdir()
            (root / str(pid) / "task" / thread / "children").write_text(children)


def test_a_process_still_in_its_parents_memory_is_counted_once(tmp_path, monkeypatch):
    """Right after vfork the new process shows its parent's memory, field for field."""
    fake_proc(tmp_path, [(10, "900 100 5 1 0 50 0\n", {"10": "11 12"}),
                         (11, "900 100 5 1 0 50 0\n", {}),   # not its own program yet
                         (12, "900 100 5 1 0 60 0\n", {})])  # the same size, but its own memory
    assert sandbox.tree_rss(str(tmp_path), 10, 4096) == (100 + 100) * 4096
    real, reads = sandbox._statm, []

    def growing(folder: str) -> bytes:
        """Process 10 grows after it was first read, and before it starts process 11."""
        if os.path.basename(folder) == "10":
            reads.append(folder)
            return b"900 100 5 1 0 50 0\n" if len(reads) == 1 else b"950 130 5 1 0 80 0\n"
        return b"950 130 5 1 0 80 0\n" if os.path.basename(folder) == "11" else real(folder)

    monkeypatch.setattr(sandbox, "_statm", growing)
    assert sandbox.tree_rss(str(tmp_path), 10, 4096) == (100 + 100) * 4096
    # And the other way round: 11 has its own program by the time 10, which then grows, is read again.
    reads.clear()
    monkeypatch.setattr(sandbox, "_statm", lambda folder: real(str(tmp_path / "10"))
                        if os.path.basename(folder) == "11" else growing(folder))
    assert sandbox.tree_rss(str(tmp_path), 10, 4096) == (100 + 100) * 4096


# --------------------------------------------------------------------------- temporary files


@pytest.mark.parametrize("stuck", [False, True], ids=["answered", "killed"])
def test_no_temporary_file_of_an_upload_is_left(inside_child, nothing_left, monkeypatch, tmp_path, stuck):
    """pytesseract writes a crop of the page to a temporary file and removes it in a `finally`,
    which a killed child never reaches."""
    box = tmp_path / "temp"
    box.mkdir()
    monkeypatch.setenv("TMPDIR", str(box))  # for the child
    monkeypatch.setattr(tempfile, "tempdir", str(box))  # for this process, which has it by heart
    inside_child(f"""
        import tempfile, time, pymupdf
        real = pymupdf.open
        def writes(*args, **kwargs):
            with tempfile.NamedTemporaryFile(prefix="tess_", delete=False) as left:
                open(MARK, "w").write(left.name)
            if {stuck}:
                time.sleep(30)
            return real(*args, **kwargs)
        pymupdf.open = writes
    """)
    if stuck:
        with pytest.raises(PDFTooCostly):
            check(sample(), sandbox.Limits(seconds=2), started=nothing_left)
    else:
        check(sample(), started=nothing_left)
    assert os.path.basename(inside_child.mark.read_text()).startswith("tess_")  # it was written,
    assert os.listdir(box) == []  # and it is gone


# --------------------------------------------------------------------------- answers and endings


@pytest.mark.parametrize("peak", [-1, 2**62, 10**400], ids=["below 0", "2**62", "10**400"])
def test_a_peak_that_no_computer_has_is_not_an_answer(peak):
    answer = b'{"ok": true, "result": {}, "peak": %d}' % peak
    with pytest.raises(PDFTooCostly) as refused:
        sandbox._judge(0, answer, sandbox.Limits(), {"peak": 0})
    assert str(refused.value) == sandbox.DIED


@pytest.mark.parametrize("code, status", [("import sys; sys.exit(3)", "3"),
                                          ("import os, signal; os.kill(os.getpid(), signal.SIGKILL)", "-9")])
def test_a_checker_that_dies_at_the_start_says_so_and_blames_no_setting(monkeypatch, code, status):
    monkeypatch.setattr(sandbox, "COMMAND", code)
    with pytest.raises(SettingError, match=rf"stopped before it saw a file \(exit status {status};") as refused:
        sandbox.check_start(sandbox.Limits())
    assert "TWOFACE_SANDBOX_SECONDS" not in str(refused.value)


def test_the_four_messages_word_for_word():
    assert sandbox.TOO_MUCH_MEMORY == ("Checking that PDF needs more memory than this server gives one file, so it "
                                       "was stopped. The file was not checked.")
    assert sandbox.TOO_SLOW.format(60.0) == ("Checking that PDF took longer than 60 seconds, so it was stopped. "
                                             "The file was not checked.")
    assert sandbox.TOO_BIG == ("The answer for that PDF grew larger than this server sends, so the check was "
                               "stopped. The file was not checked.")
    assert sandbox.DIED == "The checker stopped unexpectedly on that PDF. The file was not checked."


@pytest.mark.parametrize("answer", [b'{"ok": 1, "result": {}, "peak": 1}',
                                    b'{"ok": 0, "error": "NotAPDF", "detail": "x", "peak": 1}',
                                    b'{"error": "NotAPDF", "detail": "x", "peak": 1}'])
def test_ok_must_be_true_or_false(answer):
    with pytest.raises(PDFTooCostly) as refused:
        sandbox._judge(0, answer, sandbox.Limits(), {"peak": 0})
    assert str(refused.value) == sandbox.DIED


# --------------------------------------------------------------------------- watching the child


def test_the_size_limit_counts_the_whole_answer():
    assert len(json.dumps(check(sample()))) > 100_000  # more than one read of a pipe returns
    with pytest.raises(PDFTooCostly) as refused:
        check(sample(), sandbox.Limits(answer_bytes=90_000))
    assert str(refused.value) == sandbox.TOO_BIG


def watched(monkeypatch, seen=lambda: 0) -> list:
    """Replace what measures memory: the list grows by one at every look."""
    looks: list = []
    monkeypatch.setattr(sandbox, "_meter", lambda pid: lambda: looks.append(1) or seen())
    return looks


def test_memory_is_looked_at_every_few_ms(monkeypatch):
    looks = watched(monkeypatch)
    with pytest.raises(PDFTooCostly):
        check(smoke_pdfs.make_stalling_pdf(), sandbox.Limits(seconds=1))
    assert len(looks) > 40  # about 300 at 3 ms; 3 at 500 ms


def test_a_closed_pipe_does_not_make_the_server_spin(monkeypatch, inside_child):
    inside_child("""
        import os, time, pymupdf
        def stuck(*args, **kwargs):
            os.closerange(3, 256)  # the child's copy of stdout with them: the server reads the end
            time.sleep(30)
        pymupdf.open = stuck
    """)
    looks = watched(monkeypatch)
    with pytest.raises(PDFTooCostly):
        check(sample(), sandbox.Limits(seconds=1.5))
    assert len(looks) < 1000  # at most 500 at 3 ms


def test_the_largest_look_is_kept(monkeypatch):
    first = iter([200 * MIB])
    watched(monkeypatch, lambda: next(first, 0))
    usage: dict = {}
    check(sample(), usage=usage)
    assert usage["peak"] >= 200 * MIB


def fake_ps(monkeypatch, listing: bytes) -> list:
    calls: list = []
    monkeypatch.setattr(sandbox.subprocess, "run", lambda *a, **kw: calls.append(1) or SimpleNamespace(stdout=listing))
    return calls


def test_ps_counts_only_that_group(monkeypatch):
    fake_ps(monkeypatch, b"   12    100\n  123    700\n    1     50\n   12      5\n")
    assert sandbox.group_rss(12) == 105 * 1024


def test_ps_is_asked_again_after_100_ms(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(sandbox.sys, "platform", "darwin")
    monkeypatch.setattr(sandbox, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    calls = fake_ps(monkeypatch, b"7 10\n")
    look = sandbox._meter(7)
    for now, runs in ((100.0, 1), (100.05, 1), (100.101, 2), (100.15, 2), (100.21, 3)):
        clock[0] = now
        assert look() == 10 * 1024 and len(calls) == runs, now


def test_linux_looks_at_proc(monkeypatch):
    seen: list = []
    monkeypatch.setattr(sandbox.sys, "platform", "linux")
    monkeypatch.setattr(sandbox, "tree_rss", lambda *a: seen.append(a) or 7)
    assert sandbox._meter(42)() == 7 and seen == [("/proc", 42, os.sysconf("SC_PAGE_SIZE"))]


def test_the_proc_reader_reads_every_thread_and_survives_a_bad_number(tmp_path):
    fake_proc(tmp_path, [(10, "900 100", {"10": "11", "15": "12"}), (11, "1 two", {}), (12, "5 3", {})])
    assert sandbox.tree_rss(str(tmp_path), 10, 4096) == 103 * 4096


# --------------------------------------------------------------------------- the child itself


def test_the_child_hides_its_stderr_writes_no_core_and_leaves_at_once(inside_child, capfd):
    """What a library prints to stderr quotes names from the file, and a core file holds the file."""
    import resource

    soft, hard = resource.getrlimit(resource.RLIMIT_CORE)
    inside_child("""
        import atexit, os, resource, pymupdf
        real = pymupdf.open
        def noted(*args, **kwargs):
            os.write(2, b"a-name-from-the-file")
            open(MARK, "w").write(str(resource.getrlimit(resource.RLIMIT_CORE)[0]))
            return real(*args, **kwargs)
        pymupdf.open = noted
        atexit.register(lambda: open(MARK, "a").write(" tidied"))  # not run after os._exit
    """)
    # Allow core files here, so that the child has something to switch off.
    resource.setrlimit(resource.RLIMIT_CORE, (1024 if hard < 0 else min(1024, hard), hard))
    try:
        check(sample())
    finally:
        resource.setrlimit(resource.RLIMIT_CORE, (soft, hard))
    assert inside_child.mark.read_text() == "0"
    assert "a-name-from-the-file" not in capfd.readouterr().err


def test_on_linux_the_child_asks_to_be_the_one_the_kernel_stops(monkeypatch):
    """_give_way is run here, with everything that would change this process replaced."""
    import resource

    done: list = []
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(Path, "write_text", lambda self, text: done.append((self.as_posix(), text)))
    monkeypatch.setattr(os, "nice", lambda by: done.append(("nice", by)))
    monkeypatch.setattr(resource, "setrlimit", lambda what, to: done.append(("core", to)))
    sandbox._give_way()
    assert done == [("/proc/self/oom_score_adj", "1000"), ("nice", 5), ("core", (0, 0))]


def test_the_child_finds_our_code_without_help(monkeypatch):
    monkeypatch.delenv("PYTHONPATH", raising=False)
    monkeypatch.setenv("PYTHONSAFEPATH", "1")  # python then leaves the current folder out of its path
    sandbox.run("ping", b"", sandbox.Limits(memory_mb=sandbox.MAX_MB))


# --------------------------------------------------------------------------- settings and the start


@pytest.mark.parametrize("name, value", [("TWOFACE_SANDBOX_SECONDS", "3601"), ("TWOFACE_SANDBOX_MB", "16385")])
def test_just_past_the_largest_setting(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(SettingError, match=f"{name}="):
        sandbox.from_env()


def test_a_blank_limit_is_the_default(monkeypatch):
    monkeypatch.setenv("TWOFACE_SANDBOX", "1")
    monkeypatch.setenv("TWOFACE_SANDBOX_MB", "  ")
    assert sandbox.from_env() == sandbox.Limits()


def test_the_start_wants_64_mb_to_spare():
    usage: dict = {}
    sandbox.run("ping", b"", sandbox.Limits(memory_mb=sandbox.MAX_MB), usage=usage)
    with pytest.raises(SettingError, match="is too low"):  # enough for the imports, not for 64 MB more
        sandbox.check_start(sandbox.Limits(memory_mb=round(usage["peak"] / MIB) + 40))


def test_health_shows_the_set_limits(monkeypatch):
    monkeypatch.setenv("TWOFACE_SANDBOX", "1")
    monkeypatch.setenv("TWOFACE_SANDBOX_MB", "300")
    monkeypatch.setenv("TWOFACE_SANDBOX_SECONDS", "30")
    assert TestClient(api.app).get("/api/health").json()["sandbox"] == {"memory_mb": 300, "seconds": 30}


# --------------------------------------------------------------------------- the upload routes


def test_the_header_gives_the_real_numbers(monkeypatch):
    assert sandbox.header_value({"peak": 150 * MIB, "seconds": 2.34}) == "peak=150MiB; seconds=2.3"
    monkeypatch.setenv("TWOFACE_SANDBOX", "1")
    said = upload(TestClient(api.app), "/api/verify", sample()).headers[sandbox.HEADER]
    peak, seconds = (part.split("=")[1] for part in said.split("; "))
    assert 40 < int(peak.removesuffix("MiB")) <= 300 and 0 < float(seconds) <= 60


def test_the_server_opens_no_pdf_with_either_library(monkeypatch):
    opened: list = []

    def noted(*args, **kwargs):  # counted as well as raised: a caller may swallow the error
        opened.append(1)
        raise AssertionError("the server opened the upload itself")

    data = sample()
    monkeypatch.setattr(pypdf.PdfReader, "__init__", noted)
    monkeypatch.setattr(pymupdf.Document, "__init__", noted)
    monkeypatch.setenv("TWOFACE_SANDBOX", "1")
    client = TestClient(api.app)
    assert [upload(client, r, data).status_code for r in ("/api/verify", "/api/agent")] == [200, 200]
    assert opened == []


@pytest.mark.parametrize("sandboxed", ["0", "1"])
def test_the_upload_routes_hand_on_what_they_were_given(monkeypatch, sandboxed):
    monkeypatch.setenv("TWOFACE_SANDBOX", sandboxed)
    given: list = []
    if sandboxed == "0":
        for job, real in list(api.UPLOAD_JOBS.items()):
            monkeypatch.setitem(api.UPLOAD_JOBS, job,
                                lambda data, _real=real, **kw: given.append(kw) or _real(data, **kw))
    else:
        real_run = sandbox.run

        def run(job, data, limits, *, usage=None, **kw):
            given.append(kw)
            return real_run(job, data, limits, usage=usage, **kw)

        monkeypatch.setattr(sandbox, "run", run)
    client = TestClient(api.app)
    assert upload(client, "/api/verify", sample()).status_code == 200
    r = upload(client, "/api/agent?agent=underwriter&guard=true", sample())
    assert r.status_code == 200 and r.json()["mock"] is True
    assert given == [{"filename": "a.pdf"}, {"filename": "a.pdf", "agent": "underwriter", "guard": True}]


@pytest.mark.parametrize("sandboxed", ["0", "1"])
def test_the_pdf_mark_may_come_after_some_junk(monkeypatch, sandboxed):
    monkeypatch.setenv("TWOFACE_SANDBOX", sandboxed)
    assert upload(TestClient(api.app), "/api/verify", b"junk\n" + sample()).status_code == 200


def test_the_image_compiles_what_every_child_imports():
    """The base image has no bytecode for the standard library, and the image writes none, so
    each child would compile both again. Read from the file: no test builds the image."""
    steps = (sandbox.ROOT / "Dockerfile").read_text().replace("\\\n", " ").splitlines()
    before_user = steps[:steps.index("USER app")]  # root: the app's user cannot write there
    compiled = " ".join(step for step in before_user if step.startswith("RUN python -m compileall "))
    assert 'sysconfig.get_path("stdlib")' in compiled and "twoface agents attacks" in compiled


# --------------------------------------------------------------------------- what a killed child leaves


def test_only_the_group_of_an_ended_child_is_collected():
    """What a killed checker had started is handed to this server where it is the container's
    first process (our image). It has to be collected, or it stays in the process table for
    good; and no other child of the server may be collected with it."""
    ours, other = (subprocess.Popen(["sleep", "60"], start_new_session=True) for _ in range(2))
    try:
        os.killpg(other.pid, signal.SIGKILL)
        os.waitid(os.P_PID, other.pid, os.WEXITED | os.WNOWAIT)  # it has ended, and nobody collected it
        os.killpg(ours.pid, signal.SIGKILL)
        sandbox._reap_group(ours.pid)  # at once, so it has to wait for the dying one
        with pytest.raises(ChildProcessError):
            os.waitid(os.P_PID, ours.pid, os.WEXITED | os.WNOHANG)
        assert os.waitid(os.P_PID, other.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None
    finally:
        for process in (ours, other):
            process.kill()
            process.wait()


def test_collecting_a_group_with_nothing_of_ours_returns_at_once(monkeypatch):
    monkeypatch.setattr(sandbox, "REAP_SECONDS", 30)
    ended = subprocess.Popen(["true"], start_new_session=True)
    ended.wait()
    began = time.monotonic()
    sandbox._reap_group(ended.pid)
    assert time.monotonic() - began < 5  # far from the 30 s it would wait for something alive


def test_collecting_waits_only_so_long_for_what_is_still_alive(monkeypatch):
    monkeypatch.setattr(sandbox, "REAP_SECONDS", 0.05)
    alive = subprocess.Popen(["sleep", "60"], start_new_session=True)
    try:
        began = time.monotonic()
        sandbox._reap_group(alive.pid)
        assert 0.05 <= time.monotonic() - began < 2 and alive.poll() is None
    finally:
        alive.kill()
        alive.wait()


def test_every_ended_child_has_its_group_collected(monkeypatch):
    asked, pids = [], []
    monkeypatch.setattr(sandbox, "_reap_group", asked.append)
    sandbox.run("ping", b"", sandbox.Limits(), started=pids.append)
    assert len(pids) == 1 and asked == pids


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="only Linux lets a process ask for orphans")
def test_what_a_killed_checker_had_started_does_not_stay_as_a_zombie(inside_child):
    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)
    # PR_SET_CHILD_SUBREAPER: orphans come to this process, as they do to a container's first one.
    assert libc.prctl(36, 1, 0, 0, 0) == 0
    try:
        inside_child("""
            import subprocess, time
            subprocess.Popen(["sleep", "60"])
            time.sleep(60)
        """)
        pids: list = []
        with pytest.raises(PDFTooCostly):
            sandbox.run("ping", b"", sandbox.Limits(seconds=1.5), started=pids.append)
        with pytest.raises(ChildProcessError):  # nothing of that group is still ours to collect
            os.waitid(os.P_PGID, pids[0], os.WEXITED | os.WNOHANG | os.WNOWAIT)
    finally:
        libc.prctl(36, 0, 0, 0, 0)


def test_a_kernel_that_does_not_list_children_is_noticed(tmp_path, monkeypatch, caplog):
    me = str(os.getpid())
    assert not sandbox._lists_children(str(tmp_path))
    (tmp_path / me / "task" / me).mkdir(parents=True)
    (tmp_path / me / "task" / me / "children").write_text("")
    assert sandbox._lists_children(str(tmp_path))
    monkeypatch.setattr(sandbox.sys, "platform", "linux")
    monkeypatch.setattr(sandbox, "_lists_children", lambda: False)
    sandbox.check_start(sandbox.Limits())
    assert "is not counted against TWOFACE_SANDBOX_MB" in caplog.text
