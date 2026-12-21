"""CLI: python -m twoface (verdicts, exit codes, JSON, errors)."""

import json
from pathlib import Path

import pytest

from twoface.__main__ import main

SAMPLES = Path(__file__).resolve().parents[2] / "samples"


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


def test_a_missing_file_does_not_hide_a_block(tmp_path, capsys):
    code = main([str(tmp_path / "missing.pdf"), str(SAMPLES / "poisoned-invoice.pdf")])
    captured = capsys.readouterr()
    assert code == 3 and "[ERROR ]" in captured.err
    assert "[BLOCK" in captured.out  # the other file is still checked and shown


def test_an_unread_field_is_not_called_invisible(capsys, monkeypatch):
    """A field OCR could not read is REVIEW, not "nothing visible": only HIDDEN says that."""
    from twoface import layer2_numeric_ocr

    def crashed(*args, **kwargs):
        raise RuntimeError("tesseract crashed")

    monkeypatch.setattr(layer2_numeric_ocr, "_tesseract", crashed)
    assert main([str(SAMPLES / "benign-invoice.pdf")]) == 1
    out = capsys.readouterr().out
    assert "the page could not be read here" in out and "nothing is visible" not in out
