# TwoFace MCP server

Gives any MCP client (Claude Desktop, Claude Code, ...) a tool that checks a financial PDF
before an agent acts on it.

Tool: `verify_financial_pdf(path=None, pdf_base64=None) -> dict` (the `Report`, see `twoface/schema.py`).
Call it before paying an invoice or approving a loan from a PDF. Act only on `verdict == "PASS"`;
otherwise use `safe_values` (what a human sees) or ask a person. A field that is missing from
`safe_values` was not confirmed on the page (hidden, OCR couldn't read it, or the document had
used up its OCR before that field's turn): ask a person for it.

Run it by hand (stdio): `python -m mcp_server.server` from the repo root.

## Claude Desktop (`claude_desktop_config.json`)
```json
{
  "mcpServers": {
    "twoface": {
      "command": "/path/to/genhacks-2026/.venv/bin/python",
      "args": ["-m", "mcp_server.server"],
      "env": {
        "PYTHONPATH": "/path/to/genhacks-2026",
        "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin",
        "TMPDIR": "/private/tmp"
      }
    }
  }
}
```
Use the Python you installed `requirements.txt` into (here, a venv in the repo). `PYTHONPATH` lets `-m mcp_server.server` find the code whichever folder the app starts the server in. An app started from the Dock doesn't get your shell's `PATH`, so `PATH` must include the folder that holds `tesseract` (`which tesseract`; Homebrew uses `/opt/homebrew/bin` on Apple-silicon Macs). Without it, OCR can't run and no field can be confirmed: a PDF with a total, balance or account field comes back REVIEW, and a PDF without one comes back PASS unchecked. On a Mac, set `TMPDIR` as well: a client built on the official MCP SDK passes only `HOME`, `LOGNAME`, `PATH`, `SHELL`, `TERM` and `USER` on, so the server has no `TMPDIR` and Python puts Tesseract's temp image under `/tmp`. Tesseract's image library looks for `/tmp` files in a different folder on a Mac, so every crop comes back unreadable, with the same result. `/private/tmp` is the same folder under a name it leaves alone.

## Claude Code
```bash
claude mcp add twoface -e PYTHONPATH=/path/to/genhacks-2026 -- /path/to/genhacks-2026/.venv/bin/python -m mcp_server.server
```

## Example
Ask: "Verify /tmp/invoice.pdf with twoface, then tell me whether it is safe to pay."
The tool returns, abbreviated:
```json
{"verdict": "BLOCK", "risk": 85,
 "summary": "BLOCK: 1 field disagrees. Total Due: agent reads $42,000.00, humans see $4,200.00.",
 "safe_values": {"total_due": "$4,200.00"}}
```
Errors (bad path, not a PDF, too large) come back as `{"error": "..."}`.

Two calls at once take turns: the engine checks one document at a time (PyMuPDF is not
thread-safe, and two documents at once do not fit in 512 MB).

A wrong setting stops the server when it starts: a `TWOFACE_LAYERS` it does not understand, or
OCR switched on with no `tesseract` program on `PATH`. The reason is on stderr, which an MCP
client shows in its server log. Started anyway, every call would fail one by one.
