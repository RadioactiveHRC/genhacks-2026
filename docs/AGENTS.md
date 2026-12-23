# Agent A / Agent B: running two Claude Code agents in parallel

Each of you runs **one** Claude Code agent on your own laptop, in your own clone. The agents never edit the same files, and they meet only through the **Report JSON contract** and planned merges.

| | **Agent A (Harshil): Engine** | **Agent B (Teammate): Product** |
|---|---|---|
| Owns | `twoface/` (including its command line, `__main__.py`; except `api.py`, `gate.py`, `sandbox.py`), `attacks/`, `eval/`, `mcp_server/`, `tests/engine/` | `web/`, `twoface/api.py`, `twoface/gate.py`, `twoface/sandbox.py`, `agents/`, `Dockerfile`, `data/benign/`, `tests/api/`, `README.md`, `DEVPOST.md` |
| Read-only | everything else | everything else |
| Branch prefix | `a/...` (e.g. `a/layer2-ocr`) | `b/...` (e.g. `b/forensic-overlay`) |
| Produces | `twoface.verify_pdf(path) -> Report` + `eval/results/*.json` | a live URL, a UI that renders a Report, a 3-min video |

## Shared files (change only after both humans agree)
- `twoface/schema.py`: the Report JSON (Pydantic). **Agent A creates it on Day 1. After that, any change needs a PR that both of you approve.**
- `fixtures/reports/*.json`: sample Reports for each scenario (poisoned invoice, poisoned pay stub, benign). Agent A writes them on Day 1 so Agent B can build the UI before the engine works.
- `CLAUDE.md`, `docs/*`: edit by PR only.

## Startup prompts (paste at the start of EVERY session)

**Agent A:**
```
You are Agent A (Engine) for TwoFace. Read CLAUDE.md, docs/PLAN.md and docs/AGENTS.md.
You may ONLY edit: twoface/ (not api.py, gate.py or sandbox.py), attacks/, eval/, mcp_server/, tests/engine/, and fixtures/reports/.
Work on a branch named a/<task>. Never edit web/, agents/, Dockerfile, api.py, gate.py, sandbox.py or README.
If you need a change outside your area or to twoface/schema.py, STOP and write the request in docs/HANDOFF.md under "A -> B" instead.
Today's task: <paste the task from docs/PLAN.md>
```

**Agent B:**
```
You are Agent B (Product) for TwoFace. Read CLAUDE.md, docs/PLAN.md and docs/AGENTS.md.
You may ONLY edit: web/, twoface/api.py, twoface/gate.py, twoface/sandbox.py, agents/, Dockerfile, data/benign/, tests/api/, README.md, DEVPOST.md.
Work on a branch named b/<task>. Never edit twoface/ engine files (all but api.py, gate.py and sandbox.py), attacks/, eval/ or mcp_server/.
Until the engine is merged, build against fixtures/reports/*.json (the api returns these when TWOFACE_MOCK=1).
If you need something from the engine or a schema change, STOP and write it in docs/HANDOFF.md under "B -> A".
Today's task: <paste the task from docs/PLAN.md>
```

## Mock-first rule
Agent B never waits for Agent A:
- `api.py` reads `TWOFACE_MOCK=1` and serves `fixtures/reports/<scenario>.json`.
- When Agent A merges the real `verify_pdf`, Agent B flips the default to real and keeps mock mode for the demo fallback.

## Sync points (merge to `main`, both humans online, ~15 min)
| When | Agent A brings | Agent B brings | Check together |
|---|---|---|---|
| **S1: Dec 14** | `schema.py`, 3 fixture Reports, first attack PDFs | FastAPI + Docker deployed on Deployxa in mock mode | Live URL returns a fixture Report |
| **S2: Dec 15 (go/no-go)** | `/ToUnicode` + z-order attacks, Layer 2 OCR, FP rate on 10 benign PDFs | 10 benign PDFs collected, `docker run --memory=512m` works | GO = attacks work + <5% FP within 512 MB |
| **S3: Dec 19** | Full 3-layer engine, `wrapper.py`, MCP tool | UI with overlay, scenario buttons, agent ON/OFF, upload cap | Real engine behind the live UI; mock mode off |
| **S4: Dec 21** | `eval/results/*.json` frozen | ~50 benign PDFs done, Benchmark page | Benchmark page shows real numbers |
| **S5: Dec 23** | Bug fixes only | README, DEVPOST.md, video draft | Every number in the video matches `report.md` |

At each sync: both pull `main`, merge A's PR first, then B's, run `pytest` and `docker build`, then smoke-test the live URL.

## Talking to each other: `docs/HANDOFF.md`
Agents write requests here instead of crossing into the other's files. Humans read it at the start of each day.
```
## A -> B
- [ ] (Dec 16) Report now includes `page_image_dpi`; UI should scale bboxes by it.
## B -> A
- [ ] (Dec 17) Need `attack_type` as a human label too (e.g. "Hidden text layer").
```

## Conflict rules
1. **Merge conflict in your own area:** fix it yourself.
2. **Conflict in a shared file** (`schema.py`, fixtures, docs): don't let the agent resolve it. Both humans decide, and Agent A applies the change.
3. **One agent breaks `main`:** revert that PR at once (`git revert`) and fix it on the branch. Never fix forward on `main`.
4. **The schema has to change after S3:** only add fields. Never rename or remove them, so the UI keeps working.
5. **An agent wants to install a package:** it must check that the package exists and is official, and Agent B re-tests the 512 MB container before merging.

## Daily loop (each person)
1. `git checkout main && git pull`, then read `docs/HANDOFF.md`.
2. Paste your startup prompt, plus today's task from `docs/PLAN.md`.
3. Small commits; open a PR when the task works.
4. The other person skims and merges it (or it waits for the next sync point).
5. Write tomorrow's needs into `docs/HANDOFF.md`.
