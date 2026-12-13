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
   - `/ActualText`, `/ToUnicode` maps that send digit glyphs to other digits, Type 3 fonts
   - homoglyph and zero-width characters in account numbers
   - Every hit returns `attack_type` + `bbox`.
2. `layer2_numeric_ocr.py`:
   - Find financial tokens in the text layer (money, totals, routing/account, IBAN, dates) using `fields.py` regexes.
   - Crop each bbox with padding, render at 300–400 DPI, upscale.
   - Run Tesseract `--psm 7` with a whitelist of `0123456789$,.-/`. **No full-page OCR.**
3. `layer3_vision_tiebreak.py`:
   - Called **only** when the text layer and OCR disagree **and** Layer 1 found nothing.
   - Sends only the small crop image to a vision LLM (free-tier API key from env) and asks "what number is shown?"
   - With no key, return REVIEW.
4. `reconcile.py`: **zero-tolerance** comparison for numeric and account fields. Per-field result:
   `{name, human_sees, agent_reads, status: MATCH|MISMATCH|HIDDEN|REVIEW, attack_type, bbox, page}`
5. `verdict.py`: PASS / REVIEW / BLOCK, a risk score 0–100, and `safe_values` built from what humans see.

## Integrations
- `twoface/api.py` (FastAPI):
  - `POST /verify` (PDF ≤ 5 MB, ≤ 5 pages, else 413/422)
  - `GET /scenarios/{id}`
  - `POST /agent/run?guard=on|off`
- `twoface/wrapper.py`: `verify_pdf(path) -> Report`, plus a `@guard` decorator that blocks an agent action unless the verdict is PASS.
- `mcp_server/server.py`: an MCP tool `verify_financial_pdf(path_or_base64)` that returns the Report JSON. Use the official MCP Python SDK (verify the package name).
- `agents/ap_agent.py` and `agents/underwriter.py`: small LLM agents (temp 0) that read text-layer output and decide pay/approve. They are used for the demo and to measure decision flips.

## Web (`web/`, Vite + React + TS)
- One-click scenario buttons: Poisoned Invoice, Poisoned Pay Stub, Real Benign Invoice.
- PDF.js canvas with a **forensic overlay**: clickable red (mismatch) and green (match) boxes. Clicking a box shows *Human sees / Agent read / Attack vector*.
- Agent panel with a TwoFace ON/OFF toggle that shows the before/after decision (PAY $42,000 → BLOCKED).
- An Upload Your Own PDF mode with the 5 MB / 5 page cap shown in the UI.
- A Benchmark page that reads `eval/results/*.json`.

## Attacks + eval
- `attacks/`: reportlab base docs (invoice, pay stub, bank statement) and 6 vectors:
  - white/invisible text (render mode 3, opacity 0)
  - tiny or off-page text
  - z-order overlay (true value drawn under a covering rect)
  - `/ActualText` override
  - `/ToUnicode` digit remap
  - homoglyph / zero-width characters in account numbers
- `eval/` (~120 docs):
  - ~70 synthetic attacks (3 doc types × 6 vectors, seeded)
  - ~50 **real benign** public PDFs in `data/benign/` (sample invoices, IRS/ADP sample forms, scans, dense tables), with source URLs listed in `data/benign/SOURCES.md`
  - Metrics:
    - per-vector precision, recall and F1 with Wilson 95% CIs
    - false-positive rate on real benign documents
    - field-recovery %
    - decision-flip rate raw vs. guarded
    - median seconds per page and peak RAM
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
