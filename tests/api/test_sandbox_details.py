"""More about the upload sandbox (twoface/sandbox.py): the details that could change without
test_sandbox.py noticing. Kept apart so that both files stay readable."""

import os
import sys
import tempfile

import pytest

from tests.api.test_sandbox import MIB, _settings, check, inside_child, nothing_left, sample  # noqa: F401 - fixtures
from twoface import sandbox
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
