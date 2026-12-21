# Submission checklist

**Deadline:** the rules page says submissions close **December 26, 2026 at 5:00 PM Eastern Time** (re-read Dec 21; it used to say 12:00 AM). **We still submit on Dec 25**, a day early. `main` is the live site during judging (Dec 26 to Jan 7), so it is frozen then: see `docs/PLAN.md`.

## Devpost requirements
- [ ] Project page filled (copy from `PROJECT_PAGE.md`)
- [ ] Demo video ≤ 3:00 on YouTube/Vimeo, embedding ON (`VIDEO_SCRIPT.md`). The 3:00 limit is ours, from `docs/PLAN.md`; the rules page gives no length, so check the submission form
- [ ] Repo link, repo public
- [ ] Track: AI, Agentic Systems, Cybersecurity & Dev Tools
- [ ] Both teammates added on Devpost
- [ ] Every library, API and AI tool listed in the project description (the rules require it; copy the Built with section)
- [ ] Project started after Nov 1, 2026 (first commit Dec 8, 2026)
- [ ] Optional: Best Use of Deployxa opt-in + live URL

## Judging (25% each)
| Criterion | Evidence we show | Status |
|---|---|---|
| Impact | $4,200 vs $42,000 demo; harmful-action rate 87.5% to 0% | ready |
| Technical execution | 3-layer engine, benchmark with CIs, 80+ tests, CLI/API/MCP | ready |
| Creativity | Human-vs-agent view gap as the security check | ready |
| Presentation | Video, README screenshots, web demo live URL | video + live URL open |

## Still open (from PLAN.md)
- [ ] Connect Deployxa to `main` (a person signs in), then run `python scripts/smoke.py <live URL> --burst --hostile` and add the URL to the README. The 512 MB limit is already tested in CI on every PR
- [ ] Baselines (PhantomLint / Seenline): not run yet
- [x] README benchmark table matches `eval/results/report.md` (checked Dec 21)
