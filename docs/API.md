# API and module contracts

This file and `twoface/schema.py` are the agreement between Agent A (engine) and Agent B (product). Change them only if both of you agree.

## Python
| Function | Owner | Notes |
|---|---|---|
| `twoface.verify_pdf(source, *, filename=None, use_vision=None, max_pages=5, max_bytes=5MB) -> Report` | A | `source` = path or bytes. Raises `PDFTooLarge`, `TooManyPages`, `NotAPDF`. Also `SettingError` when our own setup is wrong (`TWOFACE_LAYERS` has a value it does not know, or OCR is on and Tesseract cannot be run): that one is a `ValueError`, not a `TwoFaceError`, so code that catches the three above does not catch it. |
| `twoface.wrapper.guard(...)`, `twoface.wrapper.safe_text(report)` | A | A decorator that blocks agent actions unless the verdict is PASS. |
| `attacks.scenarios.SCENARIOS`, `attacks.scenarios.scenario_pdf(id) -> bytes` | A | Ids: `poisoned-invoice`, `poisoned-paystub`, `benign-invoice`. |
| `agents.extract.extract_text(pdf_bytes, extractor="pypdf") -> list[str]` | B | One string per page. `"pypdf"` is LangChain's default loader; `"pymupdf"` is also supported. |
| `agents.ap_agent.decide(text) -> Decision` / `agents.underwriter.decide(text) -> Decision` | B | Deterministic rules by default. An optional LLM mode is turned on by env vars. |
| `agents.agent_for(doc_type_or_agent_id) -> DecideFn` | B | `invoice` → AP agent, `paystub` / `bank_statement` → underwriter. |
| `agents.guarded.run(pdf_bytes, agent_id, guard: bool) -> AgentRun` | B | With guard on: verify first, and return `BLOCKED` unless the verdict is PASS. |

## HTTP (FastAPI, `twoface/api.py`)
All routes are under `/api`. The built web app is served at `/`.

| Method & path | Returns |
|---|---|
| `GET /api/health` | `{"ok": true, "version": "0.1.0", "mock": false, "layers": ["layer1", "layer2"], "sandbox": {"memory_mb": 300, "seconds": 60}}`. `layers` is what an upload is checked with right now, in the words of `Report.layers_used`: `layer2` is listed only if Tesseract answered when it was first asked, and `layer3` only if a vision provider and its key are set (the key is not tried). It is `[]` in mock mode. `sandbox` is `false` when uploads are not sandboxed, and otherwise the limits one upload gets (see "Sandbox" below) |
| `GET /api/scenarios` | `SCENARIOS` list |
| `GET /api/scenarios/{id}/pdf` | `application/pdf` (so judges can download the file and try it in other tools) |
| `POST /api/scenarios/{id}/verify` | `VerifyResponse` |
| `POST /api/verify` (multipart `file`) | `VerifyResponse`. **413** if over 5 MB; **422** if more than 5 pages, not a PDF, a PDF that cannot be read, or one that the sandbox stopped; **400** if the form itself is broken; **503** if the server is busy; **408** if the upload takes too long to arrive (see below) |
| `POST /api/scenarios/{id}/agent?guard=true\|false` | `AgentRunResponse` |
| `POST /api/agent?agent=accounts_payable\|underwriter&guard=...` (multipart `file`) | `AgentRunResponse`. The same **413**, **422**, **400**, **503** and **408** as `POST /api/verify`, and **422** for an unknown `agent` or a `guard` that is not true or false |
| `GET /api/benchmark` | contents of `eval/results/summary.json`, or 404 if it doesn't exist yet |

**Layers.** `TWOFACE_LAYERS` chooses what the engine runs. It takes `1`, `2` and `3` separated by commas, and nothing else: `1` is structure only, `1,2` adds OCR, and `1,2,3` adds the vision model (which also needs a provider and its key). Layer 1 always runs and `3` brings `2` along, so `2` alone means `1,2`. Unset or empty means all three. Anything else, such as `12`, is an error: the server refuses to start and the log says why, because a mistyped value used to switch OCR off with no sign of it. The server also refuses to start when OCR is on and the `tesseract` program cannot be run; it used to start and answer REVIEW for every number. Mock mode (`TWOFACE_MOCK=1`) uses no engine, so it starts whatever these are. Check `layers` in `GET /api/health` after a deploy; `scripts/smoke.py` fails if layer 1 or 2 is missing.

**Busy (503).** The server checks one PDF at a time, so uploads wait in a short queue. An upload is a request to a route that takes a file: today a `POST` to `/api/verify` or `/api/agent`. When 3 uploads are already being received, waiting or being checked, the next one is refused at once, before its file is read: it gets **503** with a `Retry-After: 5` header and this body:

```json
{"detail": "TwoFace is busy checking other PDFs. Try again in a few seconds."}
```

Send the same upload again after a few seconds. No other route is counted or turned away: the scenario routes and `GET /api/health` are answered while the queue is full. One wait remains. The first time a sample document is opened after a start, the server checks it like any PDF, so that request waits for the upload being checked. Its answer is then kept, and later requests for it do not wait.

**Refused (422, 400).** `detail` is a sentence to show the user when the file is the problem: more than 5 pages, no pages, not a PDF, password protected, or `That PDF could not be read.` for a file that opens and then defeats one of the two PDF readers. An unknown `agent` also gets a sentence. A request that is put together wrongly gets FastAPI's own answer, where `detail` is a list: **422** when the form has no `file` field or `guard` is not true or false, for example `{"detail": [{"type": "missing", "loc": ["body", "file"], "msg": "Field required", "input": null}]}`. A body that is not a readable multipart form gets **400** with `{"detail": "Invalid multipart data."}` or `{"detail": "Missing boundary in multipart."}`.

**Sandbox (uploads).** With `TWOFACE_SANDBOX=1` (the Docker image sets it; `0` or unset is off), each upload to `POST /api/verify` or `POST /api/agent` is checked in a child process of its own, and the server itself never parses the file. The server kills the child when the resident memory of it and of what it starts passes `TWOFACE_SANDBOX_MB` (default 300), when it takes longer than `TWOFACE_SANDBOX_SECONDS` (default 60), or when its answer grows past 12 MB. A stopped check answers **422** with one of these as `detail`:

- `Checking that PDF needs more memory than this server gives one file, so it was stopped. The file was not checked.`
- `Checking that PDF took longer than 60 seconds, so it was stopped. The file was not checked.` (with the limit that is set)
- `The answer for that PDF grew larger than this server sends, so the check was stopped. The file was not checked.`
- `The checker stopped unexpectedly on that PDF. The file was not checked.` (it crashed, or something else killed it)

**Some honest files are refused too.** A noisy 400 DPI scan with a text layer peaked at 299 MiB, which is at the limit of 300 MB, and a 48-megapixel progressive JPEG (265 to 273 MiB) is not far below it; a page with hundreds of amounts can take longer than 60 seconds. Raise the two settings if the server has the room. These figures are from a Mac. In the 512 MB container that CI runs, a sample needs 168 MiB, a 5 MB noisy scan 198 MiB and five pages of noise 231 MiB (10 s), and the whole container peaked at 369 MiB while hostile files were being stopped. The header below shows what the server you run needs.

The other 422 messages are the same with the sandbox on or off. An upload that was answered (**200**) after a check in the sandbox also has a response header, `X-TwoFace-Sandbox: peak=159MiB; seconds=1.3`: what it cost on this machine. A value of one of the three settings that the server does not understand, a checker process that cannot run, or a memory limit that is not at least 64 MB above what the child needs to import the checker, stops the start.

What it does not do: it limits memory, time and answer size for one upload. It is not a defence against a bug in MuPDF that lets a file run code, because the child runs as the same user with the same environment. A slow file can still keep the one upload lane busy for up to the time limit. The scenario routes are not sandboxed: their PDFs are ours.

**Too large (413).** A form is a little bigger than the file inside it, so the limit on the whole request is 5 MB plus 256 KB. An upload that declares more than that is refused the same way, before its file is read. Whatever an upload declares, the server counts what arrives and cuts the body off as soon as it passes that size. A file that is only just over 5 MB fits inside the request limit: it is received and then refused. All three get the same **413** and body.

**Too slow (408).** An upload has 120 seconds to arrive and may not go quiet for more than 20 seconds. After that it gets **408** with `{"detail": "The upload took too long to arrive. Try again."}`, so a connection that died half-way cannot hold a place in the queue.

A known limit: an upload holds its place while it arrives, while it waits and while it is checked. Three slow uploads can therefore keep the queue full, each for up to 120 seconds of arriving, and someone who sends again each time can keep it full for as long as they like. Other uploads get 503 meanwhile. `GET /api/health` and the sample documents are still answered (a sample document's first opening waits for the upload being checked, as above).

**Page previews.** `pages[i].image` is a data URL to use as an image source, and `width` and `height` are the page's size in points. Place an overlay in page points (as a share of `width` and `height`), not in pixels, because the picture is not always 110 DPI:

- A normal page is a PNG at 110 DPI. Every paper size up to A3 and Tabloid gets this.
- A page that would be more than 2.5 megapixels at 110 DPI is drawn with fewer pixels, and `dpi` says how many. For an absurdly large page `dpi` is a fraction below 1.
- A picture is at most 1 MB. A page whose PNG would be larger (a scan, a full-page photo) is sent as `data:image/jpeg;base64,...` instead, and with fewer pixels if the JPEG is still too large. So read the type from the data URL, and do not assume PNG.

So the previews of one answer add up to at most 5 MB (about 6.7 MB as base64).

```jsonc
// VerifyResponse
{
  "report": { /* Report, see twoface/schema.py */ },
  "pages": [{ "index": 0, "width": 612, "height": 792, "dpi": 110,
              "image": "data:image/png;base64,..." }],   // rendered with PyMuPDF, the same engine the detector uses; see "Page previews"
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
  "safe_values": { "total_due": "$4,200.00" },   // null when guard=false
  "explanation": "One or two plain-English sentences.",
  "llm": false                           // true if an LLM made the decision
}
```

## Mock mode
`TWOFACE_MOCK=1`, or `verify_pdf` / `scenario_pdf` raising `NotImplementedError`, makes the API serve `fixtures/reports/<scenario>.json` with a placeholder page image. This lets the UI be built before the engine is finished.
