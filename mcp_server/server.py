"""MCP server exposing TwoFace as a tool.  Run: python -m mcp_server.server (stdio)."""

from __future__ import annotations

import base64
import binascii
import sys
from typing import Optional

from mcp.server.mcpserver import MCPServer

from twoface.engine import layers_in_use, verify_pdf
from twoface.errors import SettingError, TwoFaceError

mcp = MCPServer("twoface")


@mcp.tool()
def verify_financial_pdf(path: Optional[str] = None, pdf_base64: Optional[str] = None) -> dict:
    """Check a financial PDF (invoice, pay stub, bank statement) BEFORE acting on it.

    Call this before paying an invoice or approving a loan from a PDF. It finds
    PDFs where the numbers in the text layer (what an AI agent reads) differ
    from the numbers rendered on the page (what a human approves). Give a file
    `path` or the file as `pdf_base64`. Returns the report: verdict
    (PASS / REVIEW / BLOCK), per-field agent_reads vs human_sees, and
    safe_values. Only act on the PDF when the verdict is PASS; otherwise use
    safe_values or ask a human. A field missing from safe_values was not
    confirmed on the page (hidden, unreadable, read without confidence, not
    compared, or on a page that was not read completely), so ask a human for it, and do not use its human_sees instead.
    """
    if bool(path) == bool(pdf_base64):
        return {"error": "Provide exactly one of path or pdf_base64."}
    try:
        source = path if path else base64.b64decode(pdf_base64 or "", validate=False)
        return verify_pdf(source).model_dump(mode="json")
    except SettingError as e:
        # Not the file's fault. Say so, or an agent reads "error" as "this PDF is bad".
        return {"error": f"TwoFace is not set up correctly, so nothing was checked: {e}"}
    except (TwoFaceError, binascii.Error, ValueError) as e:
        return {"error": f"{type(e).__name__}: {e}"}


def main() -> None:
    # The same rule as the web API and the command line: a layer or vision setting we do
    # not understand, or OCR switched on with no Tesseract to run, stops the start with the
    # reason. Started anyway, every call would fail one by one. stdout belongs to the
    # protocol, so the reason goes to stderr, where an MCP client's log shows it.
    try:
        layers_in_use()
    except SettingError as e:
        sys.exit(f"twoface MCP server not started: {e}")
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
