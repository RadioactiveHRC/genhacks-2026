# Plan: Dec 13 → submit Dec 25

⚠️ **Deadline:** the rules page says submissions close **Dec 26, 12:00 AM ET** (the end of Dec 25). The overview header shows 5:00 PM EST Dec 26. We plan for the **earlier** one and submit **Dec 25**.

## Status (updated Dec 16)
- ✅ **MVP merged to `main`** (PR #1, Dec 19). That covers the 3-layer engine, 8 attack techniques, the demo agents, the API, the web demo, the MCP tool, Docker, and 77 passing tests.
- ✅ **Go/no-go passed.** All 72 attacks are blocked; false alarms are 0/31 on held-out real PDFs and 2/110 across all benign docs (both REVIEW, none blocked). Peak memory is 341 MB. Full numbers are in `eval/results/report.md`.
- ⏭️ **Next:**
  - deploy the Docker image to Deployxa and test it at 512 MB
  - run the PhantomLint/Seenline baselines
  - optionally add a vision key to measure Layer 3
  - write the video script and Devpost page (Dec 23–24)

## Owners
| Area | Owner |
|---|---|
| `twoface/` (3-layer engine, reconcile, verdict), `attacks/`, `eval/`, `mcp_server/` | **Harshil** |
| `web/`, `twoface/api.py`, `agents/`, Dockerfile + Deployxa, `data/benign/` collection, README/Devpost, video | **Teammate** |

The shared contract is the Report JSON in `CLAUDE.md` (per-field `human_sees`, `agent_reads`, `status`, `attack_type`, `bbox`). Change it only after you both agree.

## Timeline
| Dates | Harshil | Teammate |
|---|---|---|
| **Dec 13–14** | Scaffold; reportlab invoice; text-layer spans + bboxes; white-text and z-order attacks | FastAPI skeleton; Dockerfile with Tesseract; **first Deployxa deploy**; test `docker run --memory=512m` |
| **Dec 15** | 🚦 **GO/NO-GO:** (a) we can generate working `/ToUnicode` and z-order attack PDFs; (b) <5% false positives on 10 real benign PDFs within 512 MB. If (b) fails → tighten numeric-token scope before adding anything new. | Collect the first 10 benign PDFs for the check |
| **Dec 16–17** | Layer 1 complete; Layer 2 numeric crop OCR; `reconcile.py` | Web: scenario buttons, PDF.js canvas, forensic overlay boxes |
| **Dec 18–19** | Layer 3 tiebreaker; remaining attack vectors; `wrapper.py` + MCP server | AP agent + underwriter, ON/OFF toggle; upload mode (5 MB / 5 pages) |
| **Dec 20–21** | `run_eval.py` on ~120 docs; baselines; ablation; freeze numbers | Finish ~50 benign PDFs; Benchmark page; error/loading states |
| **Dec 22** | Fix top false positives (dev split only); tests green; core code freeze | Redeploy and check the live URL on a fresh machine |
| **Dec 23–24** | 🎬 **Presentation only:** README + 3-min video (Presentation is 25%) | Same |
| **Dec 25** | **Submit** (buffer before the 12:00 AM ET Dec 26 close) | Same |

## Submission checklist
- [ ] Repo public, both members added on Devpost; both eligible (students, 13+)
- [ ] Track: AI, Agentic Systems, Cybersecurity & Dev Tools
- [ ] Devpost description discloses Claude Code + open-source libraries
- [ ] YouTube/Vimeo video **≤ 3:00**, embedding ON
- [ ] Opted in to **Best Use of Deployxa**; live URL in the project page
- [ ] README benchmark table matches `eval/results/report.md`
