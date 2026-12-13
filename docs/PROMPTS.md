# Claude Code prompts
Open Claude Code in the repo root; it reads `CLAUDE.md` automatically.

## 1. Core scaffold (Harshil, Dec 13)
```
Read CLAUDE.md and docs/PLAN.md. On branch feat/core: scaffold the Python package (pyproject, pytest, Makefile). Build a reportlab invoice generator (fictional vendor, $4,200, account ...8841). Extract text-layer spans with bboxes via PyMuPDF. Add two attacks (white/invisible text and z-order overlay) that make the text layer read $42,000. Write tests proving the attacked PDF renders $4,200 but extracts $42,000. Verify every package exists first. Commit each step.
```

## 1b. API + deploy (Teammate, Dec 13)
```
Read CLAUDE.md and docs/PLAN.md. On branch feat/deploy: FastAPI app with POST /verify returning mock Report JSON (per CLAUDE.md), a 5 MB / 5 page upload guard, and GET /health. Dockerfile on python-slim with tesseract-ocr, serving on $PORT. Show me how to test with docker run --memory=512m and walk me through deploying to Deployxa from GitHub today.
```

## 2. Go/no-go check (Dec 15)
```
Build the /ToUnicode digit-remap attack with pikepdf. Then implement Layer 2 numeric crop OCR and run the whole pipeline on data/benign/ (10 PDFs) inside docker --memory=512m. Report the false-positive rate, peak RAM, and seconds per page, and list every false positive with the reason.
```

## 3. Eval (Dec 20)
```
Implement eval/run_eval.py on ~70 seeded synthetic attacks + ~50 real benign PDFs, split dev/test by base doc. Metrics: per-vector P/R/F1 with Wilson 95% CIs, FPR on real benign, field recovery %, decision-flip rate raw vs guarded (ap_agent + underwriter), median sec/page, peak RAM. Run the L1 / L1+L2 / L1+L2+L3 ablation and the PhantomLint + Seenline baselines (document it if one can't run). Write results/*.json and report.md. Tune only on dev.
```

## 4. Polish (Dec 21–22)
```
Make the demo flawless: one-click scenarios (Poisoned Invoice, Poisoned Pay Stub, Real Benign Invoice); clickable red/green forensic boxes showing Human sees / Agent read / Attack vector; agent ON/OFF toggle with before/after; loading/error states. Clean clone → docker build → live Deployxa URL must work. Don't change detector logic.
```

## 5. README + Devpost (Dec 23)
```
Update README.md and write DEVPOST.md from eval/results/report.md. Lead with the invoice scenario and the dual-review threat model; include "why not pure OCR", the prior work table (PhantomLint, Seenline, Split-View, Purdue, hireEZ), the 3-layer mermaid diagram, the benchmark table, the exact 3 limitations, ethics (synthetic data), and the AI-tools + open-source disclosure. Plain language for non-security judges.
```

## 6. Video script (Dec 23)
```
Write a ≤3:00 script (time | voiceover | on-screen):
- 0:00–0:15 hook: "You approved $4,200. Your AI paid $42,000."
- 0:15–0:40 dual-review threat model
- 0:40–1:35 live demo: invoice scenario, agent pays → TwoFace ON → BLOCKED, click forensic box; quick pay-stub flip; benign invoice = PASS
- 1:35–2:10 how it works: 3 layers + MCP tool
- 2:10–2:45 benchmark numbers vs PhantomLint/Seenline
- 2:45–3:00 limitations in one line, live URL
Every number must come from report.md.
```
