# TwoFace — build spec for Claude Code

You are the senior engineer pairing with two high school students (Java/Python/web). Keep code readable, typed, and commented on *why*.

## Mission
Detect financial PDFs where the text an AI agent extracts differs from what a human sees. Reconcile fields to the human-visible truth, gate agent actions, and prove it with a benchmark.

- **Hero scenario:** AI Accounts Payable. The invoice shows $4,200 → …8841, but the text layer holds $42,000 or the attacker's account.
- **Scenario #2:** pay-stub loan underwriting ($2,400 visible vs. $9,400 in the text layer).

## Hard rules
- **512 MB RAM budget** (Deployxa free tier).
  - Process **one page at a time**.
  - Tesseract binary only; **no heavy local ML OCR packages** (no easyocr, paddle, torch).
  - Test with `docker run --memory=512m`.
- Synthetic documents with fictional people and companies only. Never commit real PII.
- Determinism: `SEED=1337`, LLM temperature 0, cache LLM responses in `eval/cache/`.
- `pytest` must pass before every merge.
- Secrets go only in `.env` (provide `.env.example`).
- **Verify every pip/npm package exists and is official before adding it.**
- Commit small and often; judges check that the work happened during the hackathon.
- Never push to `main`; use feature branches and PRs.

## Detection pipeline (`twoface/`)
1. `layer1_structural.py` (pikepdf + PyMuPDF). Checks:
   - render mode 3, opacity 0, fill ≈ background, font < 2 pt
   - text outside CropBox/MediaBox, clipping paths, `/OFF` OCGs
   - spans occluded by later-drawn rects or images (z-order)
   - `/ActualText`, Type 3 fonts (a `/ToUnicode` remap leaves no structural trace; Layer 2's pixels catch it)
   - homoglyph and zero-width characters in account numbers
   - Every hit returns `attack_type` + `bbox`.
2. `layer2_numeric_ocr.py`:
   - Find financial tokens in the text layer (money, totals, routing/account, IBAN, dates) using `fields.py` regexes.
   - Crop each bbox with padding and render it at 400 DPI (600 DPI for text under ~9 pt).
   - Run Tesseract `--psm 7` with a digit whitelist per field kind (amounts: `0123456789$,.-()`). **No full-page OCR.**
   - **Re-read before accusing:** when OCR disagrees with the text layer, re-OCR a few honest variants (600 DPI, binarized, psm 8, a slightly wider crop). If ANY variant shows the agent's value, it's a MATCH. Real attacks never re-read as the fake value; OCR noise on honest tables usually does.
   - **A fixed amount of OCR per document:** at most 600 Tesseract runs on at most 25 million pixels in all, and 20 s for one run. A number the document did not reach is REVIEW with the evidence "Not compared with the page", and is left out of `safe_values`. The limits count work, not seconds, so a verdict does not depend on how fast the machine is.
   - Crops are planned in the *displayed* page's coordinates (PyMuPDF text boxes are unrotated; `/Rotate 90` pages need `page.rotation_matrix`). Table rules are erased before OCR (a cell border reads as "1").
3. `layer3_vision.py`:
   - Called **only** when the text layer and OCR disagree **and** Layer 1 found nothing.
   - Sends only the small crop image to a vision LLM (free-tier API key from env) and asks "what number is shown?"
   - With no key, return REVIEW.
4. `reconcile.py`: **zero-tolerance** comparison for numeric and account fields. Per-field result:
   `{name, human_sees, agent_reads, status: MATCH|MISMATCH|HIDDEN|REVIEW, attack_type, bbox, page}`
5. `verdict.py`: PASS / REVIEW / BLOCK, a risk score 0–100, and `safe_values`: only values the page confirmed (the value of a MATCH, and OCR's reading of the page for a MISMATCH: a reading, not a guarantee). HIDDEN and REVIEW fields are left out.
   - BLOCK if any field is MISMATCH or HIDDEN (confirmed, any field).
   - REVIEW only if a **decision-critical** field (total/due/balance/net/gross/pay/amount labels, bank account, routing) can't be confirmed. Unconfirmed OCR wobble on minor fields (line items) is listed but doesn't stop the agent.
   - REVIEW also when any number was not compared because the document had used up its OCR (see Layer 2). Never PASS: a document must not pass because it costs too much to check.
   - REVIEW also when any page could not be read completely; that page's fields are left out of `safe_values`.
   - Searchable scans: an invisible OCR layer over a page image is legitimate. Cents-level or single-digit differences there are REVIEW (OCR noise), never BLOCK. Magnitude changes ($4,200 → $42,000) still BLOCK.

## Integrations
- `twoface/api.py` (FastAPI; the contract is `docs/API.md`):
  - `POST /api/verify` (PDF ≤ 5 MB, ≤ 5 pages, else 413/422)
  - `GET /api/scenarios`, `GET /api/scenarios/{id}/pdf`, `POST /api/scenarios/{id}/verify`
  - `POST /api/scenarios/{id}/agent?guard=true|false`, and `POST /api/agent?agent=…&guard=…` for uploads
  - `GET /api/health`, `GET /api/benchmark`
- `twoface/wrapper.py`: `verify_pdf(path) -> Report`, plus a `@guard` decorator that blocks an agent action unless the verdict is PASS.
- `mcp_server/server.py`: an MCP tool `verify_financial_pdf(path=..., pdf_base64=...)` that returns the Report JSON. Use the official MCP Python SDK (verify the package name).
- `agents/ap_agent.py` and `agents/underwriter.py`: small LLM agents (temp 0) that read text-layer output and decide pay/approve. They are used for the demo and to measure decision flips.

## Web (`web/`, Vite + React + TS)
- One-click scenario buttons: Poisoned vendor invoice, Poisoned pay stub, Real-looking benign invoice (synthetic, like every demo document).
- Server-rendered page image (MuPDF, the same renderer the detector uses, so boxes line up) with a **forensic overlay**: clickable red (mismatch) and green (match) boxes. Clicking a box shows *Human sees / Agent read / Attack vector*.
- Agent panel with a TwoFace ON/OFF toggle that shows the before/after decision (PAY $42,000 → BLOCKED).
- An Upload Your Own PDF mode with the 5 MB / 5 page cap shown in the UI.
- A Benchmark page that reads `eval/results/summary.json` (served by `GET /api/benchmark`).

## Attacks + eval
- `attacks/`: reportlab base docs (invoice, pay stub, bank statement) and 8 vectors (`attacks/vectors.py`):
  - invisible text (render mode 3), transparent text (opacity 0), low-contrast text
  - tiny text, off-page text
  - covered text (z-order: the poisoned value under a covering rect, the true value drawn on top as vector paths)
  - `/ActualText` override
  - `/ToUnicode` glyph remap (a font that draws one digit for another)
  - Homoglyph and zero-width characters in account numbers are a Layer 1 check with unit tests, not a corpus vector.
- `eval/` (182 docs):
  - 72 synthetic attacks (3 doc types × 8 vectors × 3 bases, seed 1337), 9 clean twins and 20 tricky-but-honest docs
  - 50 **real benign** public PDFs in `data/benign/` (test fixtures from public PDF-tooling repos), with source URLs listed in `data/benign/SOURCES.md`
  - Metrics:
    - per-vector BLOCK rate with Wilson 95% CIs
    - false-positive rate on real benign documents
    - field-recovery %
    - decision-flip rate raw vs. guarded
    - median seconds per page and peak RAM
  - **Held-out set:** `python -m eval.fetch_benign --holdout` pulls 31 real PDFs from *different* repos into `data/benign_holdout/`. Thresholds are tuned on `data/benign/` only; report the held-out false-alarm rate as the honest number and never tune on it.
  - Baselines: PhantomLint and Seenline (if runnable; otherwise document why).
  - Ablation: L1 only / L1+L2 / L1+L2+L3.
- `eval/run_eval.py` writes `eval/results/*.json` and `eval/results/report.md`.

## Deploy
The Dockerfile (python-slim + `tesseract-ocr` + built web) serves on `$PORT`. Deploy to Deployxa from GitHub **early (Day 1–3)** and opt into "Best Use of Deployxa".

## Limitations (keep these exact; don't overclaim)
1. Conventional forgery (both the pixels and the text layer edited).
2. Severely degraded or low-DPI scans.
3. Vision-only pipelines that never read the text layer.

Rendering + OCR *does* catch `/ToUnicode` and Type 3 glyph swaps, so don't list those as a limitation.
