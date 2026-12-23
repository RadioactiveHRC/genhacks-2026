"""macOS-only checks. CI runs on Linux, so these guard the team's own laptops."""

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

import pdfs

REPO = Path(__file__).resolve().parents[2]
# What the official MCP SDK passes to a stdio server it starts (mcp/client/stdio.py):
# no TMPDIR, so Python's temp dir falls back to /tmp.
MCP_ENV = ("HOME", "LOGNAME", "PATH", "SHELL", "TERM", "USER")


mac_only = pytest.mark.skipif(sys.platform != "darwin", reason="Leptonica only rewrites /tmp paths on Apple platforms")
VERDICT = "import sys; from twoface import verify_pdf; print(verify_pdf(open(sys.argv[1], 'rb').read()).verdict.value)"


def verdict_with(env: dict, pdf: Path) -> str:
    out = subprocess.run([sys.executable, "-c", VERDICT, str(pdf)], cwd=REPO, env=env, capture_output=True, text=True, timeout=180)
    assert out.returncode == 0, out.stderr[-800:]
    return out.stdout.strip()


@mac_only
def test_ocr_works_when_tmpdir_is_unset(tmp_path):
    """Leptonica rewrites /tmp/... to the per-user temp folder on macOS, so pytesseract's
    temp image vanished and every crop came back unreadable: REVIEW instead of BLOCK."""
    pdf = tmp_path / "poisoned.pdf"
    pdf.write_bytes(pdfs.build(pdfs.invisible))
    assert verdict_with({k: os.environ[k] for k in MCP_ENV if k in os.environ}, pdf) == "BLOCK"


@mac_only
def test_ocr_works_when_tmpdir_is_a_folder_under_tmp(tmp_path):
    """The same rewriting hits every path that starts with /tmp/, not only /tmp itself."""
    pdf = tmp_path / "poisoned.pdf"
    pdf.write_bytes(pdfs.build(pdfs.invisible))
    under_tmp = tempfile.mkdtemp(dir="/tmp")
    try:
        env = {k: os.environ[k] for k in MCP_ENV if k in os.environ} | {"TMPDIR": under_tmp}
        assert verdict_with(env, pdf) == "BLOCK"
    finally:
        shutil.rmtree(under_tmp, ignore_errors=True)


@mac_only
def test_importing_twoface_does_not_pin_the_temp_folder(tmp_path):
    """tempfile.gettempdir() remembers its first answer. When that answer needs no fixing,
    twoface forgets it again, so a program that sets TMPDIR after the import is still obeyed."""
    code = "import os, sys, tempfile; import twoface; os.environ['TMPDIR'] = sys.argv[1]; print(tempfile.gettempdir())"
    out = subprocess.run([sys.executable, "-c", code, str(tmp_path)], cwd=REPO, env=dict(os.environ),
                         capture_output=True, text=True, timeout=60)
    assert out.stdout.strip() == str(tmp_path), out.stderr[-800:]


@mac_only
def test_a_temp_folder_the_program_chose_itself_is_kept(tmp_path):
    """Only an answer that twoface made tempfile remember is forgotten again. A folder the
    program put into tempfile.tempdir before the import is its own choice and stays."""
    code = "import sys, tempfile; tempfile.tempdir = sys.argv[1]; import twoface; print(tempfile.tempdir)"
    out = subprocess.run([sys.executable, "-c", code, str(tmp_path)], cwd=REPO, env=dict(os.environ),
                         capture_output=True, text=True, timeout=60)
    assert out.stdout.strip() == str(tmp_path), out.stderr[-800:]


@mac_only
def test_a_temp_folder_set_after_the_import_is_fixed_too(tmp_path):
    """TMPDIR can change after twoface is imported (a server that sets up its environment
    late). The folder is looked at again before each document, so OCR keeps working."""
    pdf = tmp_path / "poisoned.pdf"
    pdf.write_bytes(pdfs.build(pdfs.invisible))
    code = ("import os, sys, tempfile; from twoface import verify_pdf; os.environ['TMPDIR'] = sys.argv[2]; "
            "tempfile.tempdir = None; print(verify_pdf(open(sys.argv[1], 'rb').read()).verdict.value, tempfile.gettempdir())")
    under_tmp = tempfile.mkdtemp(dir="/tmp")
    try:
        for folder, fixed in (("/tmp", "/private/tmp"), (under_tmp, os.path.realpath(under_tmp))):
            out = subprocess.run([sys.executable, "-c", code, str(pdf), folder], cwd=REPO, env=dict(os.environ),
                                 capture_output=True, text=True, timeout=180)
            assert out.stdout.split() == ["BLOCK", fixed], out.stderr[-800:]  # its own folder, not just /private/tmp
    finally:
        shutil.rmtree(under_tmp, ignore_errors=True)


@mac_only
def test_a_folder_twoface_chose_is_given_up_when_tmpdir_changes(tmp_path):
    """Imported with TMPDIR=/tmp, twoface pins /private/tmp. That is its own choice, not the
    program's, so a TMPDIR set later is obeyed at the next document."""
    code = ("import os, sys, tempfile; import twoface; from twoface.layer2_numeric_ocr import "
            "_keep_tesseract_temp_files_findable as again; first = tempfile.tempdir; os.environ['TMPDIR'] = sys.argv[1]; "
            "again(); print(first, tempfile.tempdir, tempfile.gettempdir())")
    out = subprocess.run([sys.executable, "-c", code, str(tmp_path)], cwd=REPO, env=dict(os.environ) | {"TMPDIR": "/tmp"},
                         capture_output=True, text=True, timeout=60)
    # Straight to the new folder, never through None: another thread may be reading it.
    assert out.stdout.split() == ["/private/tmp", str(tmp_path), str(tmp_path)], out.stderr[-800:]


@mac_only
def test_the_temp_folder_is_never_seen_half_decided_by_another_thread():
    """The folder is looked at again before each document, and the MCP server checks
    documents on several threads. While one thread decides, another must never be handed
    "/tmp": its Tesseract image would be written where Leptonica does not look."""
    code = ("import tempfile, threading; import twoface; from twoface.layer2_numeric_ocr import "
            "_keep_tesseract_temp_files_findable as again; seen = set(); "
            "look = lambda: [seen.add(tempfile.gettempdir()) for _ in range(4000)]; "
            "decide = lambda: [again() for _ in range(1500)]; "
            "ts = [threading.Thread(target=f) for f in (decide, look, decide, look)]; "
            "[t.start() for t in ts]; [t.join() for t in ts]; print(sorted(seen))")
    out = subprocess.run([sys.executable, "-c", code], cwd=REPO, env={k: os.environ[k] for k in MCP_ENV if k in os.environ},
                         capture_output=True, text=True, timeout=120)
    assert out.stdout.strip() == "['/private/tmp']", out.stdout[-300:] + out.stderr[-800:]


@mac_only
def test_a_tmp_folder_the_program_chose_is_fixed_and_stays_the_program_s(tmp_path):
    """The program set tempfile.tempdir = "/tmp" itself while TMPDIR points elsewhere. That
    is rewritten to /private/tmp so OCR works, and it is still the program's choice at the
    next document: twoface does not move the process to TMPDIR."""
    code = ("import sys, tempfile; import twoface; from twoface.layer2_numeric_ocr import "
            "_keep_tesseract_temp_files_findable as again; tempfile.tempdir = '/tmp'; again(); first = tempfile.tempdir; "
            "again(); again(); print(first, tempfile.tempdir)")
    for at_import in (str(tmp_path), "/tmp"):  # "/tmp": twoface had chosen /private/tmp itself before
        code_ = code.replace("import twoface;", "import os, twoface; os.environ['TMPDIR'] = sys.argv[1];")
        out = subprocess.run([sys.executable, "-c", code_, str(tmp_path)], cwd=REPO, env=dict(os.environ) | {"TMPDIR": at_import},
                             capture_output=True, text=True, timeout=60)
        assert out.stdout.split() == ["/private/tmp", "/private/tmp"], at_import + out.stderr[-800:]


@mac_only
def test_a_temp_folder_given_as_a_path_or_as_bytes_is_read_like_python_reads_it(tmp_path):
    """tempfile accepts a str, bytes or a Path in tempfile.tempdir. Whatever the program put
    there, before the import or after it, twoface must not crash on it, and /tmp is fixed."""
    pdf = tmp_path / "poisoned.pdf"
    pdf.write_bytes(pdfs.build(pdfs.invisible))
    for value in ("pathlib.Path(sys.argv[2])", "os.fsencode(sys.argv[2])"):
        for folder in (str(tmp_path), "/tmp"):
            for order in ("tempfile.tempdir = {v}; from twoface import verify_pdf; ", "from twoface import verify_pdf; tempfile.tempdir = {v}; "):
                code = ("import os, pathlib, sys, tempfile; " + order.format(v=value) +
                        "print(verify_pdf(open(sys.argv[1], 'rb').read()).verdict.value)")
                out = subprocess.run([sys.executable, "-c", code, str(pdf), folder], cwd=REPO, env=dict(os.environ),
                                     capture_output=True, text=True, timeout=180)
                assert out.stdout.strip() == "BLOCK", (value, folder, order, out.stderr[-600:])


@mac_only
def test_no_usable_temp_folder_is_an_ocr_failure_and_not_a_crash(tmp_path):
    """Every folder Python would try has gone (a full or unmounted disk). The document is
    then REVIEW, with OCR failed on its fields, as it was before the per-document look."""
    pdf = tmp_path / "poisoned.pdf"
    pdf.write_bytes(pdfs.build(pdfs.invisible))
    code = ("import sys, tempfile; from twoface import verify_pdf; tempfile.tempdir = None; "
            "tempfile._candidate_tempdir_list = lambda: ['/nonexistent-1', '/nonexistent-2']; "
            "r = verify_pdf(open(sys.argv[1], 'rb').read()); print(r.verdict.value, 'OCR failed' in r.summary)")
    out = subprocess.run([sys.executable, "-c", code, str(pdf)], cwd=REPO, env=dict(os.environ),
                         capture_output=True, text=True, timeout=180)
    assert out.stdout.split() == ["REVIEW", "True"], out.stdout[-300:] + out.stderr[-800:]
