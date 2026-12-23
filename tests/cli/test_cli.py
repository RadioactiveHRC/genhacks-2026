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


def run_cli(*args: str, **more_env: str) -> subprocess.CompletedProcess:
    """The real thing: a new `python -m twoface` process, with the layers left at their default
    (no TWOFACE_LAYERS). --no-vision keeps a developer's API key from being used."""
    env = {k: v for k, v in os.environ.items() if k != "TWOFACE_LAYERS"} | more_env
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


@pytest.mark.parametrize("options", [[], ["-v"]])
def test_ocr_switched_off_is_not_printed_as_pass(options, monkeypatch, capsys):
    monkeypatch.setenv("TWOFACE_LAYERS", "1")
    assert main([*options, str(SAMPLES / "poisoned-paystub.pdf")]) == 1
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


def test_with_ocr_off_no_line_speaks_for_the_page(monkeypatch, capsys):
    """Layer 1 alone calls the invisible total HIDDEN and every other number a MATCH. "Nothing
    visible" and "the page is read as" are claims about a page that nobody looked at."""
    monkeypatch.setenv("TWOFACE_LAYERS", "1")
    assert main(["-v", POISONED]) == 2
    out = capsys.readouterr().out
    assert "BLOCK (Layer 1 only)" in out and out.count("not compared with the page (OCR is off)") == len(out.splitlines()) - 1
    assert "not visible" not in out and "is read as" not in out and "human sees" not in out


def test_an_unsure_reading_is_not_printed_as_what_a_human_sees(monkeypatch, capsys):
    """A REVIEW field can carry what OCR read without confidence. That is evidence for a person,
    and it can be far from what is printed."""
    import pytesseract

    def unsure(img, **kwargs):
        return {"text": ["$77.77"], "conf": ["2"]}

    monkeypatch.setattr(pytesseract, "image_to_data", unsure)
    assert main([BENIGN]) == 1
    out = capsys.readouterr().out
    assert "unsure OCR reading '$77.77'" in out and "is read as" not in out and "human sees" not in out


def test_an_unread_field_is_not_called_invisible(capsys, monkeypatch):
    """A field OCR could not read is REVIEW, not "nothing visible": only HIDDEN says that."""
    from twoface import layer2_numeric_ocr

    def crashed(*args, **kwargs):
        raise RuntimeError("tesseract crashed")

    monkeypatch.setattr(layer2_numeric_ocr, "_tesseract", crashed)
    assert main([str(SAMPLES / "benign-invoice.pdf")]) == 1
    out = capsys.readouterr().out
    assert "the page could not be read here" in out and "not visible" not in out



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
    # "is read as", not "human sees": behind microscopic text OCR can return a piece of the number.
    assert "    MISMATCH total_due: agent reads '$42,000.00', the page is read as '$4,200.00' [invisible_text]" in lines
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
                                  ["-v.pdf", BENIGN], ["--json.pdf", BENIGN], ["--help", "--json", BENIGN]])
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
    out = " ".join(capsys.readouterr().out.split())
    assert "usage:" in out
    # The exit code is what a pipeline reads, so the help must say what each one means.
    assert "0 all PASS, 1 a REVIEW, 2 a BLOCK, 3 a file could not be checked" in out


# --- settings: the same for every file, so they are checked once, before any file


def test_a_mistyped_layers_setting_is_said_once_and_is_exit_three(monkeypatch, capsys):
    monkeypatch.setenv("TWOFACE_LAYERS", "12")
    assert main([BENIGN, POISONED]) == 3  # nothing was checked: not 0, and not the 2 a BLOCK would give
    captured = capsys.readouterr()
    assert captured.out == ""
    assert len(captured.err.splitlines()) == 1 and "TWOFACE_LAYERS='12'" in captured.err
    assert "unexpected" not in captured.err


def test_json_stays_json_when_a_setting_is_wrong(monkeypatch, capsys):
    monkeypatch.setenv("TWOFACE_LAYERS", "abc")
    assert main(["--json", BENIGN, POISONED]) == 3
    data = json.loads(capsys.readouterr().out)
    assert [(d["filename"], d["verdict"]) for d in data] == [(BENIGN, None), (POISONED, None)]
    assert all("TWOFACE_LAYERS" in d["error"] for d in data)
    assert main(["--json", BENIGN]) == 3
    assert json.loads(capsys.readouterr().out)["verdict"] is None  # one file: one object, as always


def test_ocr_with_no_tesseract_is_exit_three_not_a_review(monkeypatch, capsys):
    import pytesseract

    from twoface import layer2_numeric_ocr

    def missing():
        raise pytesseract.TesseractNotFoundError()

    monkeypatch.setattr(layer2_numeric_ocr, "_tesseract_answers", False)
    monkeypatch.setattr(pytesseract, "get_tesseract_version", missing)
    assert main([BENIGN]) == 3
    captured = capsys.readouterr()
    assert captured.out == "" and "tesseract program cannot be run" in captured.err


# --- the OCR limit: numbers nobody looked at are not "unreadable"


def amounts_pdf(folder: Path, rows: int) -> Path:
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    for i in range(rows):
        page.insert_text((72, 80 + i * 24), f"Line {i + 1}", fontsize=11)
        page.insert_text((300, 80 + i * 24), f"${1001 + i:,}.00", fontsize=11)
    pdf = folder / f"{rows}-amounts.pdf"
    pdf.write_bytes(doc.tobytes())
    return pdf


def test_numbers_past_the_ocr_limit_are_counted_not_called_unreadable(tmp_path, monkeypatch, capsys):
    from twoface import layer2_numeric_ocr

    pdf = amounts_pdf(tmp_path, 6)
    monkeypatch.setattr(layer2_numeric_ocr, "MAX_OCR_RUNS", 2)

    assert main([str(pdf)]) == 1  # REVIEW: a document is never PASS because it costs too much to check
    out = capsys.readouterr().out
    assert "4 more numbers were not compared with the page" in out
    assert "could not be read" not in out and "not visible" not in out
    assert len(out.splitlines()) == 2  # the verdict line and the count: not one line per number

    assert main(["-v", str(pdf)]) == 1
    out = capsys.readouterr().out
    # The verdict line says how many; then each of the four has its own line.
    assert out.count(", not compared with the page") == 4 and "more numbers" not in out

    assert main([str(amounts_pdf(tmp_path, 3))]) == 1  # one number past the limit: the singular
    assert "    REVIEW   1 more number was not compared with the page" in capsys.readouterr().out


def test_a_skipped_number_that_layer_1_flagged_keeps_its_own_line(tmp_path, monkeypatch, capsys):
    """One line for hundreds of skipped numbers is right. Folding in the one Layer 1 flagged
    would hide the first thing a person should look at."""
    from tests.engine import pdfs
    from twoface import layer2_numeric_ocr

    pdf = tmp_path / "invisible-total.pdf"
    pdf.write_bytes(pdfs.build(pdfs.invisible))
    monkeypatch.setattr(layer2_numeric_ocr, "MAX_OCR_RUNS", 0)

    assert main([str(pdf)]) == 1
    out = capsys.readouterr().out
    assert "total_due: agent reads '$42,000.00', not compared with the page [invisible_text]" in out
    assert "4 more numbers were not compared with the page" in out and len(out.splitlines()) == 3


# --- no way out of the program may say less than what happened


def test_every_file_is_checked_however_many_there_are(capsys):
    assert main([BENIGN, BENIGN, POISONED]) == 2
    assert [line[:8] for line in capsys.readouterr().out.splitlines() if line.startswith("[")] == ["[PASS  ]"] * 2 + ["[BLOCK ]"]


def _with_first_field(monkeypatch, status: str):
    """The benign invoice's real report, with its first field given another status and no reading."""
    real = engine.verify_pdf

    def changed(source, **kwargs):
        report = real(source, **kwargs)
        field = report.fields[0]
        field.status, field.human_sees = type(field.status)(status), None
        return report

    monkeypatch.setattr(engine, "verify_pdf", changed)


def test_a_pass_still_lists_a_field_that_could_not_be_confirmed(monkeypatch, capsys):
    """The engine lets a minor unconfirmed field through as PASS. The person must still see it."""
    _with_first_field(monkeypatch, "REVIEW")
    assert main([BENIGN]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith("[PASS  ]") and lines[1].startswith("    REVIEW   ")


def test_a_hidden_value_is_not_said_to_leave_the_page_empty(monkeypatch, capsys):
    """Text placed off the page is HIDDEN, and the page can still print the true value elsewhere."""
    _with_first_field(monkeypatch, "HIDDEN")
    main([BENIGN])
    out = capsys.readouterr().out
    assert "this value is not visible on the page" in out and "nothing is visible" not in out


def test_a_file_name_with_a_line_break_cannot_print_a_line_of_its_own(tmp_path, capsys):
    planted = tmp_path / "x\n[PASS  ] invoice.pdf"
    shutil.copy(POISONED, planted)
    assert main([str(planted)]) == 2
    out = capsys.readouterr().out
    assert not any(line.startswith("[PASS") for line in out.splitlines()) and "x\\n[PASS  ] invoice.pdf" in out


def test_a_name_the_terminal_cannot_show_does_not_stop_the_run(tmp_path):
    """It used to end in UnicodeEncodeError: exit code 1 (REVIEW) for a poisoned file, and the
    files after it were never checked."""
    odd = tmp_path / "\u91d1.pdf"
    shutil.copy(POISONED, odd)
    done = run_cli(str(odd), BENIGN, PYTHONIOENCODING="latin-1")
    out = done.stdout.decode("latin-1")
    assert done.returncode == 2, done.stderr
    assert "\\u91d1.pdf" in out and f"[PASS  ] {BENIGN}" in out


def test_a_crash_while_showing_a_verdict_does_not_change_it(monkeypatch, capsys):
    import twoface.__main__ as cli

    def crash(*args, **kwargs):
        raise RuntimeError("could not format")

    monkeypatch.setattr(cli, "_fmt", crash)
    assert main([POISONED, BENIGN]) == 2  # the BLOCK was counted before anything was printed
    assert main([BENIGN]) == 3
    assert "unexpected RuntimeError: could not format" in capsys.readouterr().err


def test_an_error_nobody_expected_is_exit_three_not_pythons_one(monkeypatch, capsys):
    import twoface.__main__ as cli

    def crash():
        raise RuntimeError("before any file")

    monkeypatch.setattr(cli, "main", crash)
    assert cli.run() == 3
    assert "unexpected RuntimeError: before any file" in capsys.readouterr().err


def test_a_reader_that_has_gone_away_does_not_change_the_exit_code():
    """`python -m twoface ... | head -1`: Python ended with 120 or 1 (REVIEW) for a poisoned file."""
    env = {k: v for k, v in os.environ.items() if k != "TWOFACE_LAYERS"}
    with subprocess.Popen([sys.executable, "-m", "twoface", "--no-vision", POISONED, BENIGN], cwd=ROOT, env=env,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as p:
        p.stdout.close()
        err = p.stderr.read().decode()
        assert p.wait(timeout=120) == 2, err
    assert "BrokenPipeError" not in err


def test_with_no_stderr_json_is_still_only_json(tmp_path, monkeypatch, capsys):
    """print(file=None) writes to stdout, where the error line would break the JSON."""
    bad = tmp_path / "notes.pdf"
    bad.write_text("hello")
    monkeypatch.setattr(sys, "stderr", None)
    assert main(["--json", str(bad), POISONED]) == 2
    assert [entry["verdict"] for entry in json.loads(capsys.readouterr().out)] == [None, "BLOCK"]


def test_with_stderr_closed_the_file_is_still_checked():
    """`2>&-`: MuPDF's messages had nowhere to go, and the run ended with exit code 1."""
    env = {k: v for k, v in os.environ.items() if k != "TWOFACE_LAYERS"}
    done = subprocess.run(["sh", "-c", 'exec "$0" -m twoface --no-vision --json "$1" 2>&-', sys.executable, POISONED],
                          cwd=ROOT, env=env, stdout=subprocess.PIPE, timeout=120)
    assert done.returncode == 2 and json.loads(done.stdout)["verdict"] == "BLOCK"
