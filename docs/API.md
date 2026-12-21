# API and module contracts

This file and `twoface/schema.py` are the agreement between Agent A (engine) and Agent B (product). Change them only if both of you agree.

## Python
| Function | Owner | Notes |
|---|---|---|
| `twoface.verify_pdf(source, *, filename=None, use_vision=None, max_pages=5, max_bytes=5MB) -> Report` | A | `source` = path or bytes. Raises `PDFTooLarge`, `TooManyPages`, `NotAPDF`. |
| `twoface.wrapper.guard(...)`, `twoface.wrapper.safe_text(report)` | A | A decorator that blocks agent actions unless the verdict is PASS. `safe_text` gives one "Label: value" line per field from `safe_values`; a field with no visible value keeps its line and says so. |
| `attacks.scenarios.SCENARIOS`, `attacks.scenarios.scenario_pdf(id) -> bytes` | A | Ids: `poisoned-invoice`, `poisoned-paystub`, `benign-invoice`. |
| `agents.extract.extract_text(pdf_bytes, extractor="pypdf") -> list[str]` | B | One string per page. `"pypdf"` is LangChain's default loader; `"pymupdf"` is also supported. |
| `agents.ap_agent.decide(text) -> Decision` / `agents.underwriter.decide(text) -> Decision` | B | Deterministic rules by default. An optional LLM mode is turned on by env vars. |
| `agents.agent_for(doc_type_or_agent_id) -> DecideFn` | B | `invoice` → AP agent, `paystub` / `bank_statement` → underwriter. |
| `agents.guarded.run(pdf_bytes, agent_id, guard: bool) -> AgentRun` | B | With guard on: verify first, and return `BLOCKED` unless the verdict is PASS. |

## HTTP (FastAPI, `twoface/api.py`)
All routes are under `/api`. The built web app is served at `/`.

| Method & path | Returns |
|---|---|
| `GET /api/health` | `{"ok": true, "version": "0.1.0", "mock": false}` |
| `GET /api/scenarios` | `SCENARIOS` list |
| `GET /api/scenarios/{id}/pdf` | `application/pdf` (so judges can download the file and try it in other tools) |
| `POST /api/scenarios/{id}/verify` | `VerifyResponse` |
| `POST /api/verify` (multipart `file`) | `VerifyResponse`. **413** if over 5 MB; **422** if more than 5 pages or not a PDF |
| `POST /api/scenarios/{id}/agent?guard=true\|false` | `AgentRunResponse` |
| `POST /api/agent?agent=accounts_payable\|underwriter&guard=...` (multipart `file`) | `AgentRunResponse` |
| `GET /api/benchmark` | contents of `eval/results/summary.json`, or 404 if it doesn't exist yet |

```jsonc
// VerifyResponse
{
  "report": { /* Report, see twoface/schema.py */ },
  "pages": [{ "index": 0, "width": 612, "height": 792, "dpi": 110,
              "image": "data:image/png;base64,..." }],   // rendered with PyMuPDF, the same engine the detector uses
  "agent_text": ["page 0 text exactly as the AI agent reads it"],
  "extractor": "pypdf"
}

// AgentRunResponse
{
  "agent": "accounts_payable",           // or "underwriter"
  "guard": true,
  "action": "BLOCKED",                   // PAY | HOLD | APPROVE | DENY | BLOCKED
  "headline": "Blocked before payment: 2 fields disagree",
  "amount": "$42,000.00", "account": "990077441234",
  "verdict": "BLOCK",                    // null when guard=false
  "safe_values": { "total_due": "$4,200.00" },   // null when guard=false. When blocked: what the page shows for each
                                                 // disputed field, in words if no value is visible ("nothing visible on the page")
  "explanation": "One or two plain-English sentences.",
  "llm": false                           // true if an LLM made the decision
}
```

## Mock mode
`TWOFACE_MOCK=1`, or `verify_pdf` / `scenario_pdf` raising `NotImplementedError`, makes the API serve `fixtures/reports/<scenario>.json` with a placeholder page image. This lets the UI be built before the engine is finished.
