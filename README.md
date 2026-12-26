# TwoFace 🎭

**The numbers your AI reads aren't always the numbers you see.**

TwoFace is a guard for AI agents that read financial PDFs (invoices, pay stubs, bank statements). It catches documents where the **rendered page** a human approves says one thing and the **text layer** the AI agent parses says another. It blocks the agent and returns the values it reads on the rendered page.

> GenHacks 2026 · **AI, Agentic Systems, Cybersecurity & Dev Tools** track · synthetic demo and attack documents · built with Claude Code

**Live demo:** <https://twoface.deployxa.online>. It runs on a small free server (half a CPU), so the three samples there show results our engine stored when the site was built. A PDF you upload is checked live; our samples take about half a minute there.

<img src="docs/img/demo-invoice.png" width="720" alt="TwoFace demo: the human sees $4,200.00, the AI agent reads $42,000.00">

## The attack
**Hero scenario: AI accounts payable.**
- A vendor invoice *renders* **$4,200.00 to account …8841**, and the human approver signs off.
- The AP agent never looks at the page. It reads the PDF's text layer, which says **$42,000.00** to the attacker's account, and pays it.

**Scenario 2: loan underwriting.**
- A pay stub shows **$2,400.00** net pay.
- A doctored font makes the text layer say **$9,400.00**, which flips an AI underwriter from DENY to APPROVE.

**Why not just edit the visible number?** Financial workflows have **dual review**: a human or auditor checks the rendered page, while the AI agent parses the extracted text. Editing the visible number gets caught by the human. Editing only the layer the human never sees slips the bad value straight into the AI.

![Guard off: the agent pays $42,000. Guard on: blocked, with the human-visible values](docs/img/agent-guard.png)

## Results
Every number here comes from [`eval/results/report.md`](eval/results/report.md), except the first row's 95–100%, which is the Wilson interval for 72/72 (the report gives intervals per technique). Reproduce them with `python -m eval.run_eval --split all --ablation`. Every row except Speed / memory reproduces exactly inside our Docker image (Tesseract 5.5.0; checked on amd64 and arm64); speed and memory depend on the machine. Other Tesseract builds read a few crops differently: with Homebrew's Tesseract 5.5.6 on macOS, 3 of the 50 tuning PDFs get a stricter verdict (2 go from PASS to REVIEW, 1 from REVIEW to BLOCK). The held-out PDFs were run with this engine only inside the image.

| What we measured | Result | 95% CI |
|---|---|---|
| Attacks blocked (72 docs: 8 hiding techniques × 3 doc types × 3) | **100%** (72/72) | 95–100% |
| False alarms on **held-out real PDFs** (31 docs from repos we never tuned on; 30 different files) | 3.2% (1/31) | 1–16% |
| False alarms on all 110 benign docs (clean twins, tricky scans/footnotes, real PDFs) | 3.6% (4/110, 4 REVIEW; **0 blocked**) | — |
| Agent took a harmful action (wrong payment or approval): **without** TwoFace | 87.5% (63/72) | 78–93% |
| Agent took a harmful action: **with** TwoFace | **0%** (0/72) | 0–5% |
| Tampered fields where TwoFace recovered the true value | 91.4% | — |
| Speed / memory | median 1.8 s per page, peak 286 MB (under the 512 MB budget) | — |

The Docker image that CI benchmarks and we deploy is built from [`constraints.txt`](constraints.txt) (exact package versions) and base images pinned by digest. Speed and memory were measured in that image, limited to 512 MB, on a GitHub Actions runner. Speed depends on the machine: two CI runs of the same code differed by more than a second per page.

The ablation shows why both layers matter:

| Layers on | Detection | False alarms |
|---|---|---|
| Layer 1 only (structural forensics) | 87.5% | 12.7% |
| Layers 1 + 2 (+ targeted OCR) | **100%** | **3.6%** |

Layer 1 alone misses every glyph-remap attack, because a lying font leaves no structural trace and only the pixels show it. It also over-flags honest scans, whose invisible OCR layer looks like an attack until the pixels confirm it.

Plain text extractors fall for these tricks: 7 of the 8 techniques fool pypdf, the library behind LangChain's `PyPDFLoader`, and 7 of 8 fool PyMuPDF. They miss different ones: pypdf ignores `/ActualText`, and PyMuPDF clips text outside the visible page. The per-technique table is in the report.

![Benchmark page](docs/img/benchmark.png)

## How it works
```mermaid
flowchart LR
  PDF[Financial PDF] --> T[Text layer<br/>what the agent reads]
  PDF --> R[Rendered page<br/>what a human sees]
  T --> L1[Layer 1<br/>structural forensics]
  T --> F[Find money, account,<br/>routing and date tokens]
  F --> L2[Layer 2<br/>OCR just those crops]
  R --> L2
  L2 -->|disagree, no trick found| L3[Layer 3<br/>vision-LLM tiebreaker<br/>optional]
  L1 --> REC[Reconcile each field<br/>zero tolerance]
  L2 --> REC
  L3 --> REC
  REC --> V{Verdict}
  V -->|PASS| A[Agent acts]
  V -->|REVIEW / BLOCK| H[Human-visible values<br/>+ evidence]
```

1. **Layer 1: structural forensics.** PyMuPDF's text trace, draw log and font table flag:
   - invisible render mode 3, 0% opacity, and text the same colour as its background
   - text under 2 pt, outside the visible page, clipped away, or in switched-off layers
   - text covered by a later shape or image
   - `/ActualText` overrides, Type 3 fonts, and look-alike or zero-width characters
2. **Layer 2: targeted numeric OCR.** Only financial tokens are cropped and read: 400–600 DPI, Tesseract with a digit whitelist, table borders erased, and page rotation handled.
   - **Re-read before accusing.** If OCR disagrees, TwoFace re-reads honest variants of the crop. If any of them shows the agent's value, the field is fine. None of our 72 test attacks re-read as the fake value; OCR noise on honest tables usually does.
3. **Layer 3: vision-LLM tiebreaker** (optional, needs an API key). It sees only the tiny crop, and only when OCR disagrees and Layer 1 found no trick.
4. **Verdict.**
   - **BLOCK** if any field is confirmed different or hidden.
   - **REVIEW** if a decision-critical field (total, balance, net pay, account, routing) can't be confirmed, or if the document needs more OCR than one document gets (600 Tesseract runs or 25 million pixels). The numbers it didn't reach are listed as not compared and are left out of `safe_values`, so a document can't pass by being too costly to check.
   - **REVIEW** also if any page couldn't be read completely: a broken object, a content stream or font that is missing or damaged, something MuPDF skips that another reader would read, a page MuPDF gave up on, or a page in the page tree that MuPDF doesn't load. The report names the page. A `BLOCK` stays a `BLOCK`.
   - **REVIEW** in a few rarer cases too, for example a number that only `/ActualText` adds; [docs/API.md](docs/API.md) lists them.
   - **PASS** otherwise.

**Why not just OCR everything?** OCR alone quietly misreads digits on honest documents, and it can never prove tampering. Two signals do better: when the text layer and the pixels agree, the number is confirmed twice; when they disagree, the disagreement *is* the evidence, and TwoFace hands back its reading of what a human sees.

## Use it
```python
from twoface import verify_pdf
from twoface.wrapper import guard

report = verify_pdf("invoice.pdf")      # Report: verdict, risk, per-field human_sees / agent_reads / attack_type / bbox
print(report.verdict, report.summary)

@guard("invoice")                        # the agent action only runs if TwoFace says PASS
def pay_invoice(invoice): ...
```
- **REST:** `curl -F file=@invoice.pdf http://localhost:8000/api/verify`
- **MCP:** `python -m mcp_server.server` exposes `verify_financial_pdf` to any MCP client (Claude Desktop, Claude Code). See [docs/MCP.md](docs/MCP.md).
- **CLI:** `python -m twoface invoice.pdf` prints one verdict per file, with the fields that differ; add `--json` for the full Report. The exit code works as a pipeline gate: 0 = every file PASS, 1 = a REVIEW, 2 = a BLOCK, 3 = a file could not be checked. When files differ, BLOCK wins. With a wildcard, write `python -m twoface -- *.pdf`: after `--`, a file whose name starts with `-` is read as a file, not as an option.

## Run it
You need Python 3.12 to 3.14, Node 20.19+ or 22.12+ (for the website) and Tesseract (`apt install tesseract-ocr` or `brew install tesseract`). On an Intel Mac use Docker instead: the pinned `onnxruntime` has no build for it.

Install the app and its test packages in a virtual environment, build the website, and start the server:

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -c constraints.txt -r requirements-dev.txt
cd web && npm ci && npm run build && cd ..
uvicorn twoface.api:app --port 8000
```

Then open <http://localhost:8000>. Or use Docker, the same image we deploy:

```bash
docker build -t twoface . && docker run --memory=512m -p 8000:8000 twoface
```

The test suite, which CI runs on every PR, and the deploy checks against a running server:

```bash
pytest
python scripts/smoke.py http://localhost:8000
```

The benchmark. The last command rewrites `eval/results/`, so check `git diff` before committing:

```bash
python -m attacks.build_corpus --out data/corpus --seed 1337 --bases 3
python -m eval.fetch_benign && python -m eval.fetch_benign --holdout
python -m eval.run_eval --split all --ablation
```

**Upload sandbox.** The Docker image checks each uploaded PDF in a child process that is killed when it takes too much memory or time, or answers with too much: a few KB of PDF can otherwise take the whole server down. Settings: `TWOFACE_SANDBOX` (1 = on; off outside Docker), `TWOFACE_SANDBOX_MB` (300) and `TWOFACE_SANDBOX_SECONDS` (60; the image sets 90); see [docs/API.md](docs/API.md). It limits what one upload can cost. It is not a defence against a bug in MuPDF that lets a file run code, and a slow file can still hold the upload queue for up to the time limit.

## Prior work and how TwoFace differs
| Work | Focus | What TwoFace adds |
|---|---|---|
| **PhantomLint** | Hidden *prompts* in documents (text-vs-OCR diff, filtered to prompt-like phrases) | Numbers have no prompt-like phrase, so a `2`→`9` swap passes a phrase filter. TwoFace compares **numeric and account fields with zero tolerance**. |
| **Seenline** | Static scan for hidden text (invisible, tiny, off-page); an optional `--verify` mode OCRs the page | Its OCR check leaves out numbers and words with digits (its README lists them as not compared), so a changed amount is not compared with the pixels. TwoFace OCRs exactly the financial fields, with zero tolerance. |
| Split-View PDFs (arXiv 2606.15020), Purdue glyph remapping (IACR ePrint 2026/278), hireEZ resume study (USENIX Sec 2026) | Catalogue the extraction gaps and attacks | A deployable guard for **financial agents**: field-level recovery, a decision-flip benchmark, and MCP/REST/decorator integration. |

We haven't run PhantomLint or Seenline on our corpus yet: PhantomLint needs its own Python < 3.13 environment with PyTorch, spaCy and llm-guard, and Seenline needs Node 24. That head-to-head is next.

## Limitations
1. **Conventional forgery:** if an attacker edits *both* the pixels and the text layer, the two faces agree. That's ordinary document fraud, which humans and existing tools already target.
2. **Severely degraded or low-DPI scans:** OCR becomes ambiguous. Where TwoFace can't confirm a key number it answers REVIEW instead of guessing, but on a very low-resolution scan it can also misread a digit and BLOCK an honest document. In a check on honest synthetic scans that happened at 72 DPI and below, and not at 85 DPI and above. One of our four false alarms is a 150-DPI scan, which was sent to REVIEW, not blocked.
3. **Vision-only pipelines** that never read the PDF text layer aren't exposed to this attack in the first place.

Other honest notes:
- One false alarm is a US government print with a job number in white ink, which an agent reads and no person can see. We count it, because the document is honest.
- The one held-out false alarm is `has-bad-fonts.pdf` from PyMuPDF's own tests. TwoFace can't read its page completely, and it never passes a page like that, so it asks for a person. We kept the rule as it is: changing it for this file would be tuning on the held-out set.
- Field recovery is 91.4%, not 100%. For 8 of 93 tampered fields we show that a hidden value exists but don't get the visible one right: for 3 off-page ones nothing is printed where the hidden text sits, and behind 5 microscopic ones OCR reads only a piece of the printed number and reports that piece as the page's value. Those documents are still blocked, and a BLOCK always needs a person.
- Layer 3 was not used in the benchmark, because no API key was configured.
- All 72 attacks come from our own generator, and we developed the engine with those same 72, so there is no held-out attack set yet. 100% is a result on that set, not a promise about every attack.
- We tuned the engine on the 50 "tuning" real PDFs plus the synthetic controls. The 31 held-out PDFs were never used for tuning. Together that is 81 real public PDFs but 73 different files (30 different among the 31 held out), because some are listed more than once, for example by two different projects.

## Repo map
| Path | What |
|---|---|
| `twoface/` | Detector: `tokens`, `fields`, `layer1_structural`, `layer2_numeric_ocr`, `layer3_vision`, `reconcile`, `verdict`, `engine`, plus `api` (FastAPI) and `wrapper` |
| `attacks/` | Synthetic invoice, pay-stub and bank-statement generator and the 8 hiding techniques |
| `agents/` | Demo AP agent and underwriter (deterministic rules; optional LLM mode) |
| `eval/` | Real-PDF fetchers, benchmark harness, metrics, results |
| `web/` | React demo (split view, forensic overlay, guard ON/OFF, benchmark) |
| `mcp_server/` | MCP tool `verify_financial_pdf` |
| `samples/` | The three demo PDFs. Try them in your own AI tool. |
| `CLAUDE.md`, `docs/` | Build spec, plan, two-agent workflow, API contract |

## Ethics and disclosure
- All attack documents are synthetic, with fictional people, companies and accounts. Routing numbers use the invalid `99` prefix.
- Real benign PDFs are public test fixtures, credited in `data/benign*/SOURCES.md`. We don't redistribute them: the fetch script downloads exactly the listed files, each from a fixed commit, and checks its SHA-256.
- **AI tools:** built with Claude Code (Anthropic).
- **Open-source libraries and tools:** PyMuPDF, pikepdf, pypdf, reportlab, fontTools, Tesseract/pytesseract, Pillow, FastAPI, Uvicorn, python-multipart, httpx, Pydantic, the MCP Python SDK, pytest, React, TypeScript, Vite, Docker, the DejaVu fonts (`attacks/fonts/`).
- **Optional APIs, off by default:** the Layer 3 vision tiebreaker and the demo agents' LLM mode call the Gemini, OpenAI or Anthropic API only when a provider is chosen and its key is set (see `.env.example`). The benchmark numbers use neither.

MIT License.
