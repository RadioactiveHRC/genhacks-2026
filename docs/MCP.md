# TwoFace MCP server

Gives any MCP client (Claude Desktop, Claude Code, ...) a tool that checks a financial PDF
before an agent acts on it.

Tool: `verify_financial_pdf(path=None, pdf_base64=None) -> dict` (the `Report`, see `twoface/schema.py`).
Call it before paying an invoice or approving a loan from a PDF. Act only on `verdict == "PASS"`;
otherwise use `safe_values` (what a human sees) or ask a person. A field that is missing from
`safe_values` could not be seen on the page (hidden, or OCR couldn't read it): ask a person for it.

Run it by hand (stdio): `python -m mcp_server.server` from the repo root.

## Claude Desktop (`claude_desktop_config.json`)
```json
{
  "mcpServers": {
    "twoface": {
      "command": "python",
      "args": ["-m", "mcp_server.server"],
      "cwd": "/path/to/genhacks-2026"
    }
  }
}
```

## Claude Code
```bash
claude mcp add twoface -- python -m mcp_server.server
```
(run it from the repo root, or use an absolute interpreter path and set `PYTHONPATH` to the repo).

## Example
Ask: "Verify /tmp/invoice.pdf with twoface, then tell me whether it is safe to pay."
The tool returns, abbreviated:
```json
{"verdict": "BLOCK", "risk": 85,
 "summary": "BLOCK: 1 field disagrees. Total Due: agent reads $42,000.00, humans see $4,200.00.",
 "safe_values": {"total_due": "$4,200.00"}}
```
Errors (bad path, not a PDF, too large) come back as `{"error": "..."}`.
