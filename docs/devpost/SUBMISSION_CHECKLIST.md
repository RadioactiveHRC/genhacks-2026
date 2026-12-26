# Submission checklist

**Deadline: December 26, 2026 at 5:00 PM Eastern Time (4:00 PM Central).** Source: the hackathon's Devpost page and its rules page, both read on Dec 21. An older note here said 12:00 AM; that was wrong. Late entries are not judged: the page says "We won't judge late submissions." **We still submit on Dec 25**, a day early. `main` is the live site during judging (Dec 26 to Jan 7), so it is frozen then: see `docs/PLAN.md`.

## What to submit (from the hackathon page)
- [ ] Project page: the name, what it does, how we built it and the tools we used (copy from `PROJECT_PAGE.md`)
- [ ] Demo video of up to 3 minutes on YouTube or Vimeo, with embedding turned on, that shows the project working (`VIDEO_SCRIPT.md`)
- [ ] Link to the code: the repo is public
- [ ] Track: **AI, Agentic Systems, Cybersecurity, and Dev Tools**
- [ ] Every teammate added to the project on Devpost
- [ ] Every library, API and AI tool listed in the project description (the rules require it; copy the "Built with" section)
- [ ] Project started after Nov 1, 2026 (first commit Dec 8, 2026)
- [ ] Optional: opt in to **Best Use of Deployxa** when submitting, and add the live URL, <https://twoface.deployxa.online>. The page asks for the opt-in only from projects deployed on Deployxa, and ours is. It gave no prize details yet when we read it (Dec 21)

## Judging (25% each, from the hackathon page)
| Criterion | What the judges ask | Evidence we show | Status |
|---|---|---|---|
| Impact | Does it solve a real problem for the track's area? | $4,200 vs $42,000 demo; harmful agent actions 87.5% to 0% | ready |
| Technical execution | Does it work, and how much did the team build? | 3-layer engine, benchmark with confidence intervals, pytest and a 512 MB Docker check in CI, CLI, API, MCP tool and decorator | ready |
| Creativity | How original is the idea or the approach? | The gap between what a human sees and what an agent reads, used as the security check | ready |
| Presentation | Do the video and the project page show clearly what it does and how? | Video, README screenshots, live demo URL | video open |

## Still open
- [x] Live on Deployxa at <https://twoface.deployxa.online>, with the URL in the README and the project page. Checked on Dec 24 with `scripts/smoke.py`: 40 of 47 passed and every verdict was right (details in `docs/HANDOFF.md`)
- [ ] Just before submitting, open the live URL in a private window, click all three samples, and check that `/api/health` says `"stored_demos":true`
- [ ] Record the video, upload it with embedding on, and paste the link
- [ ] Check every number on the project page and in the video against `eval/results/report.md` once more before submitting
- [ ] Merge or close every open PR. Merge only green ones, and check the live URL again after each merge: a push to `main` can start a new deploy
- [ ] Baselines (PhantomLint, Seenline): not run yet
- [x] README benchmark table matches `eval/results/report.md` (checked Dec 24, and by a test on every PR)
