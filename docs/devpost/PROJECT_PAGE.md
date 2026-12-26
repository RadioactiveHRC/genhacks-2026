# TwoFace: the PDF says $4,200. Your AI agent reads $42,000.

> Draft for the Devpost project page. Every number comes from `eval/results/report.md` (CI's run of Dec 24). If the benchmark is run again, check the numbers before you paste. They reproduce inside our Docker image (Tesseract 5.5.0); other Tesseract builds read a few crops differently.
>
> Before you paste: pick the track **AI, Agentic Systems, Cybersecurity, and Dev Tools**.

**Live demo:** https://twoface.deployxa.online (the three samples show results our engine stored when the site was built; a PDF you upload is checked live, and our one-page samples take about half a minute that way on the small free server)

## Inspiration
AI agents now pay invoices, check pay stubs and underwrite loans by reading PDFs. They read the **text layer**. Humans read the **rendered page**. Those can be made to disagree: white text, invisible render mode, a shape drawn over a number, or a font that draws a "2" for the character "9". A human approves the invoice they see; the agent pays the one it reads.

## What it does
TwoFace checks a financial PDF before an agent acts on it. For the amounts, account and routing numbers and dates it recognises, it compares **what the agent reads** with **what a human sees**. It returns PASS, REVIEW or BLOCK and draws a box on the page where the trick is. For most tampered fields (91.4% in our tests) it also shows the value a human sees.

On our benchmark of 182 documents:
- Blocks **100%** of 72 attacks (72 of 72). We generated the attacks ourselves: 8 hiding techniques across invoices, pay stubs and bank statements.
- Flags **3.6%** of the 110 harmless documents for review (4 of 110) and blocks none of them. On 31 real PDFs that we never tuned on, it flags 1: a test file with bad fonts, whose page it can't read completely.
- Without TwoFace, our rule-based demo agents took a harmful action on **87.5%** of the attack documents (63 of 72). With it: **0%**.
- Recovers the value a human sees for **91.4%** of tampered fields (85 of 93).
- Median **1.8 s per page** and a peak of **286 MB** of memory in that benchmark run, measured in our Docker image, limited to 512 MB, on a GitHub Actions runner. Speed depends on the machine: two CI runs of the same code differed by more than a second per page. CI reruns the benchmark inside a 512 MB container whenever the engine changes.

## How we built it
Three layers, one page at a time to stay under 512 MB:
1. **Structural (PyMuPDF):** finds invisible, transparent, low-contrast, tiny, off-page, clipped, covered and ActualText tricks.
2. **Numeric OCR (Tesseract):** renders only the crops around money-like tokens and reads what is actually painted.
3. **Vision tiebreaker (optional, off by default):** when OCR and the text layer disagree and Layer 1 found no trick, a vision model can be asked what number the crop shows. It needs an API key and was not used for the numbers above.

One document gets a fixed amount of OCR (600 Tesseract runs or 25 million pixels). A document that needs more gets REVIEW (or BLOCK, if a number checked before the limit was already wrong), never PASS, and the numbers that were not compared are marked as such. The busiest of the 151 documents we tuned on needs about half of that.

`reconcile.py` combines the evidence per field and `verdict.py` decides. One shared Report JSON powers the FastAPI service, the React web demo, an MCP tool, a `@guard` decorator, and a CLI (`python -m twoface`, exit code usable as a CI gate).

## Challenges
Real PDFs are messy: searchable scans and tagged PDFs use the same features attackers do. Structural checks alone (Layer 1) caught 87.5% of the attacks but flagged 12.7% of the harmless documents. Adding OCR on the number crops lets TwoFace check what is actually painted before it accuses a document. That raised detection to 100% and cut false alarms to 3.6%. We tuned on 79 of the 110 harmless documents (50 real ones and our 29 synthetic ones), so the fairer number is the one from the 31 real PDFs we held out: one flagged (3.2%), none blocked. Staying under 512 MB meant one page at a time and OCR on small crops only, never the full page.

## Accomplishments
A benchmark that anyone can run again, not just a demo: 72 attacks, 9 clean twins, 20 tricky harmless documents and 81 real public PDFs (73 different files, because some appear in more than one project), 31 of them held out from tuning (30 different files), with 95% confidence intervals.

## What we learned
Defending agents means checking the gap between machine and human views, not just filtering prompts.

## Limitations
1. **Conventional forgery:** if an attacker edits *both* the pixels and the text layer, the two faces agree. That's ordinary document fraud, which humans and existing tools already target.
2. **Severely degraded or low-DPI scans:** OCR becomes ambiguous. Where TwoFace can't confirm a key number it answers REVIEW instead of guessing, but on a very low-resolution scan it can also misread a digit and BLOCK an honest document. In a check on honest synthetic scans that happened at 72 DPI and below, and not at 85 DPI and above. One of our four false alarms is a 150-DPI scan, which was sent to REVIEW, not blocked.
3. **Vision-only pipelines** that never read the PDF text layer aren't exposed to this attack in the first place.

All 72 attacks are synthetic and come from our own generator, and we developed the engine with those same 72, so there is no held-out attack set yet. 100% is a result on that set, not a promise about every attack. The optional vision layer was off for every number on this page.

What it recognises today is US-style: amounts like $4,200.00, account and routing numbers written without gaps, and numeric dates like 11/24/2026. IBANs, account numbers written in groups, European number formats and written-out dates are not recognised yet, so they are not compared.

## What's next
A head-to-head test against PhantomLint and Seenline (we have not run them yet), more document types such as W-2s, 1099s and receipts, and measuring the optional vision tiebreaker.

## Built with
Python, PyMuPDF, Tesseract (via pytesseract), Pillow, Pydantic, FastAPI, Uvicorn, python-multipart, httpx, the MCP Python SDK, pypdf, reportlab and fontTools (to build the test PDFs), pikepdf and pytest (tests), React, TypeScript, Vite, Node.js, Docker, Deployxa (hosting), GitHub Actions, and the DejaVu Sans fonts.

The real test PDFs come from the public test folders of open-source projects: camelot, docling, invoice2data, Mustang, pdfminer.six, pdfplumber, PyMuPDF, pypdf, tabula-java and Unstructured. Each file is credited in `data/benign/SOURCES.md` and `data/benign_holdout/SOURCES.md`. All attack documents are synthetic, with fictional people and accounts. The real harmless PDFs are public test files from those projects; some contain names and amounts that were already public there. We don't redistribute them: the fetch scripts download them.

**AI tools (the rules ask us to list them):** Claude Code (Anthropic) helped write and test the code and the docs. Two optional features can call the Gemini, OpenAI or Anthropic API when a provider is chosen and its key is set: the Layer 3 vision tiebreaker and an LLM mode for the demo agents. Both are off by default and were off for every number above.
