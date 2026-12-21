# Judge Q&A prep

Short answers for live judging or Devpost comments. Every number comes from `eval/results/report.md` (also in the README). If a number changes there, change it here.

## The problem
**Q: Isn't this just ordinary PDF fraud?**
No. Ordinary fraud edits what the human sees, so the human reviewer can catch it. TwoFace targets the gap: the page a human approves is honest, and only the text layer the AI agent reads is changed. Dual review doesn't help when the two reviewers read different things.

**Q: Would anyone actually do this?**
The hiding techniques are public (Split-View PDFs, arXiv 2606.15020; glyph remapping, IACR ePrint 2026/278; hidden text in resumes, USENIX Security 2026). AI agents that pay invoices or score pay stubs are being deployed now. In our benchmark the agent without TwoFace took a harmful action on 87.5% (63/72) of attack documents.

**Q: Why not just make the agent look at the image?**
Vision-only pipelines aren't exposed, and the README says so. But most document agents use text extraction because it's cheaper and exact; pypdf (LangChain's default loader) is fooled by 7 of the 8 techniques. TwoFace lets them keep text extraction and still be safe.

## The method
**Q: Why not OCR the whole page?**
OCR alone misreads digits on honest documents and can never prove tampering. TwoFace reads only the financial tokens, and treats disagreement between text layer and pixels as the evidence.

**Q: How do you avoid false alarms?**
Re-read before accusing: when OCR disagrees, TwoFace re-reads honest variants of the crop. Real attacks never re-read as the fake value; OCR noise usually does. Result: 0/31 false alarms on held-out real PDFs we never tuned on, 2/110 on all benign docs (both REVIEW, none blocked).

**Q: Why three layers?**
Ablation: Layer 1 alone gets 87.5% detection with 11.8% false alarms; Layers 1+2 get 100% with 1.8%. A lying font leaves no structural trace, so only pixels catch it. Layer 3 (vision model) is an optional tiebreaker and was off for the benchmark.

**Q: Isn't 100% detection suspicious?**
It's 72/72 on our synthetic attack set, 95% CI 95-100%. It is not a claim about every possible attack. Limits are listed in the README: if an attacker edits both pixels and text, the two faces agree.

## Engineering
**Q: Does it run in production conditions?**
Docker at 512 MB, hostile-upload and cold-burst checks in CI on every PR, median 1.8 s per page, peak 341 MB.

**Q: How do I use it?**
Python call, `@guard` decorator, REST endpoint, MCP tool (Claude Desktop / Claude Code), or the `python -m twoface` command line, whose exit code can gate a CI job.

## Honesty
**Q: What doesn't it do?**
Field recovery is 91.4%, not 100%: for some off-page tricks we can prove a hidden value exists but can't read the visible one. Severely degraded scans get REVIEW instead of a guess. We haven't yet run PhantomLint or Seenline head-to-head on our corpus.

**Q: What AI did you use?**
Built with Claude Code (Anthropic), listed on the project page as the rules require. All attack documents are synthetic; real benign PDFs are public test fixtures, credited in `data/benign*/SOURCES.md`.
