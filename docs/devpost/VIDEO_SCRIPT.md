# Demo video script (target 2:50; our limit is 3:00, from `docs/PLAN.md`)

Upload to YouTube or Vimeo, embedding ON, public or unlisted.

| Time | Shot (screen) | Voice-over |
|---|---|---|
| 0:00-0:15 | Invoice PDF open, "$4,200" circled | "This invoice says $4,200. A human approves it." |
| 0:15-0:30 | Same PDF piped through a plain text extractor showing $42,000 | "But an AI agent reads $42,000, and a different bank account. Same file." |
| 0:30-0:45 | Title card: TwoFace | "Agents read the text layer. People read the page. TwoFace catches the gap before the agent acts." |
| 0:45-1:20 | Web demo: click poisoned invoice scenario, overlay boxes appear, BLOCK | "For every amount and account we compare what the agent reads with what's painted. Here: invisible text. Blocked, with the real value recovered." |
| 1:20-1:45 | Agent toggle OFF vs ON in the web demo | "Without TwoFace, the AP agent pays the wrong amount. With it, the agent stops." |
| 1:45-2:05 | Benchmark page | "72 attacks, 8 techniques, 100% blocked. 1.8% false alarms on harmless docs, 0 of 31 held-out real PDFs." |
| 2:05-2:25 | Terminal: `python -m twoface samples/*.pdf`, then MCP / `@guard` snippet | "Drop it in anywhere: a CLI with CI exit codes, a REST API, a Python decorator, or an MCP tool for any agent." |
| 2:25-2:40 | Architecture slide: 3 layers | "Structural checks, targeted OCR, and an optional vision tiebreaker, under 512 MB." |
| 2:40-2:50 | Team + repo link | "TwoFace. Make your agent see what you see." |

Recording checklist: 1080p, mic test, zoom browser to 125%, hide bookmarks, record each row as a separate clip.
