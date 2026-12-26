# Demo video script (target 2:50; the limit is 3:00)

The hackathon page asks for a video of up to 3 minutes on YouTube or Vimeo, with embedding turned on, that shows the project working. So use the live site, <https://twoface.deployxa.online>, not slides, for the middle 1:20. If it is down, use the Docker image on localhost. Presentation is 25% of the score.

Every benchmark number below is from `eval/results/report.md`.

| Time | Shot (screen) | Voice-over |
|---|---|---|
| 0:00-0:15 | Invoice PDF open, "$4,200" circled | "This invoice says $4,200. A human approves it." |
| 0:15-0:30 | Same PDF piped through a plain text extractor showing $42,000 | "But an AI agent reads $42,000, and a different bank account. Same file." |
| 0:30-0:45 | Title card: TwoFace | "Agents read the text layer. People read the page. TwoFace catches the gap before the agent acts." |
| 0:45-1:20 | Web demo: click the poisoned invoice scenario, overlay boxes appear, BLOCK | "For the amounts and accounts it finds, TwoFace compares what the agent reads with what's painted. Here: invisible text. Blocked, and it shows the value a human sees." |
| 1:20-1:45 | Agent toggle OFF vs ON in the web demo | "Without TwoFace, the AP agent pays the wrong amount. With it, the agent stops." |
| 1:45-2:05 | Benchmark page | "We built 72 attacks with 8 hiding techniques. All 72 were blocked. Of 110 harmless documents, 4 went to review and none was blocked. On 31 real PDFs we never tuned on: one went to review, a test file with bad fonts." |
| 2:05-2:25 | Terminal: `python -m twoface -- samples/*.pdf`, then the MCP or `@guard` snippet | "Drop it in anywhere: a CLI with CI exit codes, a REST API, a Python decorator, or an MCP tool for any agent." |
| 2:25-2:40 | Architecture slide: 3 layers | "Structural checks, then OCR on just the numbers, all inside 512 megabytes. There is also an optional vision tiebreaker. Our results don't use it." |
| 2:40-2:50 | Team and repo link | "TwoFace. Make your agent see what you see." |

The voice-over is about 170 words. That leaves room to pause while the demo runs.

## Recording checklist
- Open `https://twoface.deployxa.online/api/health` first. It must say `"stored_demos":true`: an older build takes up to 75 s for each demo click
- Use the sample buttons for the demo rows. They answered in under 4 s on Dec 24. An upload takes about half a minute there, so don't upload on camera
- Never show an old address (any that starts with `genhacks-2026`). They can run an older build
- 1080p, mic test, browser zoom 125%, bookmarks bar hidden, notifications off
- Record each row as its own clip, then trim
- The 0:15 shot: `python -c "import pymupdf; print(pymupdf.open('samples/poisoned-invoice.pdf')[0].get_text())"` prints the text layer, with $42,000.00 in it
- The terminal row: `python -m twoface -- samples/*.pdf` prints a verdict for each file and the fields that differ. It exits with code 2, because two of the three files are blocked
- Time the final cut: it must be 3:00 or less
