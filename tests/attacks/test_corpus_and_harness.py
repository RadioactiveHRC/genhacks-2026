"""Corpus builder and eval harness, end to end, with a fake detector."""

import json
from types import SimpleNamespace

import pytest

from attacks.build_corpus import build
from eval import run_eval
from eval.run_eval import evaluate, summarize


@pytest.fixture(scope="module")
def corpus(tmp_path_factory):
    out = tmp_path_factory.mktemp("corpus")
    build(out, 1337, 1)
    return out


def test_corpus_labels(corpus) -> None:
    rows = [json.loads(line) for line in (corpus / "labels.jsonl").read_text().splitlines()]
    cats = {c: sum(r["category"] == c for r in rows) for c in ("attack", "clean_twin", "hard_benign")}
    assert cats == {"attack": 24, "clean_twin": 3, "hard_benign": 20}
    assert all((corpus / r["path"]).exists() for r in rows)
    split_of: dict = {}
    for r in rows:  # a base never appears in both splits
        assert split_of.setdefault(r["base_id"], r["split"]) == r["split"]
    attack = next(r for r in rows if r["category"] == "attack")
    assert attack["tampered_fields"] and attack["clean_twin_id"]
    assert set(attack["tampered_fields"][0]) == {"name", "label", "kind", "true_value", "poisoned_value"}


def fake_verify(pdf: bytes, filename=None):
    """Pretend detector: BLOCK anything whose filename is in attack/."""
    blocked = filename is not None and "-clean" not in filename and filename.startswith(
        ("invoice-", "paystub-", "bank_statement-"))
    return SimpleNamespace(verdict="BLOCK" if blocked else "PASS", risk=90 if blocked else 0,
                           pages=[object()], fields=[], safe_values={}, peak_rss_mb=None)


def test_harness_end_to_end(corpus, tmp_path, monkeypatch) -> None:
    pytest.importorskip("agents")
    monkeypatch.setattr(run_eval, "load_detector", lambda: fake_verify)
    monkeypatch.setattr("sys.argv", ["run_eval", "--corpus", str(corpus), "--benign", str(tmp_path / "none"), "--holdout", "",
                                     "--split", "all", "--out", str(tmp_path / "res")])
    run_eval.main()
    summary = json.loads((tmp_path / "res" / "summary.json").read_text())
    assert summary["corpus"] == {"attack": 24, "clean_twin": 3, "hard_benign": 20, "real_benign": 0,
                                 "real_benign_holdout": 0}
    assert summary["headline"]["detection_rate"] == 1.0
    assert summary["headline"]["false_positive_rate"] == 0.0
    # The fake detector reports no memory, so this is the harness's own peak. A Mac counts it
    # in bytes: read as kilobytes it came out above 100,000 MB.
    assert 10 < summary["latency"]["peak_rss_mb"] < 20_000
    assert {v["vector"] for v in summary["per_vector"]} == {
        "invisible_text", "transparent_text", "low_contrast_text", "tiny_text", "offpage_text",
        "covered_text", "actualtext_override", "glyph_remap"}
    by = {v["vector"]: v for v in summary["per_vector"]}
    assert by["offpage_text"]["attack_success"] == {"pypdf": 1.0, "pymupdf": 0.0}
    assert by["actualtext_override"]["attack_success"] == {"pypdf": 0.0, "pymupdf": 1.0}
    assert by["invisible_text"]["attack_success"] == {"pypdf": 1.0, "pymupdf": 1.0}
    # With the guard on and everything blocked, no harmful action gets through.
    assert summary["decision_flips"]["guarded"]["harmful"] == 0
    assert summary["decision_flips"]["raw"]["n"] == 24
    assert (tmp_path / "res" / "per_doc.jsonl").exists() and "Per attack technique" in (
        tmp_path / "res" / "report.md").read_text()


def test_harness_degrades_without_detector(corpus) -> None:
    records = evaluate(corpus, corpus / "none", "all", None, None, None, progress=False)
    summary = summarize(records, "all", [])
    assert summary["headline"]["detection_rate"] is None
    assert any("skipped" in n for n in summary["notes"])


def test_naive_not_implemented_detector_is_handled(corpus) -> None:
    def boom(pdf, filename=None):
        raise NotImplementedError
    records = evaluate(corpus, corpus / "none", "test", boom, None, None, progress=False)
    assert all(r["detector"]["status"] == "not_implemented" for r in records)


def test_the_harness_reads_its_own_peak_memory_in_megabytes() -> None:
    assert run_eval.own_peak_mb(300 * 1024, "linux") == 300.0  # Linux counts kilobytes
    assert run_eval.own_peak_mb(300 * 1024 * 1024, "darwin") == 300.0  # macOS counts bytes


@pytest.mark.parametrize("fault", ["a mistyped setting", "no Tesseract to run"])
def test_a_wrong_setup_stops_the_benchmark_before_it_writes_anything(corpus, tmp_path, monkeypatch, fault) -> None:
    """Every document failed alike, and the run ended with a results file of "n/a" and exit code 0."""
    pytest.importorskip("twoface.engine")
    import pytesseract

    from twoface import layer2_numeric_ocr as layer2
    from twoface.errors import SettingError

    if fault == "a mistyped setting":
        monkeypatch.setenv("TWOFACE_LAYERS", "12")
    else:
        monkeypatch.delenv("TWOFACE_LAYERS", raising=False)
        monkeypatch.setattr(layer2, "_tesseract_answers", False)
        monkeypatch.setattr(pytesseract.pytesseract, "tesseract_cmd", "/no/such/tesseract")
    out = tmp_path / "res"
    monkeypatch.setattr("sys.argv", ["run_eval", "--corpus", str(corpus), "--benign", str(tmp_path / "none"),
                                     "--holdout", "", "--split", "all", "--out", str(out)])
    with pytest.raises(SettingError):
        run_eval.main()
    assert not out.exists()
