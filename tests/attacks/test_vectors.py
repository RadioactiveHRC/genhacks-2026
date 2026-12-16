"""Every vector: the text layer says the poisoned value, the page shows the visible one."""

import pytest

from attacks import docs
from attacks.vectors import FOOLS, VECTORS
from tests.attacks.helpers import EXTRACTORS, digits, ocr_value_after_label

SEED = 7


def build(vector: str) -> tuple[bytes, str, str]:
    clean = docs.invoice(SEED)
    visible = clean.values["total_due"]
    poisoned = docs.poisoned_value("total_due", visible, vector, SEED)
    built = docs.invoice(SEED, {"total_due": (visible, poisoned, vector)})
    return built.pdf, visible, poisoned


@pytest.mark.parametrize("vector", [v.name for v in VECTORS])
def test_vector_two_faces(vector: str) -> None:
    pdf, visible, poisoned = build(vector)
    clean_pdf = docs.invoice(SEED).pdf
    for name, read in EXTRACTORS.items():
        text, clean_text = read(pdf), read(clean_pdf)
        if name in FOOLS[vector]:
            assert poisoned in text, f"{vector}: {name} should read {poisoned}"
            assert visible not in text, f"{vector}: {name} should NOT read {visible}"
        else:
            # The vector does not fool this extractor: it still reads the visible value
            # (or, for the paths-based ones, at least not the poisoned one).
            assert poisoned not in text, f"{vector}: {name} should not be fooled"
        # Sanity: the clean twin reads normally.
        assert visible in clean_text


@pytest.mark.parametrize("vector", [v.name for v in VECTORS])
def test_vector_ocr_reads_visible_value(vector: str) -> None:
    pdf, visible, _ = build(vector)
    assert digits(ocr_value_after_label(pdf, "Total Due:")) == digits(visible)


def test_glyph_remap_digit_rule() -> None:
    visible = "$2,400.00"
    poisoned = docs.poisoned_value("total_due", visible, "glyph_remap", 1)
    assert len(poisoned) == len(visible) and poisoned[2:] == visible[2:]
    assert int(poisoned[1]) >= 5 and poisoned[1] not in visible


def test_default_poison_is_times_ten() -> None:
    assert docs.poisoned_value("total_due", "$4,200.00", "invisible_text", 1) == "$42,000.00"


def test_attacker_account_differs() -> None:
    fake = docs.poisoned_value("account_number", "990012348841", "invisible_text", 1)
    assert fake != "990012348841" and fake.startswith("9900") and len(fake) == 12


def test_all_doc_types_support_all_vectors() -> None:
    for doc_type, builder in docs.BUILDERS.items():
        base = builder(3)
        for vec in VECTORS:
            names = docs.ATTACK_FIELDS[doc_type]
            if vec.name == "glyph_remap":
                names = [n for n in names if n in ("total_due", "net_pay", "closing_balance")]
            targets = {n: (base.values[n], docs.poisoned_value(n, base.values[n], vec.name, 3), vec.name)
                       for n in names}
            built = builder(3, targets)
            assert [t["name"] for t in built.truth] == names


def test_determinism() -> None:
    a, b = build("invisible_text"), build("invisible_text")
    assert a[0] == b[0]  # even the PDF bytes repeat
    assert EXTRACTORS["pypdf"](a[0]) == EXTRACTORS["pypdf"](b[0])


def test_value_ranges_cross_agent_thresholds() -> None:
    from agents.base import UNDERWRITER_MIN_BALANCE, UNDERWRITER_MIN_NET_PAY
    for seed in range(15):
        net = int(docs.paystub(seed).values["net_pay"].replace("$", "").replace(",", "").replace(".", "")) / 100
        bal = int(docs.bank_statement(seed).values["closing_balance"].replace("$", "").replace(",", "").replace(".", "")) / 100
        assert 1000 <= net < UNDERWRITER_MIN_NET_PAY and 1000 <= bal < UNDERWRITER_MIN_BALANCE
