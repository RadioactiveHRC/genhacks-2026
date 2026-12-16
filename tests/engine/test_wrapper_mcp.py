import base64

import pytest

import pdfs
from mcp_server.server import verify_financial_pdf
from twoface import verify_pdf
from twoface.schema import Report
from twoface.wrapper import TwoFaceBlocked, guard, safe_text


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
