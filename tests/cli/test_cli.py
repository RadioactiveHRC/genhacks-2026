"""CLI: python -m twoface (verdicts, exit codes, JSON, errors)."""

import json
import os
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
    main(["--json", str(SAMPLES / "poisoned-paystub.pdf")])
    data = json.loads(capsys.readouterr().out)
    assert data["schema_version"] == "1.0"
    assert data["verdict"] in {"REVIEW", "BLOCK"}


def test_several_files_exit_with_worst_verdict(capsys):
    code = main(["--json", str(SAMPLES / "benign-invoice.pdf"), str(SAMPLES / "poisoned-invoice.pdf")])
    assert code == 2
    assert len(json.loads(capsys.readouterr().out)) == 2


def test_not_a_pdf_is_an_error(tmp_path, capsys):
    bad = tmp_path / "notes.pdf"
    bad.write_text("hello")
    assert main([str(bad)]) == 3
    assert "ERROR" in capsys.readouterr().err


def test_layers_flag_sets_env(monkeypatch, capsys):
    monkeypatch.delenv("TWOFACE_LAYERS", raising=False)
    main(["--layers", "1", "--json", str(SAMPLES / "benign-invoice.pdf")])
    assert json.loads(capsys.readouterr().out)["layers_used"] == ["layer1"]
    assert os.environ["TWOFACE_LAYERS"] == "1"
