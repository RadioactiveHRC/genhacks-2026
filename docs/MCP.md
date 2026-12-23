# TwoFace MCP server

Gives any MCP client (Claude Desktop, Claude Code, ...) a tool that checks a financial PDF
before an agent acts on it.

Tool: `verify_financial_pdf(path=None, pdf_base64=None) -> dict` (the `Report`, see `twoface/schema.py`).
Call it before paying an invoice or approving a loan from a PDF. Act only on `verdict == "PASS"`;
otherwise use `safe_values` or ask a person. `safe_values` holds each value the page confirmed:
the value itself where text and page agree, and OCR's reading of the page where they disagree
(a reading, so a person should still look at a blocked document). A field
that is missing from it was not confirmed (hidden, OCR couldn't read it or wasn't sure of its
reading, the document had used up its OCR before that field's turn, or its page could not be read
completely, which the summary then says): ask a person for it.
On such a field `human_sees`, when it is not null, is only OCR's unconfirmed reading. It can be
far from what is printed, so don't act on it. With OCR switched off (`TWOFACE_LAYERS=1`) nothing is
compared with the page: `safe_values` is empty and no field has a `human_sees`.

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
        "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
      }
    }
  }
}
```
Use the Python you installed `requirements.txt` into (here, a venv in the repo). `PYTHONPATH` lets `-m mcp_server.server` find the code whichever folder the app starts the server in. An app started from the Dock doesn't get your shell's `PATH`, so `PATH` must include the folder that holds `tesseract` (`which tesseract`; Homebrew uses `/opt/homebrew/bin` on Apple-silicon Macs). Without it the server does not start: it stops and says that the `tesseract` program cannot be run (see the end of this page). That is on purpose: started anyway, every call would return an error. No `TMPDIR` is needed. A client built on the official MCP SDK passes only `HOME`, `LOGNAME`, `PATH`, `SHELL`, `TERM` and `USER` on, so Python puts Tesseract's temp image under `/tmp`, and on a Mac Tesseract's image library looks for `/tmp` files in a different folder. TwoFace sees that and uses `/private/tmp`, the same folder under a name the library leaves alone (`tests/engine/test_macos.py`).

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
thread-safe, and two documents at once do not fit in 512 MB). A turn includes Layer 3's call to
the vision provider, if one is set: up to 20 s for each call, and the next document waits. A
provider that lets one call time out is not asked again for that document.

A wrong setting stops the server when it starts: a `TWOFACE_LAYERS` or `TWOFACE_VISION_PROVIDER`
it does not understand, or OCR switched on with no `tesseract` program on `PATH`. The reason is
on stderr, which an MCP client shows in its server log. Started anyway, every call would fail
one by one.
