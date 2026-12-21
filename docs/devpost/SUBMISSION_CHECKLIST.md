# Submission checklist

**Deadline: Dec 26, 2026 at 5:00 PM Eastern (4:00 PM Central).** Source: the GenHacks rules page on Devpost, checked Dec 21 ("close December 26, 2026 at 5:00 PM Eastern Time"; header "Dec 26, 2026 @ 5:00pm EST"). The old "12:00 AM ET" wording is gone. Plan stays: **submit Dec 25**.

## Devpost requirements (from the rules page)
- [ ] Project page: name, what it does, how it was built, tools used (copy from `PROJECT_PAGE.md`)
- [ ] Demo video **≤ 3:00** on YouTube or Vimeo, embedding ON, showing it working (`VIDEO_SCRIPT.md`)
- [ ] Link to code: repo is **public**
- [ ] Track: **AI, Agentic Systems, Cybersecurity, and Dev Tools**
- [ ] Every teammate added to the project on Devpost
- [ ] Open-source libraries, APIs and AI tools listed in the description (rules require it)
- [ ] Project started after the hackathon opened (Nov 1, 2026); first commit Dec 13
- [ ] Optional: Best Use of Deployxa opt-in + live URL

## Judging (25% each)
| Criterion | Evidence we show | Status |
|---|---|---|
| Impact | $4,200 vs $42,000 demo; harmful agent actions 87.5% → 0% | ready |
| Technical execution | 3-layer engine, benchmark with CIs, pytest + 512 MB Docker check in CI, CLI/API/MCP/decorator | ready |
| Creativity | Human-vs-agent view gap as the security check | ready |
| Presentation | Video, README screenshots, live demo URL | video + live URL open |

## Before you submit
- [ ] Open PRs reviewed and merged or closed (merge only green PRs; `main` is what Deployxa ships)
- [ ] Deployxa connected; `python scripts/smoke.py <live-url> --burst` passes; live URL added to README and the project page
- [ ] Every number on the project page and in the video matches `eval/results/report.md`
- [ ] Video recorded, uploaded, embedding ON, link pasted
- [ ] After submitting: `main` stays frozen during judging (Dec 26 → Jan 7) unless the live site breaks
