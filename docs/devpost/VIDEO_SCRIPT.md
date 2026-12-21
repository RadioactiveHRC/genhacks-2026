# Demo video script (target 2:50, hard limit 3:00)

Upload to YouTube or Vimeo, embedding ON, public or unlisted. Presentation is 25% of the score, and judges are told to check that the video shows the project **working**, so use the live site, not slides, for the middle 1:30.

Every number below is from `eval/results/report.md`. Read about 150 words a minute; the voice-over here is about 330 words.

| Time | Shot (screen) | Voice-over |
|---|---|---|
| 0:00-0:15 | Invoice PDF open, "$4,200" circled | "This invoice says $4,200. A human approves it." |
| 0:15-0:30 | Same PDF piped through a plain text extractor showing $42,000 | "But an AI agent reads $42,000, and a different bank account. Same file." |
| 0:30-0:45 | Title card: TwoFace | "Agents read the text layer. People read the page. TwoFace catches the gap before the agent acts." |
| 0:45-1:20 | Web demo: click poisoned invoice scenario, overlay boxes appear, BLOCK | "For every amount and account we compare what the agent reads with what's painted. Here: invisible text. Blocked, with the real value recovered." |
| 1:20-1:45 | Agent toggle OFF vs ON in the web demo | "Without TwoFace, the AP agent pays the wrong amount. With it, the agent stops." |
| 1:45-2:05 | Benchmark page | "We tested 72 attacks using 8 hiding techniques: all 72 blocked. On 110 harmless documents it raised 2 for review and blocked none, and on 31 real PDFs we never tuned on, zero false alarms." |
| 2:05-2:25 | Terminal: `python -m twoface samples/*.pdf`, then MCP / `@guard` snippet | "Drop it in anywhere: a CLI with CI exit codes, a REST API, a Python decorator, or an MCP tool for any agent." |
| 2:25-2:40 | Architecture slide: 3 layers | "Structural checks, then OCR on just the numbers, and an optional vision tiebreaker. Under 2 seconds a page and 341 megabytes of memory." |
| 2:40-2:50 | Team + repo link | "TwoFace. Make your agent see what you see." |

## Recording checklist
- 1080p, mic test, browser zoom 125%, bookmarks bar hidden, notifications off
- Record each row as its own clip, then trim; the 0:15 text-extractor shot can be `python -c "import fitz; print(fitz.open('samples/poisoned-invoice.pdf')[0].get_text())"`
- The terminal row: `python -m twoface samples/*.pdf` prints one line per file and exits 2 when anything is blocked
- Time the final cut: it must be 3:00 or less
