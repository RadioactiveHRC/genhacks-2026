import base64
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

import pdfs
from mcp_server import server
from mcp_server.server import verify_financial_pdf
from twoface import engine, verify_pdf
from twoface.errors import NotAPDF
from twoface.schema import Report
from twoface.wrapper import TwoFaceBlocked, guard, safe_text

ROOT = Path(__file__).resolve().parents[2]


def test_guard_blocks_and_allows():
    calls = []

    @guard("invoice")
    def pay(invoice, note=""):
        calls.append(note)
        return "paid"

    assert pay(pdfs.build(pdfs.clean), note="ok") == "paid"
    with pytest.raises(TwoFaceBlocked) as e:
        pay(invoice=pdfs.build(pdfs.invisible))
    assert e.value.report.verdict.value == "BLOCK"
    assert calls == ["ok"]  # the blocked call never ran


def test_safe_text_uses_human_values():
    r = verify_pdf(pdfs.build(pdfs.invisible))
    text = safe_text(r)
    assert "Total Due: $4,200.00" in text and "42,000" not in text


def test_mcp_tool_function(tmp_path):
    data = pdfs.build(pdfs.invisible)
    p = tmp_path / "a.pdf"
    p.write_bytes(data)
    for out in (verify_financial_pdf(path=str(p)), verify_financial_pdf(pdf_base64=base64.b64encode(data).decode())):
        assert out["verdict"] == "BLOCK"
        Report.model_validate(out)
    assert "error" in verify_financial_pdf()
    assert "error" in verify_financial_pdf(path=str(tmp_path / "missing.pdf"))



# --- one document at a time, whoever calls


def test_tool_calls_on_worker_threads_take_turns(monkeypatch):
    """An MCP server runs each tool call on its own worker thread, and PyMuPDF is not
    thread-safe. The engine lets one document in at a time."""
    count = threading.Lock()
    seen = {"inside": 0, "most": 0}

    def slow_load(source, max_bytes):
        with count:
            seen["inside"] += 1
            seen["most"] = max(seen["most"], seen["inside"])
        time.sleep(0.2)  # long enough for the other threads to arrive, if nothing stops them
        with count:
            seen["inside"] -= 1
        raise NotAPDF("stop here: this test is about who is inside, not about a PDF")

    monkeypatch.setattr(engine, "_load", slow_load)
    answers: list[dict] = []
    threads = [threading.Thread(target=lambda: answers.append(verify_financial_pdf(pdf_base64="QQ==")))
               for _ in range(3)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(timeout=30)
    assert len(answers) == 3 and all("NotAPDF" in a["error"] for a in answers)
    assert seen["most"] == 1


def test_waiting_for_another_document_is_not_counted_as_this_documents_time():
    data = pdfs.build(pdfs.clean)
    alone = verify_pdf(data).timings_ms["total"]
    started = threading.Event()

    def hold():
        with engine._one_document:
            started.set()
            time.sleep(alone / 1000 * 3 + 0.5)

    holder = threading.Thread(target=hold)
    holder.start()
    assert started.wait(timeout=10)
    t = time.perf_counter()
    report = verify_pdf(data)
    waited_ms = (time.perf_counter() - t) * 1000
    holder.join(timeout=30)
    assert report.verdict.value == "PASS"
    assert waited_ms > alone * 2  # it did wait its turn ...
    assert report.timings_ms["total"] < waited_ms - 250  # ... and the wait is not in its timings


# --- the MCP server and a wrong setting


def test_the_mcp_tool_does_not_blame_the_file_for_a_wrong_setting(monkeypatch):
    monkeypatch.setenv("TWOFACE_LAYERS", "12")
    out = verify_financial_pdf(pdf_base64=base64.b64encode(pdfs.build(pdfs.clean)).decode())
    assert out["error"].startswith("TwoFace is not set up correctly, so nothing was checked: ")
    assert "TWOFACE_LAYERS" in out["error"] and "verdict" not in out


def test_the_mcp_server_starts_with_a_right_setting(monkeypatch):
    started = []
    monkeypatch.setattr(server.mcp, "run", lambda **kw: started.append(kw))
    server.main()
    assert started == [{"transport": "stdio"}]


@pytest.mark.parametrize("wrong, reason", [
    ({"TWOFACE_LAYERS": "12"}, "TWOFACE_LAYERS"),
    ({"PATH": "an-empty-folder"}, "tesseract program cannot be run"),  # OCR on, nothing to run
])
def test_the_mcp_server_does_not_start_with_a_wrong_setting(wrong, reason, tmp_path):
    """Started anyway, every call would fail one by one. The reason goes to stderr: stdout
    belongs to the protocol."""
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    env.pop("TWOFACE_LAYERS", None)
    env.update({k: str(tmp_path) if k == "PATH" else v for k, v in wrong.items()})
    r = subprocess.run([sys.executable, "-m", "mcp_server.server"], cwd=ROOT, env=env,
                       stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
    assert r.returncode == 1
    assert r.stdout == ""
    assert "twoface MCP server not started" in r.stderr and reason in r.stderr
