# TwoFace: the PDF says $4,200. Your AI agent reads $42,000.

> Draft for the Devpost project page. Every number comes from `eval/results/report.md` (Dec 16 run). If the benchmark is re-run, re-check them before pasting.
>
> Before pasting: add the live demo URL once Deployxa is connected, and pick the track **AI, Agentic Systems, Cybersecurity, and Dev Tools**.

## Inspiration
AI agents now pay invoices, check pay stubs and underwrite loans by reading PDFs. They read the **text layer**. Humans read the **rendered page**. Those can be made to disagree: white text, invisible render mode, a shape drawn over a number, or a font that draws a "4" for the character "9". A human approves the invoice they see; the agent pays the one it reads.

## What it does
TwoFace checks a financial PDF before an agent acts on it. For every amount, account, routing number and date it compares **what the agent reads** with **what a human sees**, and returns PASS, REVIEW or BLOCK, with the true value and a box on the page showing where the trick is.

- Blocks **100%** of 72 attacks across 8 hiding techniques.
- Flags only **1.8%** of harmless documents (0 of 31 held-out real PDFs), and never blocks one.
- Without TwoFace the demo agents took a harmful action **87.5%** of the time; with it, **0%**.
- Recovers the true value for **91.4%** of tampered fields.
- Median **1.8 s/page**, peak memory **341 MB**.

## How we built it
Three layers, one page at a time to stay under 512 MB:
1. **Structural (PyMuPDF, pikepdf):** finds invisible, transparent, tiny, off-page, clipped, covered and ActualText tricks.
2. **Numeric OCR (Tesseract):** renders only the crops around money-like tokens and reads what is actually painted.
3. **Vision tiebreaker (optional):** a vision model settles low-confidence disagreements.
`reconcile.py` combines the evidence per field and `verdict.py` decides. One shared Report JSON powers the FastAPI service, the React web demo, an MCP tool, a `@guard` decorator, and a CLI (`python -m twoface`, exit code usable as a CI gate).

## Challenges
Real PDFs are messy: searchable scans and tagged PDFs use the same features attackers do. Structural checks alone (Layer 1) caught 87.5% of attacks but flagged 11.8% of harmless documents. Adding targeted OCR, so a field is only accused when what's painted actually disagrees with the text layer, raised detection to 100% and cut false alarms to 1.8%. Staying under 512 MB meant one page at a time and OCR on small crops only, never the full page.

## Accomplishments
A reproducible benchmark, not just a demo: 72 attacks, 9 clean twins, 20 tricky benign docs and 81 real public PDFs, including 31 held out from tuning, with 95% confidence intervals. CI reruns it inside the same 512 MB Docker image we deploy.

## What we learned
Defending agents means checking the gap between machine and human views, not just filtering prompts.

## What's next
A head-to-head against PhantomLint and Seenline (each needs its own toolchain, so we haven't run them yet), more document types such as W-2s, and measuring the optional vision tiebreaker.

## Built with
Python, PyMuPDF, pikepdf, pypdf, reportlab, fontTools, Tesseract/pytesseract, Pillow, Pydantic, FastAPI, Uvicorn, httpx, MCP Python SDK, React, TypeScript, Vite, Docker, GitHub Actions, Deployxa.

**AI tools and open source (the rules ask us to list them):** Claude Code (Anthropic) helped write and test code and docs. The optional Layer 3 calls a vision model API only when a key is set; the benchmark numbers above don't use it. All open-source libraries are listed above. All test documents are synthetic or public sample PDFs; no real personal data.
