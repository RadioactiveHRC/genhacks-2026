"""macOS-only checks. CI runs on Linux, so these guard the team's own laptops."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

import pdfs

REPO = Path(__file__).resolve().parents[2]
# What the official MCP SDK passes to a stdio server it starts (mcp/client/stdio.py):
# no TMPDIR, so Python's temp dir falls back to /tmp.
MCP_ENV = ("HOME", "LOGNAME", "PATH", "SHELL", "TERM", "USER")


@pytest.mark.skipif(sys.platform != "darwin", reason="Leptonica only rewrites /tmp paths on Apple platforms")
def test_ocr_works_when_tmpdir_is_unset(tmp_path):
    """Leptonica rewrites /tmp/... to the per-user temp folder on macOS, so pytesseract's
    temp image vanished and every crop came back unreadable: REVIEW instead of BLOCK."""
    pdf = tmp_path / "poisoned.pdf"
    pdf.write_bytes(pdfs.build(pdfs.invisible))
    env = {k: os.environ[k] for k in MCP_ENV if k in os.environ}
    code = "import sys; from twoface import verify_pdf; print(verify_pdf(open(sys.argv[1], 'rb').read()).verdict.value)"
    out = subprocess.run([sys.executable, "-c", code, str(pdf)], cwd=REPO, env=env,
                         capture_output=True, text=True, timeout=180)
    assert out.stdout.strip() == "BLOCK", out.stderr[-800:]
