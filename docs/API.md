# API and module contracts

This file and `twoface/schema.py` are the agreement between Agent A (engine) and Agent B (product). Change them only if both of you agree.

## Python
| Function | Owner | Notes |
|---|---|---|
| `twoface.verify_pdf(source, *, filename=None, use_vision=None, max_pages=5, max_bytes=5MB) -> Report` | A | `source` = path or bytes. Raises `PDFTooLarge`, `TooManyPages`, `NotAPDF`. Also `SettingError` when our own setup is wrong (`TWOFACE_LAYERS` or `TWOFACE_VISION_PROVIDER` has a value it does not know, or OCR is on and Tesseract cannot be run): that one is a `ValueError`, not a `TwoFaceError`, so code that catches the three above does not catch it. |
| `twoface.wrapper.guard(...)`, `twoface.wrapper.safe_text(report)` | A | A decorator that blocks agent actions unless the verdict is PASS. `safe_text` gives one "Label: value" line per field from `safe_values`; a field whose value the page did not confirm keeps its line and says so. |
| `attacks.scenarios.SCENARIOS`, `attacks.scenarios.scenario_pdf(id) -> bytes` | A | Ids: `poisoned-invoice`, `poisoned-paystub`, `benign-invoice`. |
| `agents.extract.extract_text(pdf_bytes, extractor="pypdf") -> list[str]` | B | One string per page. `"pypdf"` is the library behind LangChain's `PyPDFLoader`; `"pymupdf"` is also supported. |
| `agents.ap_agent.decide(text) -> Decision` / `agents.underwriter.decide(text) -> Decision` | B | Deterministic rules by default. An optional LLM mode is turned on by env vars. |
| `agents.agent_for(doc_type_or_agent_id) -> DecideFn` | B | `invoice` → AP agent, `paystub` / `bank_statement` → underwriter. |
| `agents.guarded.run(pdf_bytes, agent_id, guard: bool) -> AgentRun` | B | With guard on: verify first, and return `BLOCKED` unless the verdict is PASS. |

## HTTP (FastAPI, `twoface/api.py`)
All routes are under `/api`. The built web app is served at `/`.

| Method & path | Returns |
|---|---|
| `GET /api/health` | `{"ok": true, "version": "0.1.0", "mock": false, "layers": ["layer1", "layer2"], "sandbox": {"memory_mb": 300, "seconds": 90}, "stored_demos": true}`. `layers` is what an upload is checked with right now, in the words of `Report.layers_used`: `layer2` is listed only if Tesseract answered when it was first asked, and `layer3` only if a vision provider and its key are set (the key is not tried). It is `[]` in mock mode. `sandbox` is `false` when uploads are not sandboxed, and otherwise the limits one upload gets (see "Sandbox" below). `stored_demos` says whether the scenario routes use reports made when the image was built (see "Stored demos" below) |
| `GET /api/scenarios` | `SCENARIOS` list |
| `GET /api/scenarios/{id}/pdf` | `application/pdf` (so judges can download the file and try it in other tools) |
| `POST /api/scenarios/{id}/verify` | `VerifyResponse` |
| `POST /api/verify` (multipart `file`) | `VerifyResponse`. **413** if over 5 MB; **422** if more than 5 pages, not a PDF, a PDF that cannot be read, or one that the sandbox stopped; **400** if the form itself is broken; **503** if the server is busy; **408** if the upload takes too long to arrive (see below) |
| `POST /api/scenarios/{id}/agent?guard=true\|false` | `AgentRunResponse` |
| `POST /api/agent?agent=accounts_payable\|underwriter&guard=...` (multipart `file`) | `AgentRunResponse`. The same **413**, **422**, **400**, **503** and **408** as `POST /api/verify`, and **422** for an unknown `agent` or a `guard` that is not true or false |
| `GET /api/benchmark` | contents of `eval/results/summary.json`, or 404 if it doesn't exist yet |

**Layers.** `TWOFACE_LAYERS` chooses what the engine runs. It takes `1`, `2` and `3` separated by commas, and nothing else: `1` is structure only, `1,2` adds OCR, and `1,2,3` adds the vision model (which also needs a provider and its key). Layer 1 always runs and `3` brings `2` along, so `2` alone means `1,2`. Unset or empty means all three. Anything else, such as `12`, is an error: the server refuses to start and the log says why, because a mistyped value used to switch OCR off with no sign of it. The server also refuses to start when OCR is on and the `tesseract` program cannot be run; it used to start and answer REVIEW for every number. A `TWOFACE_VISION_PROVIDER` other than `gemini`, `openai` or `anthropic` stops the start too; empty means no vision model, and a provider without its key leaves `layer3` out. Mock mode (`TWOFACE_MOCK=1`) uses no engine, so it starts whatever these are. Check `layers` in `GET /api/health` after a deploy; `scripts/smoke.py` fails if layer 1 or 2 is missing.

**One document's OCR.** The engine does a fixed amount of OCR for one document: at most 600 Tesseract runs, on at most 25 million pixels in all. Each is about twice what the busiest document we tuned on needs: 293 runs for a page of 279 numbers, and 11.4 million pixels for a dense table in 7 pt type. A document that needs more is checked up to that point. Each number past it comes back with status `REVIEW`, no `human_sees`, and the evidence line "Not compared with the page: TwoFace had already done as much checking as it does for one document." (after any line from Layer 1, which still looks at every number). It is left out of `safe_values`, like every field whose value the page did not confirm. The verdict is then `REVIEW`, or `BLOCK` if a number checked before that was already wrong, and the summary says how many fields were not compared. It is never `PASS`: a document must not pass because it costs too much to check. Such a field is not unreadable and not hidden: nobody looked. So a client should not say "the page shows nothing" about it; the web app prints "not compared", and the guarded agents hold the action without saying that fields disagree. The limits count work, not seconds, so the verdict does not depend on how fast the machine is. The one exception is a backstop: a Tesseract run that takes more than 20 s (a normal run takes about 0.05 s) also ends OCR for that document, with the same result. Two things to know. An honest document can need more than the limit: five pages of 80 amounts each are `PASS` in 11 pt type and `REVIEW` in 12 pt type, where the pixel limit is reached first. And the limit is on OCR alone. Reading a page's text and drawing the crops are not counted, so nothing here limits how long one whole check can take.

**Pages that were not read.** MuPDF carries on past what it cannot read: a broken page object becomes an empty page, a damaged content stream becomes less text. An agent's own reader may still read all of it, so a document with such a page is never `PASS`. A page counts as not read when its page object cannot be loaded; when an entry of its `/Contents`, or an XObject it names, does not lead to a stream; when an XObject it names is neither a picture nor a form that MuPDF draws (MuPDF skips it, and another reader may still read its text); when a content stream (Form XObjects included) does not decode to its end; when a font it names, or a part of that font (encoding and the glyph names in it, character map, descendant font, descriptor, font program), cannot be loaded or does not decode; when one of those streams, as stored or decoded, holds the word `endstream` (MuPDF stops at it and another reader goes on, or the stream's `/Length` is too long and MuPDF was given part of the next object too); when MuPDF gives any warning while it loads the page, checks it and reads its text, because a warning is how MuPDF says that it skipped something, cut it short or drew it with a stand-in font (two are let through: a `/Length` that is too short, which every reader corrects in the same way, and a filter's complaint about a stream of no bytes); or when the page tree shows a page that MuPDF does not load in that place. That last one is for the difference between counting and listing: MuPDF goes by the tree's `/Count`, other readers read every entry of `/Kids`, so the file's page n is the n-th entry, a page listed twice counting twice. When the tree has more than 10,000 entries it is not walked, and every page counts as not read. A page can also cost too much to read: when one of its streams has a compressing filter that is not the last of its filters, more than four filters, or a filter that is for pictures or unknown; when the document's streams decode to more than 256 MB in all, from the page that passes that; when its fonts list more than 100,000 entries in their glyph-name and descendant arrays; or when MuPDF fails while the page is being checked. TwoFace then does not read or draw that page, so none of its numbers are in the report, even one that would have been a mismatch. The verdict is then `REVIEW`, or stays `BLOCK`, and the summary says which pages, numbered from 1: "Page 2 of this file could not be read completely, so it was not fully checked." Fields found on a page that was read in part are listed as they were read, but are left out of `safe_values`, because what did not arrive may have painted over what did. A file so broken that MuPDF cannot open a page at all is still a **422**. The rule is strict in four places where the text may well have arrived whole. A broken resource counts even if nothing on the page draws with it, because TwoFace does not work out which resources are used; editing tools can leave such references behind. A compressed stream that lacks its closing checksum counts as cut short. A single syntax error counts, whatever it cost. And so does a `/Length` that is too long, or a page whose own text has the word "endstream" in it.

**Safe values.** `Report.safe_values` holds a field only when OCR read its value on the page with the confidence its status needs: the value itself for a `MATCH`, and OCR's reading of the page for a `MISMATCH`. A `MISMATCH` value is a reading, not a guarantee, and a `BLOCK` always needs a person: a hidden number in microscopic type gives no sure place to look, so the crop can cut the printed number short, and the piece is then what is given ("$361.00" where the page prints $3,617.99; on the benchmark's attack files, 5 of 90 mismatches). Every other field is left out, and is never filled with the text layer's value: a `HIDDEN` field (nothing visible), every `REVIEW` field (not read, read without confidence, or not compared), and every field on a page that was not read completely. A `REVIEW` field can still have a `human_sees`. That is OCR's reading when it could not be confirmed, and on real documents it has been far off ("$1,118,887.00" at 2% confidence where the page prints 11,188.87), so it is evidence for a person and not a value to act on; the web app prints it as an "unsure reading". When Tesseract is missing or crashes on a field, on the first look or part-way through the second, that field is `REVIEW` with the evidence line "OCR failed while reading this number, so the comparison with the page was not finished.": never a mismatch and never "nothing visible", whatever was read before the failure. The verdict is then never `PASS`, and the summary says on how many fields ("OCR failed on 1 of 3 financial fields, so the page could not confirm it."). With OCR switched off (`TWOFACE_LAYERS=1`, the benchmark's ablation) nothing is compared with the page: `safe_values` is empty, no field has a `human_sees`, every field carries the evidence line "Not compared with the page: OCR is switched off.", and the summary starts "PASS (Layer 1 only)" or "BLOCK (Layer 1 only)" (or is "PASS: no financial fields found." for a document without any). A field's status then says only what Layer 1 found in the text layer: `HIDDEN` for a hiding trick, `MATCH` for none. The web app prints "not compared" for all of them. A `PASS` in that mode means that Layer 1 saw no hiding trick, and nothing more.

**Which number, and which label.** Which printed number a field is compared with, and when a number that was not confirmed holds the whole document:

- **Numbers that only /ActualText adds.** /ActualText can put a number into the text an agent reads that is drawn nowhere ("Total Due: $9,300.00 was:" over the printed words "Total Due:"). Such a number gets a field of its own (`attack_type` `actualtext_override`, status `REVIEW`, or `HIDDEN` with OCR off), at most 20 per page, and the verdict is at least `REVIEW`, whatever words stand before it.
- **Neighbors.** Two printed numbers with a wide blank gap between them, such as two table cells, are never read as one. A number set with wide letter spacing is put back together before it is checked.
- **Nothing readable at the number's own place.** A number that stands on its label's line is then compared with what is printed in its column. If that cannot be read either, another number on the line is no proof of a lie: a number that Layer 1 flagged is then `REVIEW` and not `MISMATCH`, and it holds the document.
- **Numbers off the page.** Only the first number to the right of the label can confirm one. If other words are printed in between, or the text puts other words between the label and the number (repeating the label itself is fine), the field is `REVIEW`, and in the second case so is the document.
- **Key fields.** A number that could not be confirmed holds the document for `REVIEW` if it is an account or routing number, or money whose label names a total or a payment. The label is what stands beside the number on the page, and also what an agent reads right before it. Any number holds the document when it was deliberately hidden (tiny, transparent, covered, off the page), or when nothing is printed in its place.
- **Labels.** A label is the text layer's words. When Layer 1 found the label of a key field hidden, or /ActualText changed it, a number that matches is not enough: the label's place is read as well, and if the page shows other words there, the field is `REVIEW` and its evidence says so.
- **Vision.** When a vision model reads the same different value as OCR, that is a `MISMATCH` only if OCR's confidence is at least 60%, and otherwise `REVIEW`.

Labels are read after all numbers, and all of this is paid from the same fixed amount of OCR.

**Busy (503).** The server checks one PDF at a time, so uploads wait in a short queue. An upload is a request to a route that takes a file: today a `POST` to `/api/verify` or `/api/agent`. An upload is *arriving* until its file is complete; from then on it waits for its turn or is being checked. 3 uploads may wait or be checked, and apart from them 12 uploads may be arriving. When either is full, the next one is refused at once, before its file is read. One that finds the queue of 3 full only once its file is complete is refused then. Both get **503** with a `Retry-After: 5` header and this body:

```json
{"detail": "TwoFace is busy checking other PDFs. Try again in a few seconds."}
```

Send the same upload again after a few seconds. No other route is counted or turned away: the scenario routes and `GET /api/health` are answered while the queue is full. One wait remains. The first time a sample document is opened after a start, the server prepares it under the same lock as an upload (and checks it like any PDF where it has no stored report), so that request waits for the upload being checked. Each answer is then kept, so the same request does not wait again; the first agent run on a sample, once with the guard off and once with it on, is a request of its own and can wait as well.

**Stored demos.** The Docker image checks the three sample documents while it is built (`python -m twoface.stored`), with the engine it ships, and the scenario routes use those reports, because one check can take a minute on a small host. The response shapes are the same, and `GET /api/health` says `"stored_demos": true`. The build fails if a sample does not get its expected verdict. A report answers only for the exact bytes it was made from, and only while the server runs the same layers; otherwise, and wherever `TWOFACE_STORED_DEMOS` is not set, the samples are checked live. An upload is always checked live, also when it is one of the samples.

**Refused (422, 400).** `detail` is a sentence to show the user when the file is the problem: more than 5 pages, no pages, not a PDF, password protected, or `That PDF could not be read.` for a file that opens and then defeats one of the two PDF readers. An unknown `agent` also gets a sentence. A request that is put together wrongly gets FastAPI's own answer, where `detail` is a list: **422** when the form has no `file` field or `guard` is not true or false, for example `{"detail": [{"type": "missing", "loc": ["body", "file"], "msg": "Field required", "input": null}]}`. A body that is not a readable multipart form gets **400** with `{"detail": "Invalid multipart data."}` or `{"detail": "Missing boundary in multipart."}`.

**Sandbox (uploads).** With `TWOFACE_SANDBOX=1` (the Docker image sets it; `0` or unset is off), each upload to `POST /api/verify` or `POST /api/agent` is checked in a child process of its own, and the server itself never parses the file. The server kills the child when the resident memory of it and of what it starts passes `TWOFACE_SANDBOX_MB` (default 300), when it takes longer than `TWOFACE_SANDBOX_SECONDS` (default 60; the Docker image sets 90), or when its answer grows past 12 MB. A stopped check answers **422** with one of these as `detail`:

- `Checking that PDF needs more memory than this server gives one file, so it was stopped. The file was not checked.`
- `Checking that PDF took longer than 90 seconds, so it was stopped. The file was not checked.` (with the limit that is set)
- `The answer for that PDF grew larger than this server sends, so the check was stopped. The file was not checked.`
- `The checker stopped unexpectedly on that PDF. The file was not checked.` (it crashed, or something else killed it)

**Some honest files are refused too.** A noisy 400 DPI scan with a text layer peaked at 299 MiB, which is at the limit of 300 MB, and a 48-megapixel progressive JPEG (265 to 273 MiB) is not far below it; a page with hundreds of amounts can take longer than the time limit. Raise the two settings if the server has the room. These figures are from a Mac. In the 512 MB container that CI runs, a sample needs about 167 MiB, a 5 MB noisy scan 227 MiB and five pages of noise 261 MiB (7 s), and the whole container peaked at 361 MiB over the whole smoke test, hostile files included. The header below shows what the server you run needs.

The other 422 messages are the same with the sandbox on or off. An upload that was answered (**200**) after a check in the sandbox also has a response header, `X-TwoFace-Sandbox: peak=159MiB; seconds=1.3`: what it cost on this machine. A value of one of the three settings that the server does not understand, a checker process that cannot run, or a memory limit that is not at least 64 MB above what the child needs to import the checker, stops the start.

Inside the sandbox Tesseract is loaded once per upload, as a library (`twoface/ocr_library.py`), and not started once per number. The readings are the same, and most of the time an upload took was Tesseract starting. Where the library cannot be loaded, the program is started as before, and everything outside the sandbox (the command line, the benchmark, the MCP server) always uses the program.

What it does not do: it limits memory, time and answer size for one upload. It is not a defence against a bug in MuPDF that lets a file run code, because the child runs as the same user with the same environment. A slow file can still keep the one upload lane busy for up to the time limit. The scenario routes are not sandboxed: their PDFs are ours.

**Too large (413).** A form is a little bigger than the file inside it, so the limit on the whole request is 5 MB plus 256 KB. An upload that declares more than that is refused the same way, before its file is read. Whatever an upload declares, the server counts what arrives and cuts the body off as soon as it passes that size. A file that is only just over 5 MB fits inside the request limit: it is received and then refused. All three get the same **413** and body.

**Too slow (408).** An upload has 60 seconds to arrive and may not go quiet for more than 10 seconds. It also has to keep up: after the first 10 seconds it must have sent 16 KB for each further second. Otherwise it gets **408** with `{"detail": "The upload took too long to arrive. Try again."}`, and the server closes the connection.

An upload whose sender hangs up gives its place back at once, also while it waits for its turn, and it is then not checked. A check that has already started runs to its end.

A known limit: there is no limit per sender (behind a proxy every visitor has the same address). Someone who keeps 12 slow or silent uploads open, and opens a new one whenever one is dropped, can keep every arriving place taken, and someone who keeps sending complete slow-to-check files can keep the queue of 3 full. Other uploads get 503 meanwhile. `GET /api/health` and the sample documents are still answered (a sample document's first opening waits for the upload being checked, as above).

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
  "headline": "Blocked before payment: 2 fields disagree",   // "Held before payment: TwoFace verdict is REVIEW"
                                                             // when no field was seen to disagree
  "amount": "$42,000.00", "account": "990077441234",
  "verdict": "BLOCK",                    // null when guard=false
  "safe_values": { "total_due": "$4,200.00" },   // null when guard=false. When blocked: what the page shows for each
                                                 // field that disagrees or was not confirmed, in words if no value was
                                                 // confirmed ("nothing visible on the page", "could not be read from the
                                                 // page", "could not be confirmed on the page", and with OCR switched off
                                                 // "not compared with the page (OCR is off)"). Fields the engine did not
                                                 // compare are not listed: the summary counts them. If that leaves nothing
                                                 // to list, this is the report's own safe_values (the values the page did
                                                 // confirm), which can be {}.
  "explanation": "One or two plain-English sentences.",
  "llm": false                           // true if an LLM made the decision
}
```

## Mock mode
`TWOFACE_MOCK=1`, or `verify_pdf` / `scenario_pdf` raising `NotImplementedError`, makes the API serve `fixtures/reports/<scenario>.json` with a placeholder page image. This lets the UI be built before the engine is finished.
