# Plan: Dec 13 → submit Dec 25

⚠️ **Deadline:** Devpost closes submissions on **Dec 26, 2026 at 5:00 PM EST**. As of Dec 20 the rules page and the schedule agree on that; the rules page used to say 12:00 AM. We still submit on **Dec 25**, a day early.

🧊 **`main` is the live site.** Once the repo is connected, Deployxa redeploys on every push to `main`, so every merged PR ships. Merge only what has passed `pytest` and the 512 MB Docker check. During judging (**Dec 26, 6:00 PM EST → Jan 7, 12:00 AM EST** on Devpost's schedule) `main` is frozen: no merges unless the live site is broken. Devpost announces winners on Jan 9.

## Status (updated Dec 25)
- ✅ **MVP merged to `main`** (PR #1, Dec 19). That covers the 3-layer engine, 8 attack techniques, the demo agents, the API, the web demo, the MCP tool, Docker, and 77 passing tests.
- ✅ **Go/no-go passed.** All 72 attacks are blocked; false alarms are 1/31 on held-out real PDFs and 4/110 across all benign docs (all REVIEW, none blocked). Peak memory is 286 MB. Full numbers are in `eval/results/report.md`.
- ✅ **Deployed.** The Docker image runs on Deployxa at <https://twoface.deployxa.online>, and CI tests it at 512 MB on every PR. The video script and the Devpost drafts are in `docs/devpost/`.
- ⏭️ **Next:**
  - record the video and submit on Devpost
  - run the PhantomLint/Seenline baselines
  - optionally add a vision key to measure Layer 3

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
| **Dec 25** | **Submit** (a day of buffer before the 5:00 PM EST Dec 26 close) | Same |
| **Dec 26 → Jan 7** | 🧊 Judging: `main` stays frozen | Same |

## Submission checklist
- [ ] Repo public, both members added on Devpost; both eligible (students, 13+)
- [ ] Track: AI, Agentic Systems, Cybersecurity & Dev Tools
- [ ] Devpost description discloses Claude Code + open-source libraries
- [ ] YouTube/Vimeo video **≤ 3:00**, embedding ON
- [ ] Opted in to **Best Use of Deployxa**; live URL in the project page
- [ ] README benchmark table matches `eval/results/report.md`
