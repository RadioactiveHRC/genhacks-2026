"""The upload sandbox: each uploaded PDF is checked in a fresh child process.

Files of 1 to 5 KB could take down or freeze the whole server. A JPEG 2000 picture that
declares a huge size is decoded at that size before any of our pixel caps apply (9,000 x
9,000 took 521 MB), one character map can turn 3 KB into 49 MB of text, and 400 transparency
groups keep MuPDF inside one call for over 75 s, where Python cannot interrupt it. Caps on
what we send back cannot bound what a decoder does first. A process boundary can: the server
watches the child and kills it when it passes a limit of memory, time or answer size. The
upload is then refused with a 422, and the server stays up.

The sandbox can refuse a file. It can never change an answer: an answer counts only if the
child ended by itself, inside every limit. It is not a defence against a bug that lets a file
run code: the child runs as the same user with the same environment.

This module holds both sides: `run` is the server's, `child_main` is what the child does.
Off unless TWOFACE_SANDBOX=1 (the Dockerfile sets it): the tests patch names inside
twoface.api, and a patch cannot reach a child process. What only POSIX has is used inside
functions, so this module can be imported anywhere.
"""

from __future__ import annotations

import json
import logging
import os
import selectors
import signal
import subprocess
import sys
import tempfile
import time
import traceback
from contextlib import suppress
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Optional

from . import errors
from .errors import PDFTooCostly, SettingError, TwoFaceError

log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent
MIB = 1024 * 1024
# What one upload gets unless a setting says otherwise. In CI's 512 MB container a check of a
# sample peaks at 168 MiB and takes 2 to 3 s, a 5 MB noisy scan at 198 MiB, and five honest
# pages of noise at 231 MiB in 10 s; with the hostile files stopped at this limit, the whole
# container peaked at 369 MiB. (At 260 the noise pages were refused more often than not on a
# Mac, where they need 262 MiB.) Some honest files need more than this: see docs/API.md.
DEFAULT_MB = 300
DEFAULT_SECONDS = 60
MAX_MB = 16 * 1024   # past these a setting is a typing mistake, not a limit
MAX_SECONDS = 3600
# Five previews at their 1 MB limit are 6.7 MB as base64. The text the agent reads has no
# limit of its own, and hidden text has made it 49 MB.
ANSWER_BYTES = 12 * MIB
SPARE_MB = 64        # what a check needs on top of the child's imports, at the very least
WAKE_SECONDS = 0.003  # memory can grow 6 GB a second: 3 ms of that is 18 MB
PS_SECONDS = 0.1     # where there is no /proc, each look costs a process
REAP_SECONDS = 0.5   # how long a killed process may take to end before we stop waiting for it
HEADER = "X-TwoFace-Sandbox"
COMMAND = "from twoface.sandbox import child_main; child_main()"  # not -m: it would load this module twice

TOO_MUCH_MEMORY = ("Checking that PDF needs more memory than this server gives one file, so it was stopped. "
                   "The file was not checked.")
TOO_SLOW = "Checking that PDF took longer than {:g} seconds, so it was stopped. The file was not checked."
TOO_BIG = ("The answer for that PDF grew larger than this server sends, so the check was stopped. "
           "The file was not checked.")
DIED = "The checker stopped unexpectedly on that PDF. The file was not checked."


@dataclass(frozen=True)
class Limits:
    """What one upload gets."""

    memory_mb: float = DEFAULT_MB  # resident memory of the child and all it starts, in MiB
    seconds: float = DEFAULT_SECONDS
    answer_bytes: int = ANSWER_BYTES


class SandboxError(RuntimeError):
    """The checker failed on a bug of ours, not on the file. The API answers 500."""


# --------------------------------------------------------------------------- settings


def _number(name: str, default: int, most: int) -> float:
    raw = os.environ.get(name, "")
    if not raw.strip():
        return default
    try:
        value = float(raw)
    except ValueError:
        value = 0.0
    if not 0 < value <= most:  # also false for "nan"
        raise SettingError(f"{name}={raw!r} is not understood. Use a number above 0 and at most {most}.")
    return int(value) if value.is_integer() else value


def from_env() -> Optional[Limits]:
    """The limits that TWOFACE_SANDBOX and its two settings ask for; None when it is off.
    A value we do not know is a SettingError, also for a limit while the sandbox is off."""
    limits = Limits(_number("TWOFACE_SANDBOX_MB", DEFAULT_MB, MAX_MB),
                    _number("TWOFACE_SANDBOX_SECONDS", DEFAULT_SECONDS, MAX_SECONDS))
    raw = os.environ.get("TWOFACE_SANDBOX", "")
    switch = raw.strip().lower()
    if switch in ("", "0", "false", "no", "off"):
        return None
    if switch not in ("1", "true", "yes", "on"):
        raise SettingError(f"TWOFACE_SANDBOX={raw!r} is not understood. Use 1 (on) or 0 (off).")
    if os.name != "posix" or not hasattr(os, "waitid"):  # macOS Python has waitid from 3.13
        raise SettingError(f"TWOFACE_SANDBOX={raw!r}: the sandbox needs Linux, or macOS with Python 3.13 or newer.")
    return limits


# --------------------------------------------------------------------------- measuring


def _statm(folder: str) -> bytes:
    """What `folder`/statm says, or b"" for a process that is gone."""
    try:
        with open(os.path.join(folder, "statm"), "rb") as fh:
            return fh.read()
    except OSError:
        return b""


def tree_rss(proc_root: str, pid: int, page_size: int) -> int:
    """Resident memory, in bytes, of `pid` and of every process it started (Tesseract, say),
    read from a /proc folder. A process that is gone between listing and reading counts as 0.

    A process that was just started runs in its parent's memory until it has loaded its own
    program (CPython uses vfork), and its statm is then its parent's. Counted as well, the
    child would count twice for that moment: about 167 MB twice is over the limit, and a page
    with many amounts starts hundreds of Tesseracts.
    """
    total, seen, waiting = 0, set(), [(pid, "", b"")]  # (process, its parent's folder, the parent's statm)
    while waiting:
        current, parent, before = waiting.pop()
        if current in seen:
            continue
        seen.add(current)
        folder = os.path.join(proc_root, str(current))
        statm = _statm(folder)
        # The parent is read again: it may have grown between its first reading and the start.
        if not (parent and statm in (before, _statm(parent))):
            with suppress(ValueError, IndexError):
                total += int(statm.split()[1]) * page_size  # the second field: resident pages
        try:
            threads = os.listdir(os.path.join(folder, "task"))
        except OSError:
            continue
        for thread in threads:  # each thread lists the processes that it started
            try:
                with open(os.path.join(folder, "task", thread, "children"), "rb") as fh:
                    waiting.extend((int(child), folder, statm) for child in fh.read().split())
            except (OSError, ValueError):
                pass
    return total


def _lists_children(proc_root: str = "/proc") -> bool:
    """Does this kernel say which processes a process started? tree_rss follows that list."""
    me = str(os.getpid())
    return os.path.exists(os.path.join(proc_root, me, "task", me, "children"))


def group_rss(pgid: int) -> int:
    """The same where there is no /proc (macOS, for development): the processes of one group,
    from ps, which counts in KB. 0 if ps cannot tell."""
    try:
        listing = subprocess.run(["ps", "-A", "-o", "pgid=,rss="], capture_output=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return 0
    rows = (line.split() for line in listing.splitlines())
    return sum(int(row[1]) * 1024 for row in rows if len(row) == 2 and row[0] == b"%d" % pgid)


def _meter(pid: int) -> Callable[[], int]:
    """A function that says how much memory the child and what it started hold right now.
    Where that cannot be told it says 0, and the child's own "peak" still has to be in limits."""
    if sys.platform.startswith("linux"):
        page_size = os.sysconf("SC_PAGE_SIZE")
        return lambda: tree_rss("/proc", pid, page_size)
    last = [0.0, 0]  # when ps last ran, and what it said

    def by_ps() -> int:
        if time.monotonic() - last[0] >= PS_SECONDS:
            last[:] = [time.monotonic(), group_rss(pid)]  # the child leads a group of its own
        return last[1]

    return by_ps


# --------------------------------------------------------------------------- the server's side


def run(job: str, pdf: bytes, limits: Limits, *, usage: Optional[dict] = None,
        started: Optional[Callable[[int], None]] = None, **args: Any) -> dict:
    """Do one upload job (api.UPLOAD_JOBS, or "ping") in a child process and return its dict.

    Raises the TwoFaceError the child reports, PDFTooCostly when the child passed a limit or
    stopped without an answer, and SandboxError for a bug of ours. `usage` is filled with
    "peak" (bytes, the larger of what we measured and what the child says), "seconds" and, once
    the child has ended, "status" (its exit status; below 0 it is the signal that killed it).
    `started` is told the child's pid. Works in the calling thread. Whatever happens, no
    process, zombie, open file or temporary file is left behind. That promise starts once the
    child object exists: a KeyboardInterrupt inside Popen itself can leave a process (a signal
    never raises in a server's worker thread, where this runs).
    """
    used = {} if usage is None else usage
    used.update(peak=0, seconds=0.0)
    path = os.environ.get("PYTHONPATH")
    env = {**os.environ, "PYTHONPATH": f"{ROOT}{os.pathsep}{path}" if path else str(ROOT)}
    # A folder for what the child and Tesseract put in temporary files. A killed check skips
    # the `finally` that removes them (each kill left two files, crops of somebody's document),
    # so we remove the whole folder, after the kill, on every way out.
    scratch = tempfile.TemporaryDirectory(prefix="twoface-upload-", ignore_cleanup_errors=True)
    # The job itself goes in a file and not a pipe: writing 5 MB can then never wait for a child
    # that is not reading.
    with scratch as folder, tempfile.TemporaryFile() as job_file:
        header = {"job": job, "args": args, "seconds": limits.seconds, "tmp": folder}
        job_file.write(json.dumps(header).encode() + b"\n")
        job_file.write(pdf)
        job_file.seek(0)
        begun = time.monotonic()
        # stderr goes nowhere: what MuPDF and pypdf print there quotes names from the file.
        child = subprocess.Popen([sys.executable, "-c", COMMAND], cwd=ROOT, env=env, stdin=job_file,
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                 start_new_session=True, close_fds=True)
        try:
            try:
                if started is not None:
                    started(child.pid)
                answer = _watch(child, limits, begun, used)
            finally:
                _end(child)
                used.update(seconds=time.monotonic() - begun, status=child.returncode)
            return _judge(child.returncode, answer, limits, used)
        except PDFTooCostly as exc:
            log.warning("an upload was stopped after %.1f s at %.0f MiB: %s",
                        used["seconds"], used["peak"] / MIB, exc)
            raise


def _watch(child: "subprocess.Popen[bytes]", limits: Limits, begun: float, used: dict) -> bytes:
    """Collect the child's answer and watch its limits until it has ended. A passed limit
    raises, and `run` then kills the child."""
    pipe = child.stdout.fileno()
    os.set_blocking(pipe, False)
    memory, answer, reading = _meter(child.pid), bytearray(), True
    with selectors.DefaultSelector() as selector:
        selector.register(pipe, selectors.EVENT_READ)
        while True:
            # WNOWAIT looks without reaping: the pid stays ours until _end has used it. Asked
            # before reading, so whatever an ended child wrote is in the pipe by then.
            ended = os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None
            if not ended:
                if reading:
                    selector.select(WAKE_SECONDS)
                else:
                    time.sleep(WAKE_SECONDS)  # a closed pipe is always "ready": waiting on it would spin
            while reading:
                try:
                    piece = os.read(pipe, MIB)
                except BlockingIOError:
                    break
                if not piece:
                    reading = False
                    selector.unregister(pipe)
                answer += piece
                if len(answer) > limits.answer_bytes:
                    raise PDFTooCostly(TOO_BIG)
                if not ended:
                    break  # one piece a look: a fast writer must not keep us from the other limits
            if time.monotonic() - begun > limits.seconds:
                raise PDFTooCostly(TOO_SLOW.format(limits.seconds))
            used["peak"] = max(used["peak"], memory())
            if used["peak"] > limits.memory_mb * MIB:
                raise PDFTooCostly(TOO_MUCH_MEMORY)
            if ended:
                return bytes(answer)


def _end(child: "subprocess.Popen[bytes]") -> None:
    """Kill whatever is left of the child's process group, reap the child, close the pipe.
    A child that ended by itself has its exit status already, and killing cannot change it."""
    # Before the child is reaped: until then its pid, which is also the number of the group,
    # cannot be given to a new process. Nothing alive is left to kill after a clean end (macOS
    # then says "not permitted" rather than "no such process").
    with suppress(ProcessLookupError, PermissionError):
        os.killpg(child.pid, signal.SIGKILL)
    child.wait()
    child.stdout.close()
    _reap_group(child.pid)


def _reap_group(group: int) -> None:
    """Collect what the child had started and left running: a Tesseract, say, when we killed.

    Such a process ends a moment after its parent and is then handed to the first process of
    the container. In our image that is this server (the shell in CMD replaces itself with
    uvicorn), and nobody else would ever collect it: one place in the process table held for
    good, for every upload stopped during OCR. Only this group is asked for, so no other child
    of the server is touched. Where something else inherits such a process (an init, or launchd
    on a Mac), none of it is ours, and the first look says so.
    """
    until = time.monotonic() + REAP_SECONDS
    while True:
        try:
            if os.waitid(os.P_PGID, group, os.WEXITED | os.WNOHANG) is not None:
                continue  # collected one; there may be more
        except OSError:  # ChildProcessError: nothing of ours is (left) in that group
            return
        if time.monotonic() > until:
            return  # still not ended after SIGKILL: do not hold the upload lane for it
        time.sleep(0.001)


def _judge(returncode: int, answer: bytes, limits: Limits, used: dict) -> dict:
    """What an ended child's answer means. Only exit status 0, one object of the expected shape
    and both memory figures inside the limit give a result; everything else is a refusal."""
    reply = _read_reply(answer) if returncode == 0 else None
    if reply is None:  # killed by someone else, crashed, or an answer we cannot read
        raise PDFTooCostly(DIED)
    # The child's own figure too: our looks can be far apart, and a spike fits between two.
    used["peak"] = max(used["peak"], reply["peak"])
    if used["peak"] > limits.memory_mb * MIB:
        raise PDFTooCostly(TOO_MUCH_MEMORY)
    if reply["ok"]:
        return reply["result"]
    if reply["error"] is None:
        log.error("the upload checker failed: %s", reply["where"])
        raise SandboxError(f"the upload checker failed: {reply['where']}")
    kind = getattr(errors, reply["error"], None)
    if not (isinstance(kind, type) and issubclass(kind, TwoFaceError)):
        kind = TwoFaceError
    raise kind(reply["detail"])


def _read_reply(answer: bytes) -> Optional[dict]:
    """The child's answer, or None if it is not one JSON object of a shape `child_main` writes."""
    try:
        reply = json.loads(answer)
    except (ValueError, RecursionError):
        return None
    if not isinstance(reply, dict) or type(reply.get("peak")) is not int or not 0 <= reply["peak"] < 2**62:
        return None  # (a peak that no computer has: below 0, or too big to make a float of)
    if reply.get("ok") is True:
        return reply if isinstance(reply.get("result"), dict) else None
    if reply.get("ok") is not False or "error" not in reply:
        return None
    words = "where" if reply["error"] is None else "detail"
    good = isinstance(reply.get(words), str) and isinstance(reply["error"], (str, type(None)))
    return reply if good else None


def header_value(usage: dict) -> str:
    """The HEADER of an answer: how close this upload came to the limits, on this machine."""
    return f"peak={usage['peak'] / MIB:.0f}MiB; seconds={usage['seconds']:.1f}"


def check_start(limits: Limits) -> None:
    """Start one child before the first visitor does. A deploy on which no upload could ever
    pass must fail at the start, with the reason in the log, not at the first upload."""
    used: dict = {}
    try:
        run("ping", b"", replace(limits, memory_mb=MAX_MB), usage=used)  # measured here, judged below
    except PDFTooCostly as exc:
        if str(exc) == DIED:  # a failed import, say, or the kernel's OOM killer: no limit of ours
            raise SettingError(f"TWOFACE_SANDBOX is on, but its checker process stopped before it saw a file "
                               f"(exit status {used['status']}; below 0 it is the signal that killed it).") from exc
        raise SettingError(f"TWOFACE_SANDBOX is on with TWOFACE_SANDBOX_SECONDS={limits.seconds:g}, "
                           f"and its checker process could not even start: {exc}") from exc
    except Exception as exc:
        raise SettingError(f"TWOFACE_SANDBOX is on, but its checker process cannot be started: {exc}") from exc
    cost = used["peak"] / MIB
    if cost + SPARE_MB > limits.memory_mb:
        raise SettingError(f"TWOFACE_SANDBOX_MB={limits.memory_mb:g} is too low: the checker process uses "
                           f"{cost:.0f} MB before it has seen a file, and needs {SPARE_MB} MB more to check one.")
    if sys.platform.startswith("linux") and not _lists_children():
        log.warning("this kernel does not list the processes that a checker starts, so the memory of its "
                    "Tesseract runs is not counted against TWOFACE_SANDBOX_MB")


# --------------------------------------------------------------------------- the child's side


def child_main() -> None:
    """One job: read it from stdin, do it, write one JSON object to our first stdout, leave."""
    out = os.dup(1)
    os.dup2(os.open(os.devnull, os.O_WRONLY), 1)  # nothing a library prints can damage the answer
    header = json.loads(sys.stdin.buffer.readline())
    pdf = sys.stdin.buffer.read()
    signal.alarm(int(header["seconds"]) + 10)  # a backstop: we still end if the server dies
    tempfile.tempdir = header["tmp"]  # pytesseract's files too: the server removes this folder
    _give_way()
    try:
        from . import api, ocr_library

        ocr_library.load()  # once, instead of one start of the program per number; for "ping" too, to measure it
        result = {} if header["job"] == "ping" else api.UPLOAD_JOBS[header["job"]](pdf, **header["args"])
        text = json.dumps(result).encode()
        parts = [b'{"ok": true, "result": ', text, b', "peak": %d}' % _own_peak()]
    except TwoFaceError as exc:
        reply = {"ok": False, "error": type(exc).__name__, "detail": str(exc), "peak": _own_peak()}
        parts = [json.dumps(reply).encode()]
    except BaseException as exc:  # noqa: BLE001 - whatever it was, the server must hear of it
        # Never the message of an unexpected error: it can quote the file.
        where = traceback.extract_tb(exc.__traceback__)[-1]
        at = f"{type(exc).__name__} at {Path(where.filename).name}:{where.lineno}"
        parts = [json.dumps({"ok": False, "error": None, "where": at, "peak": _own_peak()}).encode()]
    with os.fdopen(out, "wb") as pipe:
        for part in parts:
            pipe.write(part)
    os._exit(0)  # at once: nothing is left to tidy that the end of the process does not


def _give_way() -> None:
    """Make this process the one that yields, as far as the system lets us."""
    # No RLIMIT_AS, RLIMIT_DATA or anything else that makes an allocation fail in here. MuPDF,
    # libjpeg and OpenJPEG swallow a failed allocation and carry on (a picture that cannot be
    # decoded is just not drawn), so such a limit could change what the page looks like to us,
    # and with it the verdict. Killing is the only answer to a passed limit.
    if sys.platform.startswith("linux"):
        with suppress(OSError):  # if the container runs out of memory, the kernel should pick us
            Path("/proc/self/oom_score_adj").write_text("1000")
    with suppress(OSError):
        os.nice(5)  # the health check must stay prompt on one shared CPU
    with suppress(OSError, ValueError):
        import resource

        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))  # no core files


def _own_peak(status: str = "/proc/self/status") -> int:
    """This process's own largest resident memory, in bytes.

    Not getrusage on Linux: that figure is kept across exec (getrusage(2)), so it includes the
    peak of the server that started us, and a server that once passed the limit would refuse
    every upload after that. VmHWM belongs to the memory that exec made new. Where it cannot be
    read we fall back to getrusage, which is never too low.
    """
    if sys.platform.startswith("linux"):
        with suppress(OSError, ValueError, IndexError, StopIteration):
            with open(status, "rb") as fh:  # in kB
                return next(int(line.split()[1]) * 1024 for line in fh if line.startswith(b"VmHWM:"))
    import resource

    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak if sys.platform == "darwin" else peak * 1024
