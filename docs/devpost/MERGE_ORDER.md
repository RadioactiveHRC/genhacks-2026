# Open PRs: suggested merge order (as of Dec 22)

The submission checklist asks for every open PR to be merged or closed before we submit, because `main` is what Deployxa ships. Merge only PRs whose CI is green.

| Order | PR | What it does | Note |
|---|---|---|---|
| 1 | #10 `b/overlay-legible` | Overlay boxes no longer cover the numbers; fits phones | Shown in the video, so merge first |
| 2 | #9 `p0/api-busy` (draft) | Keeps the 512 MB server alive under big uploads | Mark ready once its CI numbers are filled in |
| 3 | #7 `claude/genhacks-2026-12-21` | `python -m twoface` CLI + Devpost drafts with the real deadline | Replaces #3 |
| 4 | #8 `claude/daily-2026-12-21` | README CLI line + judge Q&A sheet | Built on #7 |
| 5 | #5 `p0/docs-drift` | MCP config, .env, spec, README baselines | Touches README; rebase after #7/#8 |
| 6 | #11 `claude/daily-2026-12-22` | Test that README numbers match `eval/results/summary.json` | Independent; any time |
| close | #3 `claude/daily-2026-12-20` | Older copy of #7 | Close without merging |

After each README change, `pytest tests/docs` confirms the Results table still matches the benchmark.
