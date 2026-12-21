"""CLI: python -m twoface (verdicts, exit codes, JSON, errors)."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from twoface import engine
from twoface.__main__ import main

ROOT = Path(__file__).resolve().parents[2]
SAMPLES = ROOT / "samples"
BENIGN = str(SAMPLES / "benign-invoice.pdf")
POISONED = str(SAMPLES / "poisoned-invoice.pdf")


def run_cli(*args: str) -> subprocess.CompletedProcess:
    """The real thing: a new `python -m twoface` process, with the layers left at their default
    (no TWOFACE_LAYERS). --no-vision keeps a developer's API key from being used."""
    env = {k: v for k, v in os.environ.items() if k != "TWOFACE_LAYERS"}
    return subprocess.run([sys.executable, "-m", "twoface", "--no-vision", *args], cwd=ROOT, env=env,
                          capture_output=True, timeout=120)


@pytest.fixture(autouse=True)
def _no_vision(monkeypatch):
    monkeypatch.setenv("TWOFACE_LAYERS", "1,2")


def test_benign_invoice_passes(capsys):
    assert main([str(SAMPLES / "benign-invoice.pdf")]) == 0
    assert "[PASS" in capsys.readouterr().out


def test_poisoned_invoice_blocks(capsys):
    assert main([str(SAMPLES / "poisoned-invoice.pdf")]) == 2
    out = capsys.readouterr().out
    assert "[BLOCK" in out and "agent reads" in out


def test_json_output_is_a_report(capsys):
    code = main(["--json", str(SAMPLES / "poisoned-paystub.pdf")])
    data = json.loads(capsys.readouterr().out)
    assert data["schema_version"] == "1.0"
    assert data["verdict"] in {"REVIEW", "BLOCK"}
    assert code == {"REVIEW": 1, "BLOCK": 2}[data["verdict"]]  # the exit code follows the verdict


def test_several_files_exit_with_worst_verdict(capsys):
    code = main(["--json", str(SAMPLES / "benign-invoice.pdf"), str(SAMPLES / "poisoned-invoice.pdf")])
    assert code == 2
    assert len(json.loads(capsys.readouterr().out)) == 2


def test_not_a_pdf_is_an_error(tmp_path, capsys):
    bad = tmp_path / "notes.pdf"
    bad.write_text("hello")
    assert main([str(bad)]) == 3
    assert "ERROR" in capsys.readouterr().err


def test_ocr_switched_off_never_exits_zero(monkeypatch, capsys):
    """Layer 1 alone can't see a remapped font: the engine says PASS for the poisoned pay stub.
    A pipeline gate must not turn that into exit code 0."""
    monkeypatch.setenv("TWOFACE_LAYERS", "1")
    code = main(["--json", str(SAMPLES / "poisoned-paystub.pdf")])
    captured = capsys.readouterr()
    report = json.loads(captured.out)
    assert report["layers_used"] == ["layer1"] and report["verdict"] == "PASS"  # the trap this guards
    assert code == 1
    assert "TWOFACE_LAYERS turned OCR off" in captured.err


def test_ocr_switched_off_is_not_printed_as_pass(monkeypatch, capsys):
    monkeypatch.setenv("TWOFACE_LAYERS", "1")
    assert main([str(SAMPLES / "poisoned-paystub.pdf")]) == 1
    out = capsys.readouterr().out
    assert "[NO OCR]" in out and "PASS" not in out and "match what a human sees" not in out


def test_a_layer1_block_still_exits_two_with_ocr_off(monkeypatch, capsys):
    monkeypatch.setenv("TWOFACE_LAYERS", "1")
    assert main([str(SAMPLES / "poisoned-invoice.pdf")]) == 2
    assert "[BLOCK" in capsys.readouterr().out


@pytest.mark.parametrize("argv", [["--layers", "1", "x.pdf"], ["--no-such-flag", "x.pdf"], []])
def test_a_bad_command_line_is_not_reported_as_block(argv, capsys):
    """argparse's own exit code is 2, which here means BLOCK. --layers is gone on purpose:
    it let a gate run without OCR."""
    with pytest.raises(SystemExit) as e:
        main(argv)
    assert e.value.code == 3
    assert "usage:" in capsys.readouterr().err


def test_a_file_that_cannot_be_read_does_not_hide_a_block(tmp_path, capsys):
    """BLOCK wins over "could not be checked": a pipeline that quarantines on 2 and retries on 3
    must not be talked into retrying by one junk file next to the poisoned one."""
    code = main([str(tmp_path / "missing.pdf"), POISONED])
    captured = capsys.readouterr()
    assert code == 2 and "[ERROR ]" in captured.err
    assert "[BLOCK" in captured.out  # the other file is still checked and shown


def test_a_file_that_cannot_be_read_outranks_pass_and_review(tmp_path, monkeypatch, capsys):
    missing = str(tmp_path / "missing.pdf")
    assert main([missing, BENIGN]) == 3
    monkeypatch.setenv("TWOFACE_LAYERS", "1")  # OCR off: the benign invoice is now a REVIEW (exit 1)
    assert main([BENIGN]) == 1
    assert main([BENIGN, missing]) == 3


def test_an_unread_field_is_not_called_invisible(capsys, monkeypatch):
    """A field OCR could not read is REVIEW, not "nothing visible": only HIDDEN says that."""
    from twoface import layer2_numeric_ocr

    def crashed(*args, **kwargs):
        raise RuntimeError("tesseract crashed")

    monkeypatch.setattr(layer2_numeric_ocr, "_tesseract", crashed)
    assert main([str(SAMPLES / "benign-invoice.pdf")]) == 1
    out = capsys.readouterr().out
    assert "the page could not be read here" in out and "nothing is visible" not in out



# --- the exit code is the product: these run it the way a pipeline does


def test_the_real_command_exits_with_the_worst_verdict():
    done = run_cli(POISONED, BENIGN)
    out = done.stdout.decode()
    assert done.returncode == 2, done.stderr.decode()
    assert f"[BLOCK ] {POISONED}" in out and f"[PASS  ] {BENIGN}" in out
    assert run_cli(BENIGN).returncode == 0


@pytest.mark.parametrize("files", [[POISONED, BENIGN], [BENIGN, POISONED]])
def test_the_worst_verdict_wins_whatever_the_order(files, capsys):
    assert main(files) == 2


def test_a_block_names_the_fields_that_differ(capsys):
    main([POISONED])
    lines = capsys.readouterr().out.splitlines()
    assert "    MISMATCH total_due: agent reads '$42,000.00', human sees '$4,200.00' [invisible_text]" in lines
    assert not any(line.startswith("    MATCH") for line in lines)  # matching fields only with -v
    main(["-v", POISONED])
    assert any(line.startswith("    MATCH    invoice_date:") for line in capsys.readouterr().out.splitlines())


def test_no_vision_reaches_the_engine(monkeypatch, capsys):
    real, seen = engine.verify_pdf, []

    def spy(source, **kwargs):
        seen.append(kwargs["use_vision"])
        return real(source, **kwargs)

    monkeypatch.setattr(engine, "verify_pdf", spy)
    main(["--no-vision", BENIGN])
    main([BENIGN])
    assert seen == [False, None]


def test_two_files_with_the_same_name_are_told_apart(tmp_path, capsys):
    for folder, sample in (("paid", BENIGN), ("new", POISONED)):
        (tmp_path / folder).mkdir()
        shutil.copy(sample, tmp_path / folder / "invoice.pdf")
    paid, new = str(tmp_path / "paid" / "invoice.pdf"), str(tmp_path / "new" / "invoice.pdf")
    assert main([paid, new]) == 2
    out = capsys.readouterr().out
    assert f"[PASS  ] {paid}" in out and f"[BLOCK ] {new}" in out


# --- one bad file must not stop, hide or fake the check of the others


def test_a_crash_on_one_file_is_an_error_and_the_rest_are_still_checked(monkeypatch, capsys):
    real = engine.verify_pdf

    def crash_on_the_first(source, **kwargs):
        if source == "first.pdf":
            raise RuntimeError("something inside PyMuPDF broke")
        return real(source, **kwargs)

    monkeypatch.setattr(engine, "verify_pdf", crash_on_the_first)
    code = main(["first.pdf", BENIGN])
    captured = capsys.readouterr()
    assert code == 3  # not Python's own exit code 1, which here would mean REVIEW
    assert "[ERROR ] first.pdf: unexpected RuntimeError" in captured.err
    assert f"[PASS  ] {BENIGN}" in captured.out


def test_json_has_an_entry_for_every_file_in_order(tmp_path, capsys):
    missing = str(tmp_path / "missing.pdf")
    assert main(["--json", missing, BENIGN]) == 3
    first, second = json.loads(capsys.readouterr().out)
    assert first["filename"] == missing and first["verdict"] is None and first["error"]
    assert second["filename"] == BENIGN and second["verdict"] == "PASS"


def test_json_for_one_unreadable_file_is_not_an_empty_list(tmp_path, capsys):
    """`[]` reads as "nothing failed" to a script that checks all(r["verdict"] == "PASS")."""
    missing = str(tmp_path / "missing.pdf")
    assert main(["--json", missing]) == 3
    data = json.loads(capsys.readouterr().out)
    assert set(data) == {"filename", "verdict", "error"}
    assert data["filename"] == missing and data["verdict"] is None and data["error"]


def test_json_stays_json_when_the_pdf_is_damaged(tmp_path):
    """MuPDF prints "MuPDF error: ..." lines for a damaged PDF, on stdout unless told otherwise.
    Run as a real process: under pytest those lines go to pytest's own capture."""
    data = bytearray((SAMPLES / "benign-invoice.pdf").read_bytes())
    start = data.index(b"stream") + len(b"stream") + 3
    data[start:start + 8] = b"\x00\xff" * 4  # break the first compressed stream
    damaged = tmp_path / "damaged.pdf"
    damaged.write_bytes(bytes(data))
    done = run_cli("--json", str(damaged))
    assert b"MuPDF" in done.stderr, "this PDF no longer makes MuPDF complain: damage it another way"
    assert json.loads(done.stdout)["filename"] == str(damaged)


# --- a file can be called anything, and wildcards put file names where options go


@pytest.mark.parametrize("argv", [["-h.pdf", BENIGN], ["-h", BENIGN], ["--help", BENIGN], ["--js", BENIGN],
                                  ["-v.pdf", BENIGN], ["--json.pdf", BENIGN]])
def test_a_file_named_like_an_option_never_gives_exit_zero(argv, capsys):
    """`-h.pdf` in a wildcard used to print the help and exit 0: "every file passed"."""
    with pytest.raises(SystemExit) as e:
        main(argv)
    assert e.value.code == 3


def test_after_two_dashes_every_name_is_a_file(tmp_path, monkeypatch, capsys):
    shutil.copy(POISONED, tmp_path / "-v.pdf")
    monkeypatch.chdir(tmp_path)
    assert main(["--", "-v.pdf"]) == 2
    assert "[BLOCK ] -v.pdf" in capsys.readouterr().out


def test_help_alone_exits_zero(capsys):
    assert main(["--help"]) == 0
    assert "usage:" in capsys.readouterr().out
