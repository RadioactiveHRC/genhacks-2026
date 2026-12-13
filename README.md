# TwoFace 🎭

**The numbers your AI reads aren't always the numbers you see.**

TwoFace is a guard for AI agents that read financial PDFs (invoices, pay stubs, bank statements). It catches documents where the **rendered page** a human approves says one thing and the **text layer** the AI agent parses says another, and it returns the values a human actually sees.

> GenHacks 2026, **AI, Agentic Systems, Cybersecurity & Dev Tools** track. Synthetic data only. Built with Claude Code.

## The attack (hero scenario: AI Accounts Payable)
A vendor invoice renders **$4,200 to account …8841**, and the human approver signs off. The AP agent reads the PDF's text layer, which says **$42,000** or the attacker's bank account, and pays that instead.

Scenario #2 is a pay stub that shows **$2,400** net pay while the text layer says **$9,400**, which flips an AI loan underwriter from DENY to APPROVE.

### Why the attacker doesn't just edit the visible pixels
Financial workflows have **dual review**. A human reviewer or auditor looks at the rendered PDF, and the AI agent parses the extracted text. If the visible number were changed, the human would catch it. Changing only the hidden layer gets the bad value past the human and into the AI.

### Why not just OCR everything?
Pure OCR or a vision model alone silently misreads digits on clean documents and hides active attacks; it can't tell you anything is wrong. TwoFace uses **two signals**:
- When the text layer and the rendered page **agree**, you get high-confidence values.
- When they **disagree**, you get proof of intentional tampering, plus the human-visible value.

## How it works: a 3-layer pipeline
1. **Structural forensics (deterministic):** `pikepdf` + `PyMuPDF` check for render mode 3, opacity 0, white-on-white, tiny fonts, text outside the CropBox/MediaBox, clipping paths, `/OFF` optional-content groups, z-order overlays, `/ActualText`, and `/ToUnicode` or Type 3 font anomalies.
2. **Targeted numeric crop OCR:** only financial tokens (amounts, totals, routing/account numbers, dates) are cropped, upscaled to 300–400 DPI, and read with Tesseract `--psm 7` using a numeric whitelist. Nothing else on the page is OCR'd.
3. **Vision-LLM tiebreaker:** runs only on the tiny crop, and only when the text layer and OCR disagree *and* Layer 1 found no structural tampering. This removes Tesseract false positives on real-world tables and fonts.

**Output:** field-level provenance (`human_sees`, `agent_reads`, `attack_type`, `bbox`), a verdict (PASS / REVIEW / BLOCK), and recovered safe values. It ships as:
- a REST API
- a drop-in Python wrapper
- an **MCP server tool** (`verify_financial_pdf`) that agents can call before they act

## Prior work and how TwoFace differs
| Tool | Built for | Gap TwoFace fills |
|---|---|---|
| **PhantomLint** | Hidden *prompts* in documents | It filters for prompt-like phrases and ignores numbers and punctuation, so a swapped `2`→`9` produces no phrase to find |
| **Seenline** | Fuzzy text-vs-render matching | It allows about a 1-in-3 character difference per word, so `$2,400 → $9,400` slips through |
| **TwoFace** | Financial fields fed to agents | **Zero-tolerance** numeric and account reconciliation, a decision-flip benchmark, and agent integration (MCP) |

Also building on: Split-View PDFs (arXiv 2606.15020), Purdue glyph remapping (IACR ePrint 2026/278), the hireEZ resume-injection study (USENIX Security 2026).

## Demo
The demo has one-click scenarios: **Poisoned Invoice**, **Poisoned Pay Stub**, and **Real Benign Invoice** (tiny legal footnotes, which should produce zero false positives).

It shows a forensic overlay: clickable red/green boxes on the rendered PDF showing what the human sees, what the agent reads, and the attack vector. You can also upload your own PDF (max 5 MB / 5 pages).

## Evaluation (~120 docs, hybrid)
- **~70 synthetic attacks:** 3 doc types × 6 attack vectors, plus decision-flip rate with vs. without TwoFace.
- **~50 real-world benign PDFs:** public sample invoices, IRS/ADP sample forms, scans and dense tables, used to measure false positives outside our own templates.
- **Baselines:** PhantomLint and Seenline on the same set.

## Limitations
1. **Conventional forgery:** if an attacker edits *both* the visible pixels and the text layer, the layers agree. That is ordinary document fraud, which humans and existing tools already target.
2. Severely degraded or low-DPI scans can make OCR ambiguous; these get a REVIEW verdict.
3. It doesn't apply to vision-only pipelines that never read the PDF text layer.

## Run
```bash
docker build -t twoface . && docker run --memory=512m -p 8000:8000 twoface
```

## Disclosure
We used AI coding tools (Claude Code) and open-source libraries: PyMuPDF, pikepdf, Tesseract, FastAPI, React, and others listed in `requirements.txt` / `package.json`. MIT license.
