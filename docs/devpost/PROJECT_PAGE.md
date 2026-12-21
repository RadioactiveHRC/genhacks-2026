# TwoFace: the PDF says $4,200. Your AI agent reads $42,000.

> Draft for the Devpost project page. Numbers come from `eval/results/report.md` (Dec 16 run). Re-check them after any re-run. They reproduce inside our Docker image (Tesseract 5.5.0); other Tesseract builds read a few crops differently.

## Inspiration
AI agents now pay invoices, check pay stubs and underwrite loans by reading PDFs. They read the **text layer**. Humans read the **rendered page**. Those can be made to disagree: white text, invisible render mode, a shape drawn over a number, or a font that draws a "2" for the character "9". A human approves the invoice they see; the agent pays the one it reads.

## What it does
TwoFace checks a financial PDF before an agent acts on it. For every amount, account, routing number and date it compares **what the agent reads** with **what a human sees**, and returns PASS, REVIEW or BLOCK, with a box on the page showing where the trick is and, when the page shows one, the value a human sees.

On our benchmark of 182 documents:
- Blocks **100%** of 72 attacks across 8 hiding techniques.
- Flags **1.8%** of the 110 harmless documents for review (2 of 110; 0 of 31 held-out real PDFs) and blocks none of them.
- Without TwoFace our rule-based demo agents took a harmful action on **87.5%** of the attack documents (63 of 72); with it, **0%**.
- Recovers the true value for **91.4%** of tampered fields.
- Median **1.8 s/page**, peak memory **341 MB** on the benchmark machine. It runs in a 512 MB container.

## How we built it
Three layers, one page at a time to stay under 512 MB:
1. **Structural (PyMuPDF, pikepdf):** finds invisible, transparent, tiny, off-page, clipped, covered and ActualText tricks.
2. **Numeric OCR (Tesseract):** renders only the crops around money-like tokens and reads what is actually painted.
3. **Vision tiebreaker (optional, off by default):** when OCR and the text layer disagree and Layer 1 found no trick, a vision model can be asked what number the crop shows. It needs an API key and was not used for the numbers above.
`reconcile.py` combines the evidence per field and `verdict.py` decides. One shared Report JSON powers the FastAPI service, the React web demo, an MCP tool, a `@guard` decorator, and a CLI (`python -m twoface`, exit code usable as a CI gate).

## Challenges
Real PDFs are messy: searchable scans and tagged PDFs use the same features attackers do. Our first engine flagged 36 of 79 harmless docs. Re-reading a crop several ways before accusing a document, handling rotated pages and table rules, and holding only decision-critical fields for review brought that to 2 of 79 while still blocking every attack.

## Accomplishments
A reproducible benchmark (synthetic attacks, clean twins, hard benign and real benign PDFs with a held-out split) and confidence intervals, not just a demo.

## What we learned
Defending agents means checking the gap between machine and human views, not just filtering prompts.

## What's next
More document types (W-2s, 1099s), a browser extension, and measured baselines against existing tools (PhantomLint, Seenline).

## Built with
Python, PyMuPDF, pikepdf, pypdf, reportlab, fontTools, Tesseract/pytesseract, Pillow, Pydantic, FastAPI, Uvicorn, python-multipart, httpx, the MCP Python SDK, pytest, React, TypeScript, Vite, Docker, GitHub Actions, the DejaVu fonts.

**AI tools used (disclosed per rules):** Claude Code (Anthropic) helped write and test code and docs. Two optional features, both off by default and not used for the numbers above, call the Gemini, OpenAI or Anthropic API when a key is set: the Layer 3 vision tiebreaker and an LLM mode for the demo agents.
