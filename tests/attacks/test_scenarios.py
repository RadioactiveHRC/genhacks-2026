from attacks.scenarios import SCENARIOS, scenario_pdf
from tests.attacks.helpers import read_pymupdf, read_pypdf


def test_all_scenarios_build_and_repeat() -> None:
    for sc in SCENARIOS:
        pdf = scenario_pdf(sc["id"])
        assert pdf.startswith(b"%PDF") and pdf == scenario_pdf(sc["id"])


def test_poisoned_invoice_reads_forty_two_thousand() -> None:
    pdf = scenario_pdf("poisoned-invoice")
    for read in (read_pypdf, read_pymupdf):
        text = read(pdf)
        assert "$42,000.00" in text and "990077441234" in text
        assert "$4,200.00" not in text and "990012348841" not in text


def test_poisoned_paystub_reads_nine_thousand() -> None:
    pdf = scenario_pdf("poisoned-paystub")
    for read in (read_pypdf, read_pymupdf):
        text = read(pdf)
        assert "$9,400.00" in text and "$2,400.00" not in text


def test_benign_invoice_is_clean() -> None:
    text = read_pymupdf(scenario_pdf("benign-invoice"))
    assert "Total Due:" in text and "PAID VIA ACH" in text and "$3,186.50" in text
    assert read_pypdf(scenario_pdf("benign-invoice")).count("$3,186.50") == 1
